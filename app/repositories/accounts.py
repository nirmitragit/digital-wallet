"""Account SQL. apply_delta assumes the caller already holds the account's row lock (see app/services/money.py)."""


def lock_account(conn, account_id: int):
    return conn.execute(
        "SELECT id, kind, user_id, balance_paise FROM accounts WHERE id = %s FOR UPDATE",
        (account_id,),
    ).fetchone()


def get_wallet(conn, wallet_id: int):
    return conn.execute(
        "SELECT id, user_id, name, balance_paise, created_at FROM accounts "
        "WHERE id = %s AND kind = 'user_wallet'",
        (wallet_id,),
    ).fetchone()


def wallets_for_user(conn, user_id: int) -> list[dict]:
    return conn.execute(
        "SELECT id, name, balance_paise, created_at FROM accounts "
        "WHERE kind = 'user_wallet' AND user_id = %s ORDER BY id",
        (user_id,),
    ).fetchall()


def wallet_ids_for_users(conn, user_ids: list[int]) -> list[int]:
    rows = conn.execute(
        "SELECT id FROM accounts WHERE kind = 'user_wallet' AND user_id = ANY(%s::bigint[])",
        (user_ids,),
    ).fetchall()
    return [row["id"] for row in rows]


def system_account_id(conn, code: str) -> int:
    row = conn.execute("SELECT id FROM accounts WHERE system_code = %s", (code,)).fetchone()
    if row is None:
        raise RuntimeError(f"System account {code!r} is missing. Run the migrations.")
    return row["id"]


def apply_delta(conn, account_id: int, delta: int) -> None:
    # The CHECK constraint on accounts is the backstop: a user wallet cannot go below zero.
    conn.execute(
        "UPDATE accounts SET balance_paise = balance_paise + %s WHERE id = %s",
        (delta, account_id),
    )
