"""The money path. Every function here runs inside the transaction its caller opened and never commits.

Transaction boundaries: the request handler opens one transaction (app/services/idempotency.py). The
transfer, its ledger entries, the balance updates and the audit row all commit together, or none do.

Lock order: account rows are locked with SELECT ... FOR UPDATE in ascending id order, so two transfers
over the same accounts cannot wait on each other in a cycle (the deadlock case in the brief).
Reversals and releases lock the transfer row first, then the accounts. Ordinary posts never lock a
transfer row, so no cycle is possible.

Isolation: READ COMMITTED (the Postgres default) is enough here. Correctness comes from the row locks
plus re-reading the balance while holding them, not from SERIALIZABLE retries (see docs/isolation.md).
"""

from datetime import datetime, time, timezone

from app.errors import ConflictError, InsufficientFundsError, NotFoundError, RuleViolationError
from app.repositories import accounts as accounts_repo
from app.repositories import ledger as ledger_repo
from app.repositories import risk as risk_repo
from app.repositories import transfers as transfers_repo
from app.services import risk as risk_service

SCREENED_TYPES = {"peer", "withdrawal"}  # fraud rules run on money leaving a user's wallet


def _lock_accounts_in_order(conn, *account_ids: int) -> dict[int, dict]:
    locked: dict[int, dict] = {}
    for account_id in sorted(set(account_ids)):
        row = accounts_repo.lock_account(conn, account_id)
        if row is None:
            raise NotFoundError("Account not found")
        locked[account_id] = row
    return locked


def _check_funds(locked: dict[int, dict], debit_id: int, amount: int) -> None:
    debit = locked[debit_id]
    # Checked under the row lock, so the value cannot change between this read and the update.
    if debit["kind"] == "user_wallet" and debit["balance_paise"] < amount:
        raise InsufficientFundsError(f"Insufficient funds: balance is {debit['balance_paise']} paise")


def _write_entries(conn, transfer_id: int, debit_id: int, credit_id: int, amount: int) -> None:
    # Two lines that cancel out. The deferred trigger in the database checks they balance at COMMIT.
    ledger_repo.insert_entry(conn, transfer_id, debit_id, "debit", amount)
    ledger_repo.insert_entry(conn, transfer_id, credit_id, "credit", amount)
    accounts_repo.apply_delta(conn, debit_id, -amount)  # stored balances, kept in step with the ledger
    accounts_repo.apply_delta(conn, credit_id, amount)


def _post(conn, *, transfer_type: str, debit_id: int, credit_id: int, amount: int, actor: str,
          initiated_by: int | None, note: str | None = None, reversal_of_id: int | None = None) -> dict:
    if amount <= 0:
        raise RuleViolationError("Amount must be greater than 0")
    if debit_id == credit_id:
        raise RuleViolationError("Source and destination must be different accounts")

    # 1. Lock both accounts, lowest id first.
    locked = _lock_accounts_in_order(conn, debit_id, credit_id)
    # 2. Re-check funds while holding the lock.
    _check_funds(locked, debit_id, amount)

    # 3. Fraud rules run inside this transaction, before anything is written.
    triggered: list[dict] = []
    if transfer_type in SCREENED_TYPES and initiated_by is not None:
        wallet_ids = accounts_repo.wallet_ids_for_users(conn, [initiated_by])
        triggered = risk_service.screen(conn, amount=amount, sender_wallet_ids=wallet_ids)
    hold = any(rule["action"] == "hold" for rule in triggered)
    status = "held" if hold else "completed"

    # 4. Record the business event, its audit row and any flags.
    transfer = transfers_repo.insert_transfer(
        conn, type_=transfer_type, status=status, amount=amount, debit_id=debit_id, credit_id=credit_id,
        initiated_by=initiated_by, reversal_of_id=reversal_of_id, note=note,
    )
    transfers_repo.insert_audit(conn, transfer["id"], None, status, actor)
    for rule in triggered:
        risk_repo.insert_flag(conn, transfer["id"], rule["id"], rule["action"])

    # 5. A held transfer moves no money until an admin releases it.
    if status == "completed":
        _write_entries(conn, transfer["id"], debit_id, credit_id, amount)
    return transfer


