# Isolation lab

Written for: engineers who want to see isolation behaviour on real Postgres 16, not from a textbook.

## How to reproduce

```bash
docker compose up -d db
docker compose run --rm api python -m app.migrate
docker compose run --rm api python -m scripts.isolation_lab
```

The lab creates its own lab users and wallets, and it writes directly to the database in `DATABASE_URL`.

**Caveat:** cases 1, 2, 3 and 5 change balances directly with `UPDATE accounts`, without ledger entries. That is the point of the lab, because it shows what goes wrong without the money path. It also means a database that has run the lab will fail reconciliation. Run `docker compose down -v` afterwards to reset it. The `_lab_wallet` helper sets its starting balance directly too, so the lab's wallets are flagged as overdrawn (see the end of this document).

## Transcript

Output from one run, with `grep -v Container` to remove the Docker progress lines.

```text
=== Case 1: READ COMMITTED (Postgres default) ===
A: BEGIN (read committed)
A: SELECT balance -> 10000
B: UPDATE balance - 1000; COMMIT
A: SELECT balance again -> 9000 <- changed: non-repeatable read

=== Case 2: REPEATABLE READ ===
A: BEGIN (repeatable read)
A: SELECT balance -> 10000
B: UPDATE balance - 1000; COMMIT
A: SELECT balance again -> 10000 <- same snapshot

=== Case 3: SERIALIZABLE, read then write on the same row ===
A: BEGIN serializable; SELECT balance -> 10000
B: BEGIN serializable; SELECT balance -> 10000
B: UPDATE; COMMIT ok
A: ERROR 40001 - could not serialize access due to concurrent update

=== Case 4: REPEATABLE READ with a join over two tables ===
A: BEGIN repeatable read; join -> {'balance_paise': 10000, 'entries': 0}
B: committed a 500 paise top-up with two entries
A: join again -> {'balance_paise': 10000, 'entries': 0} <- one snapshot: the join agrees with itself

=== Case 5: naive transfer (no locks), 100 parallel x Rs 10 from Rs 500 ===
transfers that said 'success':           100
total debit the successes claim (paise): 100000
total actually debited (paise):          3000
debits lost to lost updates (paise):     97000

=== Case 6: money.peer_transfer with row locks, 100 parallel x Rs 10 from Rs 500 ===
succeeded: 50 | refused for insufficient funds: 50
stored balance at the end: 0 (expected 0)
```

## What each case shows

1. **Read Committed.** Each statement sees the latest committed data. Session A's two reads disagree. Any "check then write" built on the first read is unsafe.
2. **Repeatable Read.** A keeps the snapshot from its first read, so both reads agree. The snapshot is taken at the first statement of the transaction.
3. **Serializable.** Both sessions read, then both write the same row. B commits first. A's write fails with `40001`, and the application has to retry. Serializable turns a silent error into a retry, at the cost of retries under contention.
4. **Repeatable Read with a join.** A's join over `accounts` and `ledger_entries` sees one snapshot. B's new entries stay invisible to A until A ends its transaction, so the join agrees with itself.
5. **Naive transfer.** Every thread reads 50000 paise, sees enough money, and writes back a value computed from that stale read. 100 transfers claim 100000 paise of debits, but the wallet only lost 3000 paise. That is 97000 paise of lost updates. Money disappears from the books, which is the bug the brief describes. The number changes between runs, because it depends on thread timing.
6. **Locked money path.** `SELECT ... FOR UPDATE` on both accounts, in ascending id order, then the balance is re-read under the lock. Exactly 50 succeed, 50 are refused, and the balance ends at zero, never negative. The ledger still balances.

## Which isolation level the money path uses, and why

**Read Committed, with row locks.** The transfer takes `FOR UPDATE` on both accounts before it reads any balance. Another transfer touching either account waits until this one commits. The balance read happens under the lock, so it cannot be stale. That is exactly the protection Case 5 lacks.

Serializable would also be correct, but under the stampede it would produce many `40001` errors and retries, and every retry would repeat the whole transaction. Row locks serialise only the transfers that actually compete for the same wallet. Repeatable Read gives no extra protection here, because the lock already makes the reads current.

Deadlocks are avoided by taking locks in ascending account id order (see `app/services/money.py`).

## Cost of the locked path

- Transfers on the same wallet run one at a time. Throughput for one hot wallet is limited by how fast one transaction commits. I did not benchmark that separately.
- A lock wait is bounded by the time of one short transaction.
- Serializable would add retry logic and wasted work under contention. It is not needed for this rule.
