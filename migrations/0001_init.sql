-- 0001_init: the wallet schema. docs/schema.md explains each table and constraint.
-- Money is BIGINT paise everywhere. Never FLOAT or DOUBLE.

CREATE TABLE users (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        VARCHAR(120) NOT NULL,
    email       VARCHAR(255) NOT NULL UNIQUE,      -- stored lowercased by the app
    phone       VARCHAR(20)  NOT NULL UNIQUE,
    kyc_status  VARCHAR(20)  NOT NULL DEFAULT 'pending'
                CHECK (kyc_status IN ('pending', 'verified', 'rejected')),
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- User wallets and system accounts share one table. Every account has a balance.
CREATE TABLE accounts (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind          VARCHAR(20) NOT NULL CHECK (kind IN ('user_wallet', 'system')),
    user_id       BIGINT REFERENCES users (id),
    system_code   VARCHAR(30) UNIQUE,
    name          VARCHAR(120) NOT NULL,
    currency      CHAR(3) NOT NULL DEFAULT 'INR' CHECK (currency = 'INR'),
    balance_paise BIGINT NOT NULL DEFAULT 0,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- A user wallet belongs to a user. A system account belongs to no user.
    CHECK (
        (kind = 'user_wallet' AND user_id IS NOT NULL AND system_code IS NULL)
        OR (kind = 'system' AND user_id IS NULL AND system_code IS NOT NULL)
    ),
    -- A user wallet can never go below zero. System accounts may.
    CHECK (kind = 'system' OR balance_paise >= 0)
);
CREATE INDEX ix_accounts_user_id ON accounts (user_id);

-- The business event. debit_account_id and credit_account_id are the payer and payee;
-- the ledger entries must agree with them (checked at commit, see the trigger below).
CREATE TABLE transfers (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    type              VARCHAR(20) NOT NULL
                      CHECK (type IN ('top_up', 'peer', 'withdrawal', 'fee', 'reversal')),
    status            VARCHAR(20) NOT NULL
                      CHECK (status IN ('completed', 'held', 'rejected', 'reversed')),
    amount_paise      BIGINT NOT NULL CHECK (amount_paise > 0),
    debit_account_id  BIGINT NOT NULL REFERENCES accounts (id),
    credit_account_id BIGINT NOT NULL REFERENCES accounts (id),
    initiated_by      BIGINT REFERENCES users (id),
    reversal_of_id    BIGINT UNIQUE REFERENCES transfers (id),   -- each transfer reversed at most once
    note              VARCHAR(280),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (debit_account_id <> credit_account_id),
    CHECK (type <> 'reversal' OR reversal_of_id IS NOT NULL)
);
CREATE INDEX ix_transfers_created ON transfers (created_at, id);
CREATE INDEX ix_transfers_debit ON transfers (debit_account_id, created_at);
CREATE INDEX ix_transfers_credit ON transfers (credit_account_id, created_at);

-- Append-only double-entry lines. Each row is one debit or one credit on one account.
CREATE TABLE ledger_entries (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transfer_id  BIGINT NOT NULL REFERENCES transfers (id),
    account_id   BIGINT NOT NULL REFERENCES accounts (id),
    direction    VARCHAR(6) NOT NULL CHECK (direction IN ('debit', 'credit')),
    amount_paise BIGINT NOT NULL CHECK (amount_paise > 0),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_ledger_transfer ON ledger_entries (transfer_id);
CREATE INDEX ix_ledger_account_time ON ledger_entries (account_id, created_at, id);

CREATE FUNCTION reject_ledger_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'ledger_entries is append-only: % is not allowed', TG_OP;
END;
$$;

CREATE TRIGGER ledger_entries_append_only
    BEFORE UPDATE OR DELETE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION reject_ledger_mutation();

-- Double entry, enforced by the database. Runs at COMMIT (deferred), so the
-- entries can be inserted after the transfer row inside the same transaction.
CREATE FUNCTION check_transfer_balanced() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    debits      BIGINT;
    credits     BIGINT;
    entry_count INT;
BEGIN
    SELECT COALESCE(SUM(amount_paise) FILTER (WHERE direction = 'debit'), 0),
           COALESCE(SUM(amount_paise) FILTER (WHERE direction = 'credit'), 0),
           COUNT(*)
      INTO debits, credits, entry_count
      FROM ledger_entries
     WHERE transfer_id = NEW.id;

    IF NEW.status IN ('completed', 'reversed') THEN
        IF entry_count < 2 OR debits <> credits OR debits <> NEW.amount_paise THEN
            RAISE EXCEPTION 'transfer % is unbalanced: debits=% credits=% amount=% entries=%',
                NEW.id, debits, credits, NEW.amount_paise, entry_count;
        END IF;
    ELSIF entry_count > 0 THEN
        RAISE EXCEPTION 'transfer % has status % but has ledger entries', NEW.id, NEW.status;
    END IF;
    RETURN NULL;
END;
$$;

CREATE CONSTRAINT TRIGGER transfers_must_balance
    AFTER INSERT OR UPDATE ON transfers
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION check_transfer_balanced();

-- Client retries. The key is unique per scope (user or admin), and the request fingerprint is stored.
CREATE TABLE idempotency_keys (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scope          VARCHAR(64) NOT NULL,      -- 'user:<id>', 'admin:<actor>' or 'signup'
    key            UUID NOT NULL,
    request_hash   CHAR(64) NOT NULL,         -- SHA-256 of method, path and canonical body
    response_code  INT,                       -- NULL only while the request is in flight
    response_body  TEXT,                      -- exact JSON text, so replays are byte-identical
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (scope, key)
);

-- Fraud rules live in data, not code.
CREATE TABLE risk_rules (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code           VARCHAR(50) NOT NULL UNIQUE,
    description    TEXT NOT NULL,
    threshold      BIGINT NOT NULL CHECK (threshold > 0),
    window_minutes INT CHECK (window_minutes IS NULL OR window_minutes > 0),
    action         VARCHAR(10) NOT NULL CHECK (action IN ('hold', 'flag')),
    active         BOOLEAN NOT NULL DEFAULT true
);

-- One row per rule that fired on a transfer. explanation and label are filled by the nightly job.
CREATE TABLE risk_flags (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transfer_id  BIGINT NOT NULL REFERENCES transfers (id),
    rule_id      BIGINT NOT NULL REFERENCES risk_rules (id),
    outcome      VARCHAR(10) NOT NULL CHECK (outcome IN ('hold', 'flag')),
    explanation  TEXT,
    label        VARCHAR(20) CHECK (label IS NULL OR label IN ('likely_ok', 'review', 'likely_fraud')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (transfer_id, rule_id)
);
CREATE INDEX ix_risk_flags_unexplained ON risk_flags (created_at) WHERE explanation IS NULL;

-- Every status change, with who made it.
CREATE TABLE transfer_audit (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transfer_id  BIGINT NOT NULL REFERENCES transfers (id),
    from_status  VARCHAR(20),
    to_status    VARCHAR(20) NOT NULL,
    changed_by   VARCHAR(100) NOT NULL,
    changed_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_transfer_audit_transfer ON transfer_audit (transfer_id, id);

-- Job locks: a background job holds its row with SELECT ... FOR UPDATE NOWAIT so only one run is active.
CREATE TABLE job_locks (
    job_name VARCHAR(50) PRIMARY KEY
);
INSERT INTO job_locks (job_name) VALUES ('reconciliation'), ('flag_explanations');

CREATE TABLE reconciliation_runs (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_at    TIMESTAMPTZ NOT NULL,
    finished_at   TIMESTAMPTZ NOT NULL,
    status        VARCHAR(20) NOT NULL CHECK (status IN ('ok', 'problems_found')),
    checks_run    INT NOT NULL,
    problem_count INT NOT NULL
);

CREATE TABLE reconciliation_problems (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id      BIGINT NOT NULL REFERENCES reconciliation_runs (id),
    check_name  VARCHAR(50) NOT NULL,
    subject_id  BIGINT,
    expected    BIGINT,
    actual      BIGINT,
    detail      TEXT NOT NULL
);

-- System accounts that belong to no user.
INSERT INTO accounts (kind, system_code, name) VALUES
    ('system', 'cash_in', 'Cash-in account (top-ups)'),
    ('system', 'cash_out', 'Cash-out account (withdrawals)'),
    ('system', 'fee_revenue', 'Fee revenue account');

-- Starting fraud rules. Thresholds are paise (1,000,000 paise = Rs 10,000).
INSERT INTO risk_rules (code, description, threshold, window_minutes, action) VALUES
    ('large_amount', 'Transfer of at least the threshold is held for review', 1000000, NULL, 'hold'),
    ('velocity', 'Sender already has at least threshold outgoing transfers in the window; allowed but flagged', 5, 10, 'flag');
