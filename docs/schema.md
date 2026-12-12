# Schema design

Written for: engineers reviewing this wallet's data model.

## 1. Nouns from the requirements

| Noun | Table? | Why |
|---|---|---|
| User | yes: `users` | Has name, email, phone, KYC status. Owns wallets. |
| Wallet | in `accounts` | Holds money, has a balance and a currency. Needs its own row, since it is the thing that gets locked. |
| System account (cash-in, cash-out, fee revenue) | in `accounts` | Same shape as a wallet with no user. Sharing a table means every ledger line points at one kind of thing. See section 4. |
| Transfer | yes: `transfers` | The business event: type, status, amount, created time. Has its own lifecycle (held, completed, reversed). |
| Ledger entry | yes: `ledger_entries` | One debit or credit on one account. Append-only. |
| Transfer type (top-up, peer, withdrawal, fee, reversal) | no, a `CHECK` on `transfers.type` | A fixed set with no attributes of its own. A lookup table would add a join for nothing. |
| Transfer status (completed, held, rejected, reversed) | no, a `CHECK` on `transfers.status` | Same reason. The allowed transitions live in the service. |
| Idempotency key | yes: `idempotency_keys` | Has its own data (fingerprint, saved response) and its own uniqueness rule. |
| Fraud rule | yes: `risk_rules` | Thresholds must change without a deploy, so they are data. |
| Flag | yes: `risk_flags` | Links a transfer to a rule that fired, plus the LLM's explanation. |
| Audit entry | yes: `transfer_audit` | Who changed a transfer's status and when. |
| Job lock | yes: `job_locks` | One row per background job, locked with `FOR UPDATE NOWAIT`. |
| Reconciliation run and problem | yes: `reconciliation_runs`, `reconciliation_problems` | Saved reports, one row per run and one per problem. |

## 2. Cardinality

| Relationship | Cardinality | Where the foreign key goes |
|---|---|---|
| User – wallet (`accounts.user_id`) | 1 : M. A user has many wallets. A system account has no user. | `accounts.user_id`, the many side. Nullable, so system accounts work. |
| Account – ledger entry (`ledger_entries.account_id`) | 1 : M | Many side. |
| Transfer – ledger entry (`ledger_entries.transfer_id`) | 1 : M. A transfer has two or more entries. | Many side. |
| Transfer – account (`debit_account_id`, `credit_account_id`) | M : 1 each, from the transfer's side. | On the transfer, because the payer and payee are part of the business event. |
| Transfer – reversal (`reversal_of_id`) | 1 : 1 at most. A transfer is reversed at most once. | On the reversal. `UNIQUE` enforces "at most once". |
| User – transfer (`initiated_by`) | 1 : M | Many side. |
| Transfer – flag | 1 : M. A transfer can trip several rules. | `risk_flags.transfer_id`. `UNIQUE (transfer_id, rule_id)`. |
| Transfer – audit | 1 : M | `transfer_audit.transfer_id`. |

There is no M : N table. Nothing in the requirements needs one.

## 3. ER diagram

```mermaid
erDiagram
    users ||--o{ accounts : "owns (user wallets)"
    users ||--o{ transfers : initiates
    accounts ||--o{ transfers : "debit_account_id / credit_account_id"
    transfers ||--|{ ledger_entries : "has two or more"
    accounts ||--o{ ledger_entries : "posted to"
    transfers ||--o| transfers : "reversal_of_id"
    transfers ||--o{ transfer_audit : "status history"
    transfers ||--o{ risk_flags : "triggered"
    risk_rules ||--o{ risk_flags : "fired by"
    reconciliation_runs ||--o{ reconciliation_problems : reports

    users { bigint id PK  text name  text email UK  text phone UK  text kyc_status }
    accounts { bigint id PK  text kind  bigint user_id FK  text system_code UK  bigint balance_paise }
    transfers { bigint id PK  text type  text status  bigint amount_paise  bigint debit_account_id FK  bigint credit_account_id FK  bigint reversal_of_id UK  timestamptz created_at }
    ledger_entries { bigint id PK  bigint transfer_id FK  bigint account_id FK  text direction  bigint amount_paise }
    idempotency_keys { bigint id PK  text scope  uuid key  text request_hash  int response_code  text response_body }
    risk_rules { bigint id PK  text code UK  bigint threshold  int window_minutes  text action }
    risk_flags { bigint id PK  bigint transfer_id FK  bigint rule_id FK  text outcome  text explanation  text label }
    transfer_audit { bigint id PK  bigint transfer_id FK  text from_status  text to_status  text changed_by }
```

