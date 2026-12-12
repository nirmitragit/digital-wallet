"""Transfer, audit and statement-question SQL."""

from datetime import datetime

COLUMNS = (
    "id, type, status, amount_paise, debit_account_id, credit_account_id, "
    "initiated_by, reversal_of_id, note, created_at"
)


def insert_transfer(conn, *, type_: str, status: str, amount: int, debit_id: int, credit_id: int,
                    initiated_by: int | None, reversal_of_id: int | None, note: str | None) -> dict:
    return conn.execute(
        f"INSERT INTO transfers (type, status, amount_paise, debit_account_id, credit_account_id, "
        f"initiated_by, reversal_of_id, note) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING {COLUMNS}",
        (type_, status, amount, debit_id, credit_id, initiated_by, reversal_of_id, note),
    ).fetchone()


def get_transfer(conn, transfer_id: int):
    return conn.execute(f"SELECT {COLUMNS} FROM transfers WHERE id = %s", (transfer_id,)).fetchone()


def lock_transfer(conn, transfer_id: int):
    return conn.execute(f"SELECT {COLUMNS} FROM transfers WHERE id = %s FOR UPDATE", (transfer_id,)).fetchone()


def set_status(conn, transfer_id: int, status: str) -> None:
    conn.execute("UPDATE transfers SET status = %s WHERE id = %s", (status, transfer_id))


def insert_audit(conn, transfer_id: int, from_status: str | None, to_status: str, changed_by: str) -> None:
    conn.execute(
        "INSERT INTO transfer_audit (transfer_id, from_status, to_status, changed_by) VALUES (%s, %s, %s, %s)",
        (transfer_id, from_status, to_status, changed_by),
    )


def audit_for(conn, transfer_id: int) -> list[dict]:
    return conn.execute(
        "SELECT from_status, to_status, changed_by, changed_at FROM transfer_audit "
        "WHERE transfer_id = %s ORDER BY id",
        (transfer_id,),
    ).fetchall()


def held(conn) -> list[dict]:
    return conn.execute(f"SELECT {COLUMNS} FROM transfers WHERE status = 'held' ORDER BY id").fetchall()


def recent_for_account(conn, account_id: int, limit: int) -> list[dict]:
    return conn.execute(
        f"SELECT {COLUMNS} FROM transfers WHERE debit_account_id = %s OR credit_account_id = %s "
        f"ORDER BY created_at DESC, id DESC LIMIT %s",
        (account_id, account_id, limit),
    ).fetchall()


def peer_between(conn, from_ids: list[int], to_ids: list[int], start: datetime, end: datetime) -> list[dict]:
    """Completed peer transfers from any of from_ids to any of to_ids in [start, end)."""
    return conn.execute(
        "SELECT id, amount_paise FROM transfers "
        "WHERE status = 'completed' AND type = 'peer' "
        "AND debit_account_id = ANY(%s::bigint[]) AND credit_account_id = ANY(%s::bigint[]) "
        "AND created_at >= %s AND created_at < %s ORDER BY id",
        (from_ids, to_ids, start, end),
    ).fetchall()


def touching_accounts(conn, account_ids: list[int], start: datetime, end: datetime,
                      limit: int | None = None) -> list[dict]:
    """Completed top-ups, peer transfers and withdrawals that touch any of account_ids. Largest first."""
    return conn.execute(
        "SELECT id, type, amount_paise, created_at FROM transfers "
        "WHERE status = 'completed' AND type IN ('top_up', 'peer', 'withdrawal') "
        "AND (debit_account_id = ANY(%s::bigint[]) OR credit_account_id = ANY(%s::bigint[])) "
        "AND created_at >= %s AND created_at < %s "
        "ORDER BY amount_paise DESC, id LIMIT %s",
        (account_ids, account_ids, start, end, limit if limit is not None else 1_000_000_000),
    ).fetchall()
