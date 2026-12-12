"""Test fixtures. Each test gets a clean database. The schema is rebuilt from the migrations once per session."""

import socket
import threading
import time

import psycopg
import pytest
import uvicorn
from fastapi.testclient import TestClient

from app.config import settings
from app.llm import MockLLM
from app.main import create_app
from app.migrate import migrate
from tests.helpers import TEST_URL

RESET_SQL = """
TRUNCATE ledger_entries, transfer_audit, risk_flags, transfers, idempotency_keys,
         reconciliation_problems, reconciliation_runs, accounts, users
RESTART IDENTITY CASCADE;
INSERT INTO accounts (kind, system_code, name) VALUES
    ('system', 'cash_in', 'Cash-in'),
    ('system', 'cash_out', 'Cash-out'),
    ('system', 'fee_revenue', 'Fee revenue');
-- A test that changes a threshold must not leak it into the next test.
UPDATE risk_rules SET active = true, threshold = CASE code WHEN 'large_amount' THEN 1000000 ELSE 5 END;
"""


def _ensure_database(url: str) -> None:
    name = url.rsplit("/", 1)[1].split("?")[0]
    with psycopg.connect(settings.admin_database_url, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{name}"')


@pytest.fixture(scope="session", autouse=True)
def database() -> str:
    _ensure_database(TEST_URL)
    with psycopg.connect(TEST_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;")
    migrate(TEST_URL)
    return TEST_URL


@pytest.fixture(autouse=True)
def clean_db(database):
    with psycopg.connect(database, autocommit=True) as conn:
        conn.execute(RESET_SQL)
    yield


@pytest.fixture()
def llm() -> MockLLM:
    return MockLLM()


@pytest.fixture()
def client(llm):
    app = create_app(TEST_URL, llm=llm)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def live_server(llm):
    """A real uvicorn server on a free port, for concurrency tests that need real parallel connections."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    app = create_app(TEST_URL, llm=llm)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "live server did not start"
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)
