"""The stampede: 100 concurrent Rs 10 transfers out of a Rs 500 wallet. Exactly 50 must succeed."""

import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx

from tests.helpers import sql_one


def test_stampede_exactly_fifty_succeed_and_books_balance(live_server):
    with httpx.Client(base_url=live_server, timeout=60) as http:
        def post(path, user, body):
            return http.post(path, json=body, headers={"X-User-Id": str(user), "Idempotency-Key": str(uuid.uuid4())})

        http.post("/users", json={"name": "Hot", "email": "hot@example.com", "phone": "+919800000001"},
                  headers={"Idempotency-Key": str(uuid.uuid4())})
        http.post("/users", json={"name": "Cold", "email": "cold@example.com", "phone": "+919800000002"},
                  headers={"Idempotency-Key": str(uuid.uuid4())})
        hot_w = post("/users/1/wallets", 1, {"name": "Main"}).json()["id"]
        cold_w = post("/users/2/wallets", 2, {"name": "Main"}).json()["id"]
        assert post(f"/wallets/{hot_w}/top-ups", 1, {"amount_paise": 50000}).status_code == 201  # Rs 500

        def spend(_):
            # Each request has its own key, so every request must really compete for the lock.
            return post("/transfers", 1, {"from_wallet_id": hot_w, "to_wallet_id": cold_w, "amount_paise": 1000})

        with ThreadPoolExecutor(max_workers=100) as pool:
            responses = list(pool.map(spend, range(100)))

    statuses = [r.status_code for r in responses]
    completed = [r for r in responses if r.status_code == 201 and r.json()["status"] == "completed"]
    assert statuses.count(201) == 50, f"expected 50 successes, got {statuses.count(201)}"
    assert len(completed) == 50, "a transfer was created but held, so no money moved"
    assert statuses.count(422) == 50
    assert all(r.json()["code"] == "INSUFFICIENT_FUNDS" for r in responses if r.status_code == 422)

    wallet = sql_one("SELECT balance_paise FROM accounts WHERE id = %s", (hot_w,))
    assert wallet["balance_paise"] == 0  # ends at zero, never negative

    totals = sql_one(
        "SELECT SUM(amount_paise) FILTER (WHERE direction = 'debit') AS debits, "
        "       SUM(amount_paise) FILTER (WHERE direction = 'credit') AS credits FROM ledger_entries"
    )
    assert totals["debits"] == totals["credits"] == 100000  # Rs 500 top-up plus 50 transfers of Rs 10 each (balanced)
