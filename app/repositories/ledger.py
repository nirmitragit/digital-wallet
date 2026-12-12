"""Ledger SQL. There are no UPDATE or DELETE functions here, on purpose. The database also rejects them."""


def insert_entry(conn, transfer_id: int, account_id: int, direction: str, amount: int) -> None:
    conn.execute(
        "INSERT INTO ledger_entries (transfer_id, account_id, direction, amount_paise) VALUES (%s, %s, %s, %s)",
        (transfer_id, account_id, direction, amount),
    )


def statement(conn, account_id: int, limit: int, offset: int) -> list[dict]:
    # Newest first. Served by ix_ledger_account_time. OFFSET gets slower as it grows (see README).
    return conn.execute(
        "SELECT le.id, le.transfer_id, le.direction, le.amount_paise, le.created_at, "
        "       t.type, t.status, t.note "
        "FROM ledger_entries le JOIN transfers t ON t.id = le.transfer_id "
        "WHERE le.account_id = %s "
        "ORDER BY le.created_at DESC, le.id DESC LIMIT %s OFFSET %s",
        (account_id, limit, offset),
    ).fetchall()


def net_balance(conn, account_id: int) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(CASE WHEN direction = 'credit' THEN amount_paise ELSE -amount_paise END), 0) AS net "
        "FROM ledger_entries WHERE account_id = %s",
        (account_id,),
    ).fetchone()
    return row["net"]
