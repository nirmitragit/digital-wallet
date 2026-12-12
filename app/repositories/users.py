"""User and wallet-creation SQL."""


def insert_user(conn, name: str, email: str, phone: str) -> dict:
    return conn.execute(
        "INSERT INTO users (name, email, phone) VALUES (%s, %s, %s) "
        "RETURNING id, name, email, phone, kyc_status, created_at",
        (name, email, phone),
    ).fetchone()


def get_user(conn, user_id: int):
    return conn.execute(
        "SELECT id, name, email, phone, kyc_status, created_at FROM users WHERE id = %s", (user_id,)
    ).fetchone()


def find_users_by_name(conn, name: str) -> list[dict]:
    return conn.execute(
        "SELECT id, name FROM users WHERE lower(name) = lower(%s) ORDER BY id", (name.strip(),)
    ).fetchall()


def insert_wallet(conn, user_id: int, name: str) -> dict:
    return conn.execute(
        "INSERT INTO accounts (kind, user_id, name) VALUES ('user_wallet', %s, %s) "
        "RETURNING id, user_id, name, balance_paise, created_at",
        (user_id, name),
    ).fetchone()
