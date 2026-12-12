"""Reconciliation must report exactly what was corrupted, and nothing else.

Each corruption is made directly in SQL, the way a bad migration or a DBA mistake would. The append-only
trigger is disabled only for the corruption itself, then enabled again.
"""

import psycopg
import pytest

from app.services.reconciliation import run_reconciliation
from tests.helpers import TEST_URL, balance, make_user, make_wallet, send, sql, sql_one, top_up


def _seed_transfers(client):
    asha = make_user(client, "Asha", "asha@example.com", "+919800000001")
    rahul = make_user(client, "Rahul", "rahul@example.com", "+919800000002")
    asha_w = make_wallet(client, asha["id"])
    rahul_w = make_wallet(client, rahul["id"])
    top_up(client, asha["id"], asha_w["id"], 500000)
    for amount in (1000, 2000, 3000):
        assert send(client, asha["id"], asha_w["id"], rahul_w["id"], amount).status_code == 201
    return asha, rahul, asha_w, rahul_w


def _problems(result: dict) -> set[tuple[str, int | None]]:
    return {(p["check"], p["subject_id"]) for p in result["problems"]}


def _corrupt(sql_statement: str, params: tuple = ()):
    with psycopg.connect(TEST_URL, autocommit=True) as conn:
        conn.execute("ALTER TABLE ledger_entries DISABLE TRIGGER ledger_entries_append_only")
        try:
            conn.execute(sql_statement, params)
        finally:
            conn.execute("ALTER TABLE ledger_entries ENABLE TRIGGER ledger_entries_append_only")


def test_clean_ledger_reports_no_problems(client):
    _seed_transfers(client)
    result = run_reconciliation(TEST_URL)
    assert result["status"] == "ok"
    assert result["problem_count"] == 0


def test_changed_entry_amount_is_reported_exactly(client):
    asha, _, asha_w, _ = _seed_transfers(client)
    debit = sql_one("SELECT id, transfer_id, account_id FROM ledger_entries "
                    "WHERE direction = 'debit' AND account_id = %s ORDER BY id LIMIT 1", (asha_w["id"],))
    _corrupt("UPDATE ledger_entries SET amount_paise = amount_paise + 100 WHERE id = %s", (debit["id"],))

    result = run_reconciliation(TEST_URL)

    assert _problems(result) == {
        ("global_balance", None),
        ("transfer_unbalanced", debit["transfer_id"]),
        ("stored_balance_mismatch", asha_w["id"]),
    }


def test_deleted_credit_is_reported_exactly(client):
    _, _, _, rahul_w = _seed_transfers(client)
    credit = sql_one("SELECT id, transfer_id FROM ledger_entries "
                     "WHERE direction = 'credit' AND account_id = %s ORDER BY id LIMIT 1", (rahul_w["id"],))
    _corrupt("DELETE FROM ledger_entries WHERE id = %s", (credit["id"],))

    result = run_reconciliation(TEST_URL)

    assert _problems(result) == {
        ("global_balance", None),
        ("transfer_unbalanced", credit["transfer_id"]),
        ("stored_balance_mismatch", rahul_w["id"]),
    }


def test_three_corruptions_in_one_run_are_reported_exactly(client):
    """The brief's acceptance test: change one entry's amount, delete one credit, change one stored balance.

    One corruption can break more than one invariant (an entry change unbalances its transfer, the global
    totals, and the stored balance of its account), so the report is the union of what each corruption breaks.
    Nothing outside that union may appear.
    """
    asha, _, asha_w, _ = _seed_transfers(client)
    cash_in = sql_one("SELECT id FROM accounts WHERE system_code = 'cash_in'")
    # Corrupt three different transfers so each problem can be traced to exactly one corruption.
    debit = sql_one("SELECT id, transfer_id FROM ledger_entries "
                    "WHERE direction = 'debit' AND account_id = %s ORDER BY id LIMIT 1", (asha_w["id"],))
    credit = sql_one("SELECT id, transfer_id, account_id FROM ledger_entries "
                     "WHERE direction = 'credit' AND account_id IN (SELECT id FROM accounts WHERE kind = 'user_wallet') "
                     "ORDER BY id DESC LIMIT 1")
    _corrupt("UPDATE ledger_entries SET amount_paise = amount_paise + 100 WHERE id = %s", (debit["id"],))
    _corrupt("DELETE FROM ledger_entries WHERE id = %s", (credit["id"],))
    sql("UPDATE accounts SET balance_paise = balance_paise + 1 WHERE id = %s", (cash_in["id"],))
    assert debit["transfer_id"] != credit["transfer_id"]

    result = run_reconciliation(TEST_URL)

    assert _problems(result) == {
        ("global_balance", None),
        ("transfer_unbalanced", debit["transfer_id"]),
        ("transfer_unbalanced", credit["transfer_id"]),
        ("stored_balance_mismatch", asha_w["id"]),
        ("stored_balance_mismatch", credit["account_id"]),
        ("stored_balance_mismatch", cash_in["id"]),
    }


def test_changed_stored_balance_is_reported_exactly(client):
    _, _, asha_w, _ = _seed_transfers(client)
    sql("UPDATE accounts SET balance_paise = balance_paise + 1 WHERE id = %s", (asha_w["id"],))

    result = run_reconciliation(TEST_URL)

    assert _problems(result) == {("stored_balance_mismatch", asha_w["id"])}


def test_second_run_is_skipped_while_first_holds_the_job_lock(client):
    _seed_transfers(client)
    with psycopg.connect(TEST_URL) as holder:
        with holder.transaction():
            holder.execute("SELECT job_name FROM job_locks WHERE job_name = 'reconciliation' FOR UPDATE")
            result = run_reconciliation(TEST_URL)
    assert result["status"] == "skipped"


def test_reconciliation_results_are_saved(client):
    _, _, asha_w, _ = _seed_transfers(client)
    sql("UPDATE accounts SET balance_paise = balance_paise + 1 WHERE id = %s", (asha_w["id"],))
    result = run_reconciliation(TEST_URL)

    run = sql_one("SELECT status, checks_run, problem_count FROM reconciliation_runs WHERE id = %s", (result["run_id"],))
    assert run == {"status": "problems_found", "checks_run": 6, "problem_count": 1}
    saved = sql("SELECT check_name, subject_id FROM reconciliation_problems WHERE run_id = %s", (result["run_id"],))
    assert [(s["check_name"], s["subject_id"]) for s in saved] == [("stored_balance_mismatch", asha_w["id"])]


def test_balances_still_match_after_normal_activity(client):
    asha, rahul, asha_w, rahul_w = _seed_transfers(client)
    assert balance(client, asha["id"], asha_w["id"]) == 494000
    assert balance(client, rahul["id"], rahul_w["id"]) == 6000
    assert run_reconciliation(TEST_URL)["status"] == "ok"


@pytest.mark.parametrize("wallet_kind", ["user", "system"])
def test_check_covers_system_accounts_too(client, wallet_kind):
    _seed_transfers(client)
    target = "cash_in" if wallet_kind == "system" else None
    if target:
        sql("UPDATE accounts SET balance_paise = balance_paise - 5 WHERE system_code = %s", (target,))
        account = sql_one("SELECT id FROM accounts WHERE system_code = %s", (target,))
        assert _problems(run_reconciliation(TEST_URL)) == {("stored_balance_mismatch", account["id"])}
    else:
        assert run_reconciliation(TEST_URL)["status"] == "ok"