## 4. Why user wallets and system accounts share one table

Every ledger line needs an account on each side. If system accounts lived in their own table, every query over ledger lines would need a `UNION`, and the balance check would be written twice. One table means one locking rule, one balance column and one reconciliation check. The differences are enforced by a `CHECK`:

- a user wallet has a `user_id` and no `system_code`
- a system account has a `system_code` and no `user_id`
- only a user wallet is forbidden to go below zero (`kind = 'system' OR balance_paise >= 0`)

## 5. Balance: stored, computed, or both?

We store the balance and also compute it from ledger entries. The stored value is the lock target, so a transfer reads one row and updates one row. The ledger is the source of truth, and a nightly job checks that the two agree.

| Option | Cost |
|---|---|
| Computed only (`SUM` over ledger lines) | Every balance read and every transfer scans the account's history. The lock would have to be on something else, such as the account row. |
| Stored only | Nothing checks the number against the ledger. A bad write goes unnoticed. |
| **Both (chosen)** | Writes are two updates instead of one. Reads are fast. Reconciliation catches any drift. |

## 6. Constraints the database enforces

| Rule | Mechanism |
|---|---|
| Amounts are positive whole paise | `CHECK (amount_paise > 0)` on `transfers` and `ledger_entries`. `BIGINT`, never float. |
| User wallet never negative | `CHECK (kind = 'system' OR balance_paise >= 0)` on `accounts` |
| Ledger is append-only | `BEFORE UPDATE OR DELETE` trigger that raises an exception |
| Every transfer balances (debits = credits = amount, at least two lines) | Deferred constraint trigger, checked at COMMIT, so lines can be inserted after the transfer row |
| Held and rejected transfers have no ledger lines | The same deferred trigger |
| Each transfer reversed at most once | `UNIQUE (reversal_of_id)` |
| Idempotency key unique per scope | `UNIQUE (scope, key)` |
| Email and phone unique | `UNIQUE` on `users` |
| Fraud thresholds are positive and actions are known | `CHECK` on `risk_rules` |

## 7. Indexes, and what they cost on writes

| Index | Serves | Write cost |
|---|---|---|
| `ix_ledger_account_time (account_id, created_at, id)` | A wallet's statement, newest first | One more index update per ledger line |
| `ix_transfers_debit (debit_account_id, created_at)` | Velocity rule, statement questions | One more update per transfer |
| `ix_transfers_credit (credit_account_id, created_at)` | Statement questions, incoming transfers | One more update per transfer |
| `ix_transfers_created (created_at, id)` | Time-ordered scans | One more update per transfer |
| `ix_ledger_transfer (transfer_id)` | The deferred balance check, and reconciliation | One more update per ledger line |
| `ix_risk_flags_unexplained` (partial, `WHERE explanation IS NULL`) | The nightly explanation job | Small, because only unexplained flags are indexed |
| Unique indexes (idempotency, email, phone, reversal) | Correctness, not speed | Required |

## 8. Data we do not control

- **Email and phone** come from users and can change or be typed wrongly. Neither is a primary key. Both are unique, and the API lower-cases email before the uniqueness check.
- **Transfer notes** are user text. They are stored as data. They reach the LLM only inside a JSON field marked untrusted (see `app/services/flag_explainer.py`).
- **Provider references** are not part of this version. The idempotency key plays that role for client retries.
