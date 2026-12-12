"""Seeds 1,000 users, 2,000 wallets and 100,000 transfers.

Speed matters here, so it writes straight to the database in one transaction and skips the HTTP layer.
Balances are tracked in Python so no seeded transfer overdraws a wallet. Afterwards the script runs
reconciliation, which must report 'ok'. Seeded transfers have no audit rows (they never went through the API).

Usage (empty database only):  python -m scripts.seed --users 1000 --transfers 100000
"""

import argparse
import random
import time
from datetime import datetime, timedelta, timezone

import psycopg

from app.config import settings
from app.migrate import migrate
from app.services.reconciliation import run_reconciliation

TOP_UP_PAISE = 500_000  # Rs 5,000 per wallet to start with


def seed(database_url: str, users: int, transfers: int, rng_seed: int = 7) -> dict:
    migrate(database_url)
    rng = random.Random(rng_seed)
    started = time.time()
    base = datetime(2026, 6, 1, tzinfo=timezone.utc)

    with psycopg.connect(database_url) as conn:
        if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
            raise SystemExit("The database already has users. Seed an empty database (or docker compose down -v).")

        with conn.transaction():
            wallet_ids: list[int] = []
            for i in range(users):
                user_id = conn.execute(
                    "INSERT INTO users (name, email, phone) VALUES (%s, %s, %s) RETURNING id",
                    (f"User {i + 1:04d}", f"user{i + 1}@example.com", f"+9198{i + 1:08d}"),
                ).fetchone()[0]
                for label in ("Main", "Savings"):
                    wallet_ids.append(conn.execute(
                        "INSERT INTO accounts (kind, user_id, name) VALUES ('user_wallet', %s, %s) RETURNING id",
                        (user_id, label),
                    ).fetchone()[0])

            cash_in = conn.execute("SELECT id FROM accounts WHERE system_code = 'cash_in'").fetchone()[0]
            balance = {wid: 0 for wid in wallet_ids}
            entries: list[tuple[int, int, str, int]] = []  # (transfer_id, account_id, direction, amount)

            def post(ttype: str, debit: int, credit: int, amount: int, when: datetime) -> None:
                transfer_id = conn.execute(
                    "INSERT INTO transfers (type, status, amount_paise, debit_account_id, credit_account_id, created_at) "
                    "VALUES (%s, 'completed', %s, %s, %s, %s) RETURNING id",
                    (ttype, amount, debit, credit, when),
                ).fetchone()[0]
                entries.append((transfer_id, debit, "debit", amount))
                entries.append((transfer_id, credit, "credit", amount))
                if credit in balance:
                    balance[credit] += amount
                if debit in balance:
                    balance[debit] -= amount

            span = 180 * 24 * 60  # six months, in minutes
            for wid in wallet_ids:
                post("top_up", cash_in, wid, TOP_UP_PAISE, base + timedelta(minutes=rng.randrange(span)))

            peers = transfers - len(wallet_ids)
            for _ in range(peers):
                sender, receiver = rng.sample(wallet_ids, 2)
                amount = min(rng.randrange(100, 5001), balance[sender])
                if amount <= 0:
                    continue  # this sender is empty; skip rather than overdraw
                post("peer", sender, receiver, amount, base + timedelta(minutes=rng.randrange(span)))

            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO ledger_entries (transfer_id, account_id, direction, amount_paise) "
                    "VALUES (%s, %s, %s, %s)",
                    entries,
                )
            # Stored balances = sum of ledger entries, set in one statement.
            conn.execute(
                "UPDATE accounts a SET balance_paise = s.net FROM ("
                "  SELECT account_id, SUM(CASE WHEN direction = 'credit' THEN amount_paise ELSE -amount_paise END) AS net"
                "  FROM ledger_entries GROUP BY account_id) s WHERE a.id = s.account_id"
            )

    counts = {}
    with psycopg.connect(database_url) as conn:
        counts["users"] = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        counts["wallets"] = conn.execute("SELECT COUNT(*) FROM accounts WHERE kind = 'user_wallet'").fetchone()[0]
        counts["transfers"] = conn.execute("SELECT COUNT(*) FROM transfers").fetchone()[0]
        counts["ledger_entries"] = conn.execute("SELECT COUNT(*) FROM ledger_entries").fetchone()[0]
    counts["seconds"] = round(time.time() - started, 1)
    counts["reconciliation"] = run_reconciliation(database_url)["status"]
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--users", type=int, default=1000)
    parser.add_argument("--transfers", type=int, default=100_000)
    args = parser.parse_args()
    print(seed(settings.database_url, args.users, args.transfers))
