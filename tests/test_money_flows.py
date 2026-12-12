"""Business rules through the HTTP API: transfers, funds, reversals, holds and statements."""

from tests.helpers import balance, call, make_user, make_wallet, send, sql, sql_one, top_up


def _setup(client):
    asha = make_user(client, "Asha", "asha@example.com", "+919800000001")
    rahul = make_user(client, "Rahul", "rahul@example.com", "+919800000002")
    asha_w = make_wallet(client, asha["id"])
    rahul_w = make_wallet(client, rahul["id"])
    return asha, rahul, asha_w, rahul_w


def test_top_up_writes_two_balanced_entries(client):
    asha, _, asha_w, _ = _setup(client)
    r = top_up(client, asha["id"], asha_w["id"], 50000)

    assert r.status_code == 201, r.text
    assert r.json()["status"] == "completed"
    assert balance(client, asha["id"], asha_w["id"]) == 50000
    entries = sql("SELECT direction, amount_paise FROM ledger_entries WHERE transfer_id = %s ORDER BY direction",
                  (r.json()["id"],))
    assert [(e["direction"], e["amount_paise"]) for e in entries] == [("credit", 50000), ("debit", 50000)]


def test_peer_transfer_moves_money_between_wallets(client):
    asha, rahul, asha_w, rahul_w = _setup(client)
    top_up(client, asha["id"], asha_w["id"], 50000)

    r = send(client, asha["id"], asha_w["id"], rahul_w["id"], 20000, note="lunch")

    assert r.status_code == 201, r.text
    assert r.json()["note"] == "lunch"
    assert balance(client, asha["id"], asha_w["id"]) == 30000
    assert balance(client, rahul["id"], rahul_w["id"]) == 20000


def test_insufficient_funds_returns_422_and_moves_nothing(client):
    asha, rahul, asha_w, rahul_w = _setup(client)
    top_up(client, asha["id"], asha_w["id"], 1000)

    r = send(client, asha["id"], asha_w["id"], rahul_w["id"], 5000)

    assert r.status_code == 422
    assert r.json()["code"] == "INSUFFICIENT_FUNDS"
    assert balance(client, asha["id"], asha_w["id"]) == 1000
    assert balance(client, rahul["id"], rahul_w["id"]) == 0


def test_withdrawal_reduces_balance(client):
    asha, _, asha_w, _ = _setup(client)
    top_up(client, asha["id"], asha_w["id"], 9000)
    r = call(client, "POST", f"/wallets/{asha_w['id']}/withdrawals", user=asha["id"], body={"amount_paise": 4000})

    assert r.status_code == 201, r.text
    assert balance(client, asha["id"], asha_w["id"]) == 5000


def test_reversal_creates_mirror_transfer_and_is_allowed_once(client):
    asha, rahul, asha_w, rahul_w = _setup(client)
    top_up(client, asha["id"], asha_w["id"], 10000)
    original = send(client, asha["id"], asha_w["id"], rahul_w["id"], 4000).json()

    r = call(client, "POST", f"/transfers/{original['id']}/reversals", user=asha["id"])
    assert r.status_code == 201, r.text
    assert r.json()["type"] == "reversal"
    assert r.json()["reversal_of_id"] == original["id"]
    assert balance(client, asha["id"], asha_w["id"]) == 10000
    assert balance(client, rahul["id"], rahul_w["id"]) == 0
    assert sql_one("SELECT status FROM transfers WHERE id = %s", (original["id"],))["status"] == "reversed"

    again = call(client, "POST", f"/transfers/{original['id']}/reversals", user=asha["id"])
    assert again.status_code == 409


def test_held_transfer_moves_no_money_until_released(client):
    asha, rahul, asha_w, rahul_w = _setup(client)
    top_up(client, asha["id"], asha_w["id"], 2_000_000)  # Rs 20,000

    held = send(client, asha["id"], asha_w["id"], rahul_w["id"], 1_500_000)  # Rs 15,000 >= Rs 10,000 rule
    assert held.status_code == 201, held.text
    assert held.json()["status"] == "held"
    assert balance(client, asha["id"], asha_w["id"]) == 2_000_000
    assert sql_one("SELECT COUNT(*) AS n FROM ledger_entries WHERE transfer_id = %s", (held.json()["id"],))["n"] == 0

    admin = {"actor": "ops@example.com"}
    release = call(client, "POST", f"/admin/transfers/{held.json()['id']}/release", **admin)
    assert release.status_code == 200, release.text
    assert release.json()["status"] == "completed"
    assert balance(client, rahul["id"], rahul_w["id"]) == 1_500_000

    audit = call(client, "GET", f"/admin/transfers/{held.json()['id']}/audit", **admin).json()
    assert [(a["from_status"], a["to_status"], a["changed_by"]) for a in audit] == [
        (None, "held", f"user:{asha['id']}"),
        ("held", "completed", "admin:ops@example.com"),
    ]


def test_rejected_hold_never_moves_money(client):
    asha, rahul, asha_w, rahul_w = _setup(client)
    top_up(client, asha["id"], asha_w["id"], 2_000_000)
    held = send(client, asha["id"], asha_w["id"], rahul_w["id"], 1_500_000).json()

    r = call(client, "POST", f"/admin/transfers/{held['id']}/reject", actor="ops@example.com")
    assert r.status_code == 200
    assert r.json()["status"] == "rejected"
    assert balance(client, asha["id"], asha_w["id"]) == 2_000_000
    assert balance(client, rahul["id"], rahul_w["id"]) == 0


def test_statement_is_newest_first_and_paginated(client):
    asha, rahul, asha_w, rahul_w = _setup(client)
    top_up(client, asha["id"], asha_w["id"], 100000)
    for _ in range(3):
        send(client, asha["id"], asha_w["id"], rahul_w["id"], 1000)

    page1 = call(client, "GET", f"/wallets/{asha_w['id']}/statement?limit=2&offset=0", user=asha["id"]).json()
    page2 = call(client, "GET", f"/wallets/{asha_w['id']}/statement?limit=2&offset=2", user=asha["id"]).json()
    ids = [e["id"] for e in page1 + page2]
    assert ids == sorted(ids, reverse=True)
    assert len(ids) == len(set(ids)) == 4


def test_only_wallet_owner_can_see_balance(client):
    asha, rahul, asha_w, _ = _setup(client)
    r = call(client, "GET", f"/wallets/{asha_w['id']}/balance", user=rahul["id"])
    assert r.status_code == 404


def test_duplicate_email_is_rejected(client):
    make_user(client, "Asha", "dup@example.com", "+919800000010")
    r = call(client, "POST", "/users", body={"name": "Other", "email": "DUP@example.com", "phone": "+919800000011"})
    assert r.status_code == 409


def test_error_shape_is_consistent(client):
    r = call(client, "GET", "/transfers/999999", user=1)
    assert set(r.json()) == {"code", "message", "request_id"}
    assert r.status_code == 404