def _system_id(conn, code: str) -> int:
    return accounts_repo.system_account_id(conn, code)


def top_up(conn, *, wallet_id: int, amount: int, user_id: int) -> dict:
    return _post(
        conn, transfer_type="top_up", debit_id=_system_id(conn, "cash_in"), credit_id=wallet_id,
        amount=amount, actor=f"user:{user_id}", initiated_by=user_id,
    )


def withdraw(conn, *, wallet_id: int, amount: int, user_id: int) -> dict:
    return _post(
        conn, transfer_type="withdrawal", debit_id=wallet_id, credit_id=_system_id(conn, "cash_out"),
        amount=amount, actor=f"user:{user_id}", initiated_by=user_id,
    )


def peer_transfer(conn, *, from_wallet_id: int, to_wallet_id: int, amount: int, note: str | None,
                  user_id: int) -> dict:
    if from_wallet_id == to_wallet_id:
        raise RuleViolationError("Cannot send money to the same wallet")
    if accounts_repo.get_wallet(conn, to_wallet_id) is None:
        raise NotFoundError("Recipient wallet not found")
    return _post(
        conn, transfer_type="peer", debit_id=from_wallet_id, credit_id=to_wallet_id, amount=amount,
        actor=f"user:{user_id}", initiated_by=user_id, note=note,
    )


def reverse(conn, *, transfer_id: int, actor: str, user_id: int | None) -> dict:
    """Creates a reversal transfer that points at the original. Ledger rows are never edited."""
    original = transfers_repo.lock_transfer(conn, transfer_id)
    if original is None:
        raise NotFoundError("Transfer not found")
    if original["status"] != "completed":
        raise ConflictError(f"Only completed transfers can be reversed (status is {original['status']})")
    if original["type"] == "reversal":
        raise ConflictError("A reversal cannot be reversed")

    reversal = _post(
        conn, transfer_type="reversal", debit_id=original["credit_account_id"],
        credit_id=original["debit_account_id"], amount=original["amount_paise"], actor=actor,
        initiated_by=user_id, reversal_of_id=original["id"],
    )
    transfers_repo.set_status(conn, original["id"], "reversed")
    transfers_repo.insert_audit(conn, original["id"], "completed", "reversed", actor)
    return reversal


def release(conn, *, transfer_id: int, actor: str) -> dict:
    transfer = transfers_repo.lock_transfer(conn, transfer_id)
    if transfer is None:
        raise NotFoundError("Transfer not found")
    if transfer["status"] != "held":
        raise ConflictError(f"Only held transfers can be released (status is {transfer['status']})")

    locked = _lock_accounts_in_order(conn, transfer["debit_account_id"], transfer["credit_account_id"])
    _check_funds(locked, transfer["debit_account_id"], transfer["amount_paise"])
    _write_entries(conn, transfer["id"], transfer["debit_account_id"], transfer["credit_account_id"],
                   transfer["amount_paise"])
    transfers_repo.set_status(conn, transfer["id"], "completed")
    transfers_repo.insert_audit(conn, transfer["id"], "held", "completed", actor)
    return transfers_repo.get_transfer(conn, transfer["id"])


def reject(conn, *, transfer_id: int, actor: str) -> dict:
    transfer = transfers_repo.lock_transfer(conn, transfer_id)
    if transfer is None:
        raise NotFoundError("Transfer not found")
    if transfer["status"] != "held":
        raise ConflictError(f"Only held transfers can be rejected (status is {transfer['status']})")
    transfers_repo.set_status(conn, transfer["id"], "rejected")
    transfers_repo.insert_audit(conn, transfer["id"], "held", "rejected", actor)
    return transfers_repo.get_transfer(conn, transfer["id"])


def day_bounds(day_start, day_end_exclusive) -> tuple[datetime, datetime]:
    """Dates to UTC timestamps. Statement questions use whole UTC days."""
    start = datetime.combine(day_start, time.min, tzinfo=timezone.utc)
    end = datetime.combine(day_end_exclusive, time.min, tzinfo=timezone.utc)
    return start, end
