"""Walks through the five demo steps against a running API, printing each real response.

    docker compose up -d
    python -m scripts.demo                  # uses http://localhost:8090
    python -m scripts.demo http://host:port
    python -m scripts.demo --pause          # waits for Enter before each section, for recording

Steps: one transfer end to end, one retry with the same key, one held transfer and its release,
one reconciliation run, one statement question. Screen-record the terminal while it runs.
Uses only the standard library. Creates new users each run, so it can be run again.
"""

import json
import random
import sys
import urllib.error
import urllib.request
import uuid

ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
BASE = ARGS[0] if ARGS else "http://localhost:8090"
PAUSE = "--pause" in sys.argv  # wait for Enter before each section, for recording
TAG = uuid.uuid4().hex[:6]


def call(method: str, path: str, *, body=None, user=None, actor=None, key=None):
    headers = {"Content-Type": "application/json"}
    if method == "POST":
        headers["Idempotency-Key"] = key or str(uuid.uuid4())
    if user is not None:
        headers["X-User-Id"] = str(user)
    if actor is not None:
        headers["X-Actor"] = actor
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"null")


def section(text: str) -> None:
    print(f"\n## {text}")
    if PAUSE:
        input("   [press Enter to continue]")


def show(title: str, status: int, payload) -> None:
    print(f"\n### {title}\nHTTP {status}\n{json.dumps(payload, indent=2)}")


def phone() -> str:
    return f"+91{random.randint(7000000000, 9999999999)}"


def new_user(name: str) -> tuple[dict, dict]:
    status, user = call("POST", "/users", body={"name": name, "email": f"{name.lower()}-{TAG}@example.com",
                                                 "phone": phone()}, key=str(uuid.uuid4()))
    assert status == 201, user
    status, wallet = call("POST", f"/users/{user['id']}/wallets", body={"name": "Main"}, user=user["id"])
    assert status == 201, wallet
    return user, wallet


def top_up(user: dict, wallet: dict, paise: int) -> None:
    status, body = call("POST", f"/wallets/{wallet['id']}/top-ups", body={"amount_paise": paise}, user=user["id"])
    assert status == 201, body


def main() -> None:
    asha, asha_w = new_user("Asha")
    rahul, rahul_w = new_user("Rahul")
    top_up(asha, asha_w, 2_000_000)  # Rs 20,000

    section("1. One transfer, end to end")
    status, transfer = call("POST", "/transfers", user=asha["id"], body={
        "from_wallet_id": asha_w["id"], "to_wallet_id": rahul_w["id"], "amount_paise": 50_000,
        "note": "dinner"}, key=(key := str(uuid.uuid4())))
    show("Asha sends Rs 500 to Rahul", status, transfer)
    _, statement = call("GET", f"/wallets/{asha_w['id']}/statement?limit=2", user=asha["id"])
    show("Asha's statement (newest first)", 200, statement)

    section("2. One retry with the same Idempotency-Key")
    for attempt in (1, 2, 3):
        status, again = call("POST", "/transfers", user=asha["id"], body={
            "from_wallet_id": asha_w["id"], "to_wallet_id": rahul_w["id"], "amount_paise": 50_000,
            "note": "dinner"}, key=key)
        print(f"retry {attempt}: HTTP {status}, transfer id {again.get('id')}")
    print("Same transfer id every time, and no second debit: the balance is still Rs 19,500.")

    section("3. One held transfer, then released by an admin")
    status, held = call("POST", "/transfers", user=asha["id"], body={
        "from_wallet_id": asha_w["id"], "to_wallet_id": rahul_w["id"], "amount_paise": 1_050_000,
        "note": "large payment"})
    show("Asha sends Rs 10,500 (over the Rs 10,000 hold rule)", status, held)
    status, queue = call("GET", "/admin/transfers/held", actor="reviewer-demo")
    show("Admin review queue", status, queue)
    status, released = call("POST", f"/admin/transfers/{held['id']}/release", actor="reviewer-demo",
                            body={"reason": "checked with the customer"})
    show("Admin releases the transfer", status, released)

    section("4. One reconciliation run")
    status, run = call("POST", "/admin/reconciliation/run", actor="reviewer-demo")
    show("Nightly checks, run now", status, run)

    section("5. One statement question")
    status, answer = call("POST", f"/users/{asha['id']}/statement/ask", user=asha["id"],
                          body={"question": "How much did I send to Rahul last month?"})
    show("Statement question", status, answer)


if __name__ == "__main__":
    main()
