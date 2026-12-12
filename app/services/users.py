"""User and wallet management. Owns: email and phone uniqueness, and wallet ownership checks."""

import psycopg

from app.errors import ConflictError, NotFoundError
from app.repositories import accounts as accounts_repo
from app.repositories import users as users_repo
from app.schemas import UserIn


def create_user(conn, data: UserIn) -> dict:
    try:
        with conn.transaction():  # savepoint: a unique violation rolls back only this insert
            return users_repo.insert_user(conn, data.name, data.email, data.phone)
    except psycopg.errors.UniqueViolation as exc:
        field = "email" if "email" in str(exc) else "phone"
        raise ConflictError(f"A user with this {field} already exists") from exc


def create_wallet(conn, user_id: int, name: str) -> dict:
    if users_repo.get_user(conn, user_id) is None:
        raise NotFoundError("User not found")
    return users_repo.insert_wallet(conn, user_id, name)


def require_owned_wallet(conn, wallet_id: int, user_id: int) -> dict:
    """Wallets that belong to someone else return 404, so the API does not reveal that they exist."""
    wallet = accounts_repo.get_wallet(conn, wallet_id)
    if wallet is None or wallet["user_id"] != user_id:
        raise NotFoundError("Wallet not found")
    return wallet
