"""Fraud-rule SQL."""


def active_rules(conn) -> list[dict]:
    return conn.execute(
        "SELECT id, code, threshold, window_minutes, action FROM risk_rules WHERE active ORDER BY id"
    ).fetchall()


def count_outgoing(conn, wallet_ids: list[int], window_minutes: int) -> int:
    # Served by ix_transfers_debit (debit_account_id, created_at).
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM transfers "
        "WHERE debit_account_id = ANY(%s::bigint[]) AND type IN ('peer', 'withdrawal') "
        "AND status IN ('completed', 'held') "
        "AND created_at >= now() - (%s * interval '1 minute')",
        (wallet_ids, window_minutes),
    ).fetchone()
    return row["n"]


def insert_flag(conn, transfer_id: int, rule_id: int, outcome: str) -> None:
    conn.execute(
        "INSERT INTO risk_flags (transfer_id, rule_id, outcome) VALUES (%s, %s, %s)",
        (transfer_id, rule_id, outcome),
    )


def unexplained_flags(conn) -> list[dict]:
    return conn.execute(
        "SELECT f.id, f.transfer_id, f.outcome, r.code, r.description "
        "FROM risk_flags f JOIN risk_rules r ON r.id = f.rule_id "
        "WHERE f.explanation IS NULL AND f.created_at >= now() - interval '24 hours' ORDER BY f.id"
    ).fetchall()


def save_explanation(conn, flag_id: int, explanation: str, label: str) -> None:
    conn.execute(
        "UPDATE risk_flags SET explanation = %s, label = %s WHERE id = %s",
        (explanation, label, flag_id),
    )


def flags_for_transfer(conn, transfer_id: int) -> list[dict]:
    return conn.execute(
        "SELECT f.id, r.code, f.outcome, f.explanation, f.label FROM risk_flags f "
        "JOIN risk_rules r ON r.id = f.rule_id WHERE f.transfer_id = %s ORDER BY f.id",
        (transfer_id,),
    ).fetchall()
