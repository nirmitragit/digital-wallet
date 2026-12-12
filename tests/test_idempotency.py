"""Retries never charge twice: same key returns the first response; same key with a new body is refused."""

import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx

from tests.helpers import balance, call, make_user, make_wallet, send, sql_one, top_up


def _funded(client):
    asha = make_user(client, "Asha", "asha@example.com", "+919800000001")
    rahul = make_user(client, "Rahul", "rahul@example.com", "+919800000002")
    asha_w = make_wallet(client, asha["id"])
    rahul_w = make_wallet(client, rahul["id"])
    top_up(client, asha["id"], asha_w["id"], 100000)
    return asha, rahul, asha_w, rahul_w


def _transfer_count():
    return sql_one("SELECT COUNT(*) AS n FROM transfers WHERE type = 'peer'")["n"]


def test_same_request_five_times_creates_one_transfer(client):
    asha, _, asha_w, rahul_w = _funded(client)
    key = str(uuid.uuid4())

    responses = [send(client, asha["id"], asha_w["id"], rahul_w["id"], 1000, key=key) for _ in range(5)]

    assert {r.status_code for r in responses} == {201}
    assert len({r.text for r in responses}) == 1  # identical bodies, including the same transfer id
    assert _transfer_count() == 1
    assert balance(client, asha["id"], asha_w["id"]) == 99000


def test_same_key_in_parallel_creates_one_transfer(live_server):
    """Ten parallel retries of one request. The unique (scope, key) row is what serialises them."""
    with httpx.Client(base_url=live_server, timeout=30) as http:
        http.post("/users", json={"name": "Asha", "email": "a@example.com", "phone": "+919800000001"},
                  headers={"Idempotency-Key": str(uuid.uuid4())})
        asha_id = 1
        http.post("/users", json={"name": "Rahul", "email": "r@example.com", "phone": "+919800000002"},
                  headers={"Idempotency-Key": str(uuid.uuid4())})
        asha_w = http.post(f"/users/{asha_id}/wallets", json={"name": "Main"},
                           headers={"X-User-Id": str(asha_id), "Idempotency-Key": str(uuid.uuid4())}).json()
        rahul_w = http.post("/users/2/wallets", json={"name": "Main"},
                            headers={"X-User-Id": "2", "Idempotency-Key": str(uuid.uuid4())}).json()
        topup = http.post(f"/wallets/{asha_w['id']}/top-ups", json={"amount_paise": 100000},
                          headers={"X-User-Id": str(asha_id), "Idempotency-Key": str(uuid.uuid4())})
        assert topup.status_code == 201, topup.text

        key = str(uuid.uuid4())
        body = {"from_wallet_id": asha_w["id"], "to_wallet_id": rahul_w["id"], "amount_paise": 1000}

        def attempt(_):
            return http.post("/transfers", json=body, headers={"X-User-Id": str(asha_id), "Idempotency-Key": key})

        with ThreadPoolExecutor(max_workers=10) as pool:
            responses = list(pool.map(attempt, range(10)))

    assert {r.status_code for r in responses} == {201}
    assert len({r.text for r in responses}) == 1
    assert _transfer_count() == 1
    assert sql_one("SELECT balance_paise FROM accounts WHERE id = %s", (asha_w["id"],))["balance_paise"] == 99000


def test_same_key_with_different_body_is_refused_and_moves_no_money(client):
    asha, _, asha_w, rahul_w = _funded(client)
    key = str(uuid.uuid4())
    assert send(client, asha["id"], asha_w["id"], rahul_w["id"], 1000, key=key).status_code == 201

    r = send(client, asha["id"], asha_w["id"], rahul_w["id"], 2000, key=key)

    assert r.status_code == 422
    assert r.json()["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert _transfer_count() == 1
    assert balance(client, asha["id"], asha_w["id"]) == 99000


def test_failed_business_request_replays_the_same_error(client):
    asha, _, asha_w, rahul_w = _funded(client)
    key = str(uuid.uuid4())
    first = send(client, asha["id"], asha_w["id"], rahul_w["id"], 10_000_000, key=key)  # more than the balance
    second = send(client, asha["id"], asha_w["id"], rahul_w["id"], 10_000_000, key=key)

    assert first.status_code == second.status_code == 422
    assert first.json() == second.json()


def test_post_without_idempotency_key_is_rejected(client):
    asha, _, asha_w, rahul_w = _funded(client)
    r = call(client, "POST", "/transfers", user=asha["id"], key="",
             body={"from_wallet_id": asha_w["id"], "to_wallet_id": rahul_w["id"], "amount_paise": 100})
    assert r.status_code == 400
    assert r.json()["code"] == "IDEMPOTENCY_KEY_REQUIRED"
