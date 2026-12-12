"""Two-session isolation lab (Milestone 2, Step 1 and 2). Prints what each case does. docs/isolation.md records one run.

Uses the database in DATABASE_URL and creates its own lab users. Run it on a migrated database.
Usage:  python -m scripts.isolation_lab
"""

import threading
import uuid

import psycopg
from psycopg import IsolationLevel
from psycopg.rows import dict_row
from psycopg.errors import SerializationFailure

from app.config import settings
from app.services import money

URL = settings.database_url


def _conn(isolation: IsolationLevel | None = None) -> psycopg.Connection:
    conn = psycopg.connect(URL, row_factory=dict_row)
    if isolation is not None:
        conn.isolation_level = isolation
    return conn


def _lab_wallet(balance: int) -> int:
    with psycopg.connect(URL, autocommit=True) as conn:
        user_id = conn.execute(
            "INSERT INTO users (name, email, phone) VALUES ('Lab', %s, %s) RETURNING id",
            (f"lab{uuid.uuid4().hex[:10]}@example.com", f"+9199{uuid.uuid4().int % 10**8:08d}"),
        ).fetchone()[0]
        return conn.execute(
            "INSERT INTO accounts (kind, user_id, name, balance_paise) VALUES ('user_wallet', %s, 'Lab', %s) RETURNING id",
            (user_id, balance),
        ).fetchone()[0]


def _balance(conn_or_url, wallet_id: int) -> int:
    if isinstance(conn_or_url, str):
        with psycopg.connect(conn_or_url, autocommit=True) as c:
            return c.execute("SELECT balance_paise FROM accounts WHERE id = %s", (wallet_id,)).fetchone()[0]
    return conn_or_url.execute("SELECT balance_paise FROM accounts WHERE id = %s", (wallet_id,)).fetchone()["balance_paise"]


def case_1_read_committed() -> None:
    print("\n=== Case 1: READ COMMITTED (Postgres default) ===")
    wallet = _lab_wallet(10000)
    a = _conn()
    print("A: BEGIN (read committed)")
    print("A: SELECT balance ->", _balance(a, wallet))
    with psycopg.connect(URL, autocommit=True) as b:
        b.execute("UPDATE accounts SET balance_paise = balance_paise - 1000 WHERE id = %s", (wallet,))
        print("B: UPDATE balance - 1000; COMMIT")
    print("A: SELECT balance again ->", _balance(a, wallet), "<- changed: non-repeatable read")
    a.rollback()
    a.close()


def case_2_repeatable_read() -> None:
    print("\n=== Case 2: REPEATABLE READ ===")
    wallet = _lab_wallet(10000)
    a = _conn(IsolationLevel.REPEATABLE_READ)
    print("A: BEGIN (repeatable read)")
    print("A: SELECT balance ->", _balance(a, wallet))
    with psycopg.connect(URL, autocommit=True) as b:
        b.execute("UPDATE accounts SET balance_paise = balance_paise - 1000 WHERE id = %s", (wallet,))
        print("B: UPDATE balance - 1000; COMMIT")
    print("A: SELECT balance again ->", _balance(a, wallet), "<- same snapshot")
    a.rollback()
    a.close()


def case_3_serializable() -> None:
    print("\n=== Case 3: SERIALIZABLE, read then write on the same row ===")
    wallet = _lab_wallet(10000)
    a = _conn(IsolationLevel.SERIALIZABLE)
    b = _conn(IsolationLevel.SERIALIZABLE)
    print("A: BEGIN serializable; SELECT balance ->", _balance(a, wallet))
    print("B: BEGIN serializable; SELECT balance ->", _balance(b, wallet))
    b.execute("UPDATE accounts SET balance_paise = balance_paise - 1000 WHERE id = %s", (wallet,))
    b.commit()
    print("B: UPDATE; COMMIT ok")
    try:
        a.execute("UPDATE accounts SET balance_paise = balance_paise - 1000 WHERE id = %s", (wallet,))
        a.commit()
        print("A: COMMIT ok (unexpected)")
    except SerializationFailure as exc:
        print("A: ERROR", exc.sqlstate, "-", str(exc).strip().splitlines()[0])
        a.rollback()
    finally:
        a.close()
        b.close()


