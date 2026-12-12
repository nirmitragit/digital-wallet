"""Test helpers: HTTP calls with the right headers, and direct SQL for checks the API does not expose."""

import uuid

import psycopg
from psycopg.rows import dict_row

from app.config import settings

TEST_URL = settings.test_database_url


def call(client, method: str, path: str, *, user: int | None = None, actor: str | None = None,
         body: dict | None = None, key: str | None = None):
    headers: dict[str, str] = {}
    if method == "POST":
        # key="" means "send an empty header", which the API must treat as missing.
        headers["Idempotency-Key"] = key if key is not None else str(uuid.uuid4())
    if user is not None:
        headers["X-User-Id"] = str(user)
    if actor is not None:
        headers["X-Actor"] = actor
    return client.request(method, path, json=body, headers=headers)


def make_user(client, name: str, email: str, phone: str) -> dict:
    r = call(client, "POST", "/users", body={"name": name, "email": email, "phone": phone})
    assert r.status_code == 201, r.text
    return r.json()


def make_wallet(client, user_id: int, name: str = "Main") -> dict:
    r = call(client, "POST", f"/users/{user_id}/wallets", user=user_id, body={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


def top_up(client, user_id: int, wallet_id: int, paise: int):
    return call(client, "POST", f"/wallets/{wallet_id}/top-ups", user=user_id, body={"amount_paise": paise})


def send(client, user_id: int, from_wallet: int, to_wallet: int, paise: int, note: str | None = None,
         key: str | None = None):
    body = {"from_wallet_id": from_wallet, "to_wallet_id": to_wallet, "amount_paise": paise}
    if note is not None:
        body["note"] = note
    return call(client, "POST", "/transfers", user=user_id, body=body, key=key)


def balance(client, user_id: int, wallet_id: int) -> int:
    r = call(client, "GET", f"/wallets/{wallet_id}/balance", user=user_id)
    assert r.status_code == 200, r.text
    return r.json()["balance_paise"]


def sql(query: str, params: tuple = ()) -> list[dict]:
    with psycopg.connect(TEST_URL, row_factory=dict_row, autocommit=True) as conn:
        cur = conn.execute(query, params)
        return cur.fetchall() if cur.description else []  # UPDATE/INSERT without RETURNING produce no rows


def sql_one(query: str, params: tuple = ()):
    rows = sql(query, params)
    return rows[0] if rows else None
