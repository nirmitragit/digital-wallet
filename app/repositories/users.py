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


def find_counterparties_by_name(conn, wallet_ids: list[int], name: str) -> list[dict]:
    """Users who share at least one transfer with the given wallets and have this name.

    A statement question names someone the caller has paid or been paid by, so only those people count.
    Matching every user in the system would make common names ambiguous.
    """
    return conn.execute(
        "SELECT DISTINCT u.id, u.name FROM transfers t "
        "JOIN accounts a ON a.id = CASE WHEN t.debit_account_id = ANY(%(w)s) "
        "                               THEN t.credit_account_id ELSE t.debit_account_id END "
        "JOIN users u ON u.id = a.user_id "
        "WHERE (t.debit_account_id = ANY(%(w)s) OR t.credit_account_id = ANY(%(w)s)) "
        "  AND lower(u.name) = lower(%(name)s) "
        "ORDER BY u.id",
        {"w": wallet_ids, "name": name.strip()},
    ).fetchall()


def insert_wallet(conn, user_id: int, name: str) -> dict:
    return conn.execute(
        "INSERT INTO accounts (kind, user_id, name) VALUES ('user_wallet', %s, %s) "
        "RETURNING id, user_id, name, balance_paise, created_at",
        (user_id, name),
    ).fetchone()
