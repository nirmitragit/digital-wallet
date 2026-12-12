"""Benchmarks for the README. Run against a seeded database. Never run it against data you care about.

    python -m scripts.bench plans  <database_url>   EXPLAIN ANALYZE for each reconciliation check and statement pages
    python -m scripts.bench fraud  <database_url>   Time a transfer with the fraud rules on and off, end to end

The reconciliation plans are captured from the real check functions: a recording wrapper sits around the
connection, so the SQL measured here is exactly the SQL the job runs. Nothing is copied by hand.
"""

import json
import random
import statistics
import sys
import time
import uuid

import psycopg
from psycopg.rows import dict_row

from app.services import reconciliation as recon


class Recorder:
    """Stands in for a connection. Passes queries through and remembers them."""

    def __init__(self, conn):
        self.conn = conn
        self.queries: list[tuple[str, tuple | None]] = []

    def execute(self, query, params=None):
        self.queries.append((query, params))
        return self.conn.execute(query, params)


def explain(conn, query: str, params=None) -> dict:
    raw = conn.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + query, params).fetchone()["QUERY PLAN"]
    plan = raw[0]
    root = plan["Plan"]
    return {
        "top_node": root["Node Type"],
        "execution_ms": round(plan["Execution Time"], 1),
        "nodes": sorted({n["Node Type"] for n in _walk(root)}),
        "indexes": sorted({n["Index Name"] for n in _walk(root) if n.get("Index Name")}),
    }


def _walk(node):
    yield node
    for child in node.get("Plans", []):
        yield from _walk(child)


def bench_plans(url: str) -> None:
    with psycopg.connect(url, row_factory=dict_row) as conn:
        conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        print("## Reconciliation checks (EXPLAIN ANALYZE)")
        with conn.transaction():
            for check in recon.CHECKS:
                rec = Recorder(conn)
                started = time.perf_counter()
                check(rec)
                wall_ms = (time.perf_counter() - started) * 1000
                for query, params in rec.queries:
                    info = explain(conn, query, params)
                    print(json.dumps({"check": check.__name__, "wall_ms": round(wall_ms, 1), **info}))

        counts = conn.execute(
            "SELECT le.account_id, COUNT(*) AS n FROM ledger_entries le "
            "GROUP BY le.account_id ORDER BY n DESC LIMIT 1").fetchone()
        account_id = counts["account_id"]
        print(f"\n## Statement pages for the busiest account ({counts['n']} ledger lines)")
        base = ("SELECT le.id, le.transfer_id, le.direction, le.amount_paise, le.created_at, t.type, t.status, t.note "
                "FROM ledger_entries le JOIN transfers t ON t.id = le.transfer_id WHERE le.account_id = %s "
                "ORDER BY le.created_at DESC, le.id DESC LIMIT 50")
        for offset in (0, 10_000, 100_000):
            info = explain(conn, base + f" OFFSET {offset}", (account_id,))
            print(json.dumps({"query": "offset", "offset": offset, **info}))

        # Bonus: keyset pagination. Take the last row of the previous page as the cursor.
        last = conn.execute(
            "SELECT le.created_at, le.id FROM ledger_entries le WHERE le.account_id = %s "
            "ORDER BY le.created_at DESC, le.id DESC OFFSET 100000 LIMIT 1", (account_id,)).fetchone()
        keyset = ("SELECT le.id, le.transfer_id, le.direction, le.amount_paise, le.created_at, t.type, t.status, t.note "
                  "FROM ledger_entries le JOIN transfers t ON t.id = le.transfer_id "
                  "WHERE le.account_id = %s AND (le.created_at, le.id) < (%s, %s) "
                  "ORDER BY le.created_at DESC, le.id DESC LIMIT 50")
        info = explain(conn, keyset, (account_id, last["created_at"], last["id"]))
        print(json.dumps({"query": "keyset", "after_row": 100_000, **info}))


def bench_fraud(url: str, per_block: int = 150, blocks: int = 2) -> None:
    """Transfers from fresh senders, so the velocity rule has no history to fire on.

    Blocks alternate rules off / rules on, so drift in the database affects both conditions equally.
    The timing covers the full HTTP path through the app, including the fraud query and the insert.
    """
    from fastapi.testclient import TestClient
    from app.llm import MockLLM
    from app.main import create_app
    from tests.helpers import call, make_user, make_wallet, send, top_up

    app = create_app(url, llm=MockLLM())
    client = TestClient(app)
    client.__enter__()

    def set_rules(active: bool) -> None:
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute("UPDATE risk_rules SET active = %s", (active,))

    tag = uuid.uuid4().hex[:8]
    receiver = make_user(client, "Bench Receiver", f"recv-{tag}@example.com", f"+91{random.randint(7000000000, 9999999999)}")
    receiver_wallet = make_wallet(client, receiver["id"])

    results = {"rules_off_ms": [], "rules_on_ms": []}
    for block in range(blocks * 2):
        active = block % 2 == 1
        set_rules(active)
        timings = []
        for i in range(per_block):
            sender = make_user(client, f"S{block}-{i}", f"s{tag}-{block}-{i}@example.com",
                               f"+91{random.randint(7000000000, 9999999999)}")
            wallet = make_wallet(client, sender["id"])
            top_up(client, sender["id"], wallet["id"], 100_000)
            started = time.perf_counter()
            r = send(client, sender["id"], wallet["id"], receiver_wallet["id"], 10_000)
            timings.append((time.perf_counter() - started) * 1000)
            assert r.status_code == 201, r.text
        results["rules_on_ms" if active else "rules_off_ms"].extend(timings)
    set_rules(True)  # leave the database as it was: rules active
    client.__exit__(None, None, None)

    off, on = results["rules_off_ms"], results["rules_on_ms"]
    print(json.dumps({
        "transfers_per_condition": len(off),
        "rules_off_median_ms": round(statistics.median(off), 2),
        "rules_on_median_ms": round(statistics.median(on), 2),
        "added_median_ms": round(statistics.median(on) - statistics.median(off), 2),
        "rules_off_p95_ms": round(sorted(off)[int(len(off) * 0.95)], 2),
        "rules_on_p95_ms": round(sorted(on)[int(len(on) * 0.95)], 2),
    }, indent=2))


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("plans", "fraud"):
        raise SystemExit(__doc__)
    if sys.argv[1] == "plans":
        bench_plans(sys.argv[2])
    else:
        bench_fraud(sys.argv[2])
