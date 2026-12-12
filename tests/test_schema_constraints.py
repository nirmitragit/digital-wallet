"""The database itself refuses invalid money states. These tests go around the API on purpose."""

import psycopg
import pytest
from psycopg.rows import dict_row

from tests.helpers import TEST_URL, make_user, make_wallet, sql_one, top_up


def _wallet_with_money(client, paise=50000):
    user = make_user(client, "Asha", "asha@example.com", "+919800000001")
    wallet = make_wallet(client, user["id"])
    assert top_up(client, user["id"], wallet["id"], paise).status_code == 201
    return user, wallet


def test_ledger_entries_cannot_be_updated(client):
    _wallet_with_money(client)
    with psycopg.connect(TEST_URL, autocommit=True) as conn:
        with pytest.raises(psycopg.Error, match="append-only"):
            conn.execute("UPDATE ledger_entries SET amount_paise = 1")


def test_ledger_entries_cannot_be_deleted(client):
    _wallet_with_money(client)
    with psycopg.connect(TEST_URL, autocommit=True) as conn:
        with pytest.raises(psycopg.Error, match="append-only"):
            conn.execute("DELETE FROM ledger_entries")


def test_user_wallet_balance_cannot_go_negative(client):
    _, wallet = _wallet_with_money(client)
    with psycopg.connect(TEST_URL, autocommit=True) as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE accounts SET balance_paise = -1 WHERE id = %s", (wallet["id"],))


def test_system_accounts_may_go_negative(client):
    with psycopg.connect(TEST_URL, autocommit=True) as conn:
        conn.execute("UPDATE accounts SET balance_paise = -100 WHERE system_code = 'cash_in'")


def test_unbalanced_transfer_is_rejected_at_commit(client):
    """Only a debit is written, with no matching credit. The deferred trigger refuses the commit."""
    _, wallet = _wallet_with_money(client)
    cash_in = sql_one("SELECT id FROM accounts WHERE system_code = 'cash_in'")["id"]
    with psycopg.connect(TEST_URL, row_factory=dict_row) as conn:
        with pytest.raises(psycopg.Error, match="unbalanced"):
            with conn.transaction():
                transfer = conn.execute(
                    "INSERT INTO transfers (type, status, amount_paise, debit_account_id, credit_account_id) "
                    "VALUES ('top_up', 'completed', 700, %s, %s) RETURNING id",
                    (cash_in, wallet["id"]),
                ).fetchone()
                conn.execute(
                    "INSERT INTO ledger_entries (transfer_id, account_id, direction, amount_paise) "
                    "VALUES (%s, %s, 'debit', 700)",
                    (transfer["id"], cash_in),
                )


def test_zero_amount_transfer_is_rejected_by_database(client):
    _, wallet = _wallet_with_money(client)
    cash_in = sql_one("SELECT id FROM accounts WHERE system_code = 'cash_in'")["id"]
    with psycopg.connect(TEST_URL, autocommit=True) as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO transfers (type, status, amount_paise, debit_account_id, credit_account_id) "
                "VALUES ('top_up', 'completed', 0, %s, %s)",
                (cash_in, wallet["id"]),
            )


def test_each_transfer_can_be_reversed_at_most_once(client):
    """reversal_of_id is UNIQUE, so the database backs up the service's status check."""
    _, wallet = _wallet_with_money(client)
    original = sql_one("SELECT id FROM transfers WHERE credit_account_id = %s", (wallet["id"],))
    cash_in = sql_one("SELECT id FROM accounts WHERE system_code = 'cash_in'")["id"]
    insert = (
        "INSERT INTO transfers (type, status, amount_paise, debit_account_id, credit_account_id, reversal_of_id) "
        "VALUES ('reversal', 'held', 1, %s, %s, %s)"
    )
    with psycopg.connect(TEST_URL, autocommit=True) as conn:
        conn.execute(insert, (wallet["id"], cash_in, original["id"]))  # first reversal is accepted
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(insert, (wallet["id"], cash_in, original["id"]))  # second is refused


def test_idempotency_key_is_unique_per_scope(client):
    with psycopg.connect(TEST_URL, autocommit=True) as conn:
        key = "11111111-1111-4111-8111-111111111111"
        conn.execute("INSERT INTO idempotency_keys (scope, key, request_hash) VALUES ('user:1', %s, 'x')", (key,))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute("INSERT INTO idempotency_keys (scope, key, request_hash) VALUES ('user:1', %s, 'y')", (key,))
        conn.execute("INSERT INTO idempotency_keys (scope, key, request_hash) VALUES ('user:2', %s, 'z')", (key,))