def case_4_repeatable_read_with_join() -> None:
    print("\n=== Case 4: REPEATABLE READ with a join over two tables ===")
    wallet = _lab_wallet(10000)
    sql = ("SELECT a.balance_paise, COUNT(le.id) AS entries FROM accounts a "
           "LEFT JOIN ledger_entries le ON le.account_id = a.id WHERE a.id = %s GROUP BY a.balance_paise")
    a = _conn(IsolationLevel.REPEATABLE_READ)
    print("A: BEGIN repeatable read; join ->", a.execute(sql, (wallet,)).fetchone())
    with psycopg.connect(URL) as b:  # one transaction: the transfer and its two entries commit together
        cash_in = b.execute("SELECT id FROM accounts WHERE system_code = 'cash_in'").fetchone()[0]
        tid = b.execute(
            "INSERT INTO transfers (type, status, amount_paise, debit_account_id, credit_account_id) "
            "VALUES ('top_up', 'completed', 500, %s, %s) RETURNING id", (cash_in, wallet)).fetchone()[0]
        b.execute("INSERT INTO ledger_entries (transfer_id, account_id, direction, amount_paise) VALUES "
                  "(%s, %s, 'debit', 500), (%s, %s, 'credit', 500)", (tid, cash_in, tid, wallet))
        b.execute("UPDATE accounts SET balance_paise = balance_paise + 500 WHERE id = %s", (wallet,))
        print("B: committed a 500 paise top-up with two entries")
    print("A: join again ->", a.execute(sql, (wallet,)).fetchone(),
          "<- one snapshot: the join agrees with itself")
    a.rollback()
    a.close()


def case_5_naive_transfers(parallel: int = 100, amount: int = 1000, start: int = 50000) -> None:
    """Read balance, check it in Python, write it back. No locks. The lost updates show up as wrong totals."""
    print("\n=== Case 5: naive transfer (no locks), %d parallel x Rs %d from Rs %d ===" % (
        parallel, amount // 100, start // 100))
    wallet = _lab_wallet(start)
    succeeded = []

    def naive(_):
        with psycopg.connect(URL, row_factory=dict_row) as conn:
            balance = conn.execute("SELECT balance_paise FROM accounts WHERE id = %s", (wallet,)).fetchone()["balance_paise"]
            if balance >= amount:
                conn.execute("UPDATE accounts SET balance_paise = %s WHERE id = %s", (balance - amount, wallet))
                conn.commit()
                succeeded.append(1)

    threads = [threading.Thread(target=naive, args=(i,)) for i in range(parallel)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    final = _balance(URL, wallet)
    claimed = amount * len(succeeded)
    actually_debited = start - final
    print("transfers that said 'success':          ", len(succeeded))
    print("total debit the successes claim (paise):", claimed)
    print("total actually debited (paise):         ", actually_debited)
    print("debits lost to lost updates (paise):    ", claimed - actually_debited)


def case_6_locked_transfers(parallel: int = 100, amount: int = 1000, start: int = 50000) -> None:
    """The real money path: SELECT ... FOR UPDATE in id order, re-check under the lock."""
    print("\n=== Case 6: money.peer_transfer with row locks, %d parallel x Rs %d from Rs %d ===" % (
        parallel, amount // 100, start // 100))
    from app.db import make_pool
    from app.errors import DomainError

    wallet = _lab_wallet(start)
    receiver = _lab_wallet(0)
    with psycopg.connect(URL, autocommit=True) as conn:
        user_row = conn.execute("SELECT user_id FROM accounts WHERE id = %s", (wallet,)).fetchone()[0]
    pool = make_pool(URL, size=20)
    pool.open(wait=True)
    results = {"ok": 0, "insufficient": 0}
    lock = threading.Lock()

    def locked(_):
        try:
            with pool.connection() as conn:
                with conn.transaction():
                    money.peer_transfer(conn, from_wallet_id=wallet, to_wallet_id=receiver, amount=amount,
                                        note=None, user_id=user_row)
            with lock:
                results["ok"] += 1
        except DomainError:
            with lock:
                results["insufficient"] += 1

    threads = [threading.Thread(target=locked, args=(i,)) for i in range(parallel)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    pool.close()
    print("succeeded:", results["ok"], "| refused for insufficient funds:", results["insufficient"])
    print("stored balance at the end:", _balance(URL, wallet), "(expected 0)")


if __name__ == "__main__":
    case_1_read_committed()
    case_2_repeatable_read()
    case_3_serializable()
    case_4_repeatable_read_with_join()
    case_5_naive_transfers()
    case_6_locked_transfers()
