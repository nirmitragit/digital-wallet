"""Idempotency-key SQL. The unique (scope, key) constraint is what stops two identical requests from both running."""


def claim_key(conn, scope: str, key: str, request_hash: str):
    """Returns the new row, or None if this (scope, key) already exists.

    If another transaction is still inserting the same key, this statement waits for it to finish.
    """
    return conn.execute(
        "INSERT INTO idempotency_keys (scope, key, request_hash) VALUES (%s, %s, %s) "
        "ON CONFLICT (scope, key) DO NOTHING RETURNING id",
        (scope, key, request_hash),
    ).fetchone()


def get_key(conn, scope: str, key: str):
    return conn.execute(
        "SELECT id, request_hash, response_code, response_body FROM idempotency_keys "
        "WHERE scope = %s AND key = %s",
        (scope, key),
    ).fetchone()


def save_response(conn, key_id: int, status_code: int, body_text: str) -> None:
    conn.execute(
        "UPDATE idempotency_keys SET response_code = %s, response_body = %s WHERE id = %s",
        (status_code, body_text, key_id),
    )
