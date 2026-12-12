"""Nightly reconciliation. Reads and reports. It never fixes anything.

All checks run in one REPEATABLE READ transaction, so they see one consistent snapshot. Transfers that
commit while the job runs cannot make the checks disagree with each other.
Only one run at a time: the run holds the job_locks row with FOR UPDATE NOWAIT.
"""

from datetime import datetime, timezone

import psycopg
from psycopg import IsolationLevel
from psycopg.rows import dict_row

from app.services.jobs import acquire_job_lock


def _problem(check: str, subject_id, expected, actual, detail: str) -> dict:
    return {"check": check, "subject_id": subject_id, "expected": expected, "actual": actual, "detail": detail}


def check_global_balance(conn) -> list[dict]:
    row = conn.execute(
        "SELECT COALESCE(SUM(amount_paise) FILTER (WHERE direction = 'debit'), 0) AS debits, "
        "       COALESCE(SUM(amount_paise) FILTER (WHERE direction = 'credit'), 0) AS credits "
        "FROM ledger_entries"
    ).fetchone()
    if row["debits"] == row["credits"]:
        return []
    return [_problem("global_balance", None, row["debits"], row["credits"],
                     "total debits do not equal total credits")]


def check_transfer_balance(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT t.id, t.amount_paise AS amount, "
        "       COALESCE(SUM(le.amount_paise) FILTER (WHERE le.direction = 'debit'), 0) AS debits, "
        "       COALESCE(SUM(le.amount_paise) FILTER (WHERE le.direction = 'credit'), 0) AS credits, "
        "       COUNT(le.id) AS entries "
        "FROM transfers t LEFT JOIN ledger_entries le ON le.transfer_id = t.id "
        "WHERE t.status IN ('completed', 'reversed') "
        "GROUP BY t.id, t.amount_paise "
        "HAVING COUNT(le.id) > 0 AND ("
        "   COUNT(le.id) < 2"
        "   OR COALESCE(SUM(le.amount_paise) FILTER (WHERE le.direction = 'debit'), 0)"
        "      <> COALESCE(SUM(le.amount_paise) FILTER (WHERE le.direction = 'credit'), 0)"
        "   OR COALESCE(SUM(le.amount_paise) FILTER (WHERE le.direction = 'debit'), 0) <> t.amount_paise)"
    ).fetchall()
    return [_problem("transfer_unbalanced", r["id"], r["amount"], r["debits"],
                     f"debits={r['debits']} credits={r['credits']} entries={r['entries']}") for r in rows]


def check_transfers_without_entries(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT t.id FROM transfers t "
        "WHERE t.status IN ('completed', 'reversed') "
        "AND NOT EXISTS (SELECT 1 FROM ledger_entries le WHERE le.transfer_id = t.id)"
    ).fetchall()
    return [_problem("transfer_without_entries", r["id"], 2, 0, "completed transfer has no ledger entries")
            for r in rows]


def check_entries_on_inactive_transfers(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT t.id, COUNT(le.id) AS entries FROM transfers t "
        "JOIN ledger_entries le ON le.transfer_id = t.id "
        "WHERE t.status IN ('held', 'rejected') GROUP BY t.id"
    ).fetchall()
    return [_problem("entries_on_inactive_transfer", r["id"], 0, r["entries"],
                     "held or rejected transfer has ledger entries") for r in rows]


def check_orphan_entries(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT le.id FROM ledger_entries le LEFT JOIN transfers t ON t.id = le.transfer_id "
        "WHERE t.id IS NULL"
    ).fetchall()
    return [_problem("orphan_entry", r["id"], 1, 0, "ledger entry has no transfer") for r in rows]


def check_stored_balances(conn) -> list[dict]:
    """Each account's stored balance must equal its ledger total. User wallets must not be negative."""
    rows = conn.execute(
        "SELECT a.id, a.kind, a.balance_paise AS stored, "
        "       COALESCE(SUM(CASE WHEN le.direction = 'credit' THEN le.amount_paise "
        "                         ELSE -le.amount_paise END), 0) AS computed "
        "FROM accounts a LEFT JOIN ledger_entries le ON le.account_id = a.id "
        "GROUP BY a.id, a.kind, a.balance_paise "
        "HAVING a.balance_paise <> COALESCE(SUM(CASE WHEN le.direction = 'credit' THEN le.amount_paise "
        "                                           ELSE -le.amount_paise END), 0) "
        "    OR (a.kind = 'user_wallet' AND COALESCE(SUM(CASE WHEN le.direction = 'credit' THEN le.amount_paise "
        "                                                    ELSE -le.amount_paise END), 0) < 0)"
    ).fetchall()
    problems: list[dict] = []
    for r in rows:
        if r["stored"] != r["computed"]:
            problems.append(_problem("stored_balance_mismatch", r["id"], r["computed"], r["stored"],
                                     "stored balance differs from the sum of ledger entries"))
        if r["kind"] == "user_wallet" and r["computed"] < 0:
            problems.append(_problem("overdraft", r["id"], 0, r["computed"], "user wallet is negative"))
    return problems


CHECKS = [
    check_global_balance,
    check_transfer_balance,
    check_transfers_without_entries,
    check_entries_on_inactive_transfers,
    check_orphan_entries,
    check_stored_balances,
]


def run_reconciliation(database_url: str, *, actor: str = "scheduler") -> dict:
    started_at = datetime.now(timezone.utc)
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        conn.isolation_level = IsolationLevel.REPEATABLE_READ
        with conn.transaction():
            if not acquire_job_lock(conn, "reconciliation"):
                return {"status": "skipped", "reason": "another reconciliation run is in progress",
                        "problem_count": 0, "problems": []}

            problems: list[dict] = []
            for check in CHECKS:
                problems.extend(check(conn))

            status = "ok" if not problems else "problems_found"
            run_id = conn.execute(
                "INSERT INTO reconciliation_runs (started_at, finished_at, status, checks_run, problem_count) "
                "VALUES (%s, now(), %s, %s, %s) RETURNING id",
                (started_at, status, len(CHECKS), len(problems)),
            ).fetchone()["id"]
            for p in problems:
                conn.execute(
                    "INSERT INTO reconciliation_problems (run_id, check_name, subject_id, expected, actual, detail) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    (run_id, p["check"], p["subject_id"], p["expected"], p["actual"], p["detail"]),
                )
    return {"status": status, "run_id": run_id, "checks_run": len(CHECKS),
            "problem_count": len(problems), "problems": problems, "actor": actor}
