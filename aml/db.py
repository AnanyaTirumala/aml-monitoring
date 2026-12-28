"""SQLite database: one file holds every table.

Tables, by step:
  input      transactions, labels (hidden answers), customer_profiles,
             past_cases, watchlist, country_risk
  step 1     alerts
  step 2-6   cases, agent_runs, agent_inputs, prompt_tests
  step 7     decisions (append-only), watchlist_proposals
  step 8     audit_log (append-only, hash-chained)
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
    txn_id            TEXT PRIMARY KEY,   -- T + row number in the CSV
    ts                TEXT NOT NULL,      -- 'YYYY-MM-DD HH:MM:SS' (Date + Time joined)
    sender            TEXT NOT NULL,
    receiver          TEXT NOT NULL,
    amount            REAL NOT NULL,
    payment_currency  TEXT,
    received_currency TEXT,
    sender_location   TEXT,
    receiver_location TEXT,
    payment_type      TEXT
);

-- The answers. Never read by rules, case builder or agents; only by KPIs and evaluation.
CREATE TABLE IF NOT EXISTS labels (
    txn_id          TEXT PRIMARY KEY,
    is_laundering   INTEGER,
    laundering_type TEXT
);

CREATE TABLE IF NOT EXISTS customer_profiles (
    account          TEXT PRIMARY KEY,
    customer_type    TEXT,     -- individual or business
    occupation       TEXT,
    opened_on        TEXT,     -- YYYY-MM-DD
    expected_monthly REAL,     -- expected money received per month
    risk_rating      TEXT,
    notes            TEXT
);

CREATE TABLE IF NOT EXISTS past_cases (
    case_ref TEXT NOT NULL,
    account  TEXT NOT NULL,
    year     TEXT,
    outcome  TEXT,             -- reported or closed
    summary  TEXT,
    PRIMARY KEY (case_ref, account)
);

CREATE TABLE IF NOT EXISTS watchlist (
    account   TEXT PRIMARY KEY,
    name      TEXT,
    list_name TEXT,
    reason    TEXT
);

CREATE TABLE IF NOT EXISTS country_risk (
    location TEXT PRIMARY KEY,
    risk     TEXT NOT NULL,    -- high, medium or low
    source   TEXT
);

CREATE TABLE IF NOT EXISTS alerts (
    alert_id TEXT PRIMARY KEY,
    rule_id  TEXT NOT NULL,
    account  TEXT NOT NULL,
    ts       TEXT NOT NULL,    -- time of the transaction that triggered the rule
    txn_ids  TEXT NOT NULL,    -- JSON list
    reason   TEXT NOT NULL,
    case_id  TEXT
);

CREATE TABLE IF NOT EXISTS cases (
    case_id        TEXT PRIMARY KEY,
    account        TEXT NOT NULL,
    opened_at      TEXT NOT NULL,
    status         TEXT NOT NULL,
    priority       TEXT,
    case_file      TEXT,       -- JSON built in step 2
    findings       TEXT,       -- JSON from step 3
    score          INTEGER,    -- step 4
    score_band     TEXT,
    score_detail   TEXT,       -- JSON
    recommendation TEXT,       -- JSON from step 5
    check_result   TEXT,       -- JSON from step 6
    warning        TEXT,
    updated_at     TEXT
);

CREATE TABLE IF NOT EXISTS agent_runs (
    run_id            INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id           TEXT,
    agent             TEXT,
    model             TEXT,
    prompt_version    TEXT,
    attempt           INTEGER,
    started_at        TEXT,
    seconds           REAL,
    ok                INTEGER,
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    output            TEXT,
    error             TEXT
);

-- Exactly what each agent call was given. Stored once per content; the hash is the SHA-256 of the content.
CREATE TABLE IF NOT EXISTS agent_inputs (
    hash    TEXT PRIMARY KEY,
    kind    TEXT NOT NULL,       -- system, user or case_file
    content TEXT NOT NULL
);

-- Results of the fixed cases a prompt must pass before it may be used (prompt_tests.py).
CREATE TABLE IF NOT EXISTS prompt_tests (
    test_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint TEXT NOT NULL,   -- prompts, model and settings
    at          TEXT NOT NULL,
    passed      INTEGER NOT NULL,
    detail      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS decisions (
    decision_id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id     TEXT NOT NULL,
    role        TEXT NOT NULL,   -- investigator or compliance
    person      TEXT NOT NULL,
    decision    TEXT NOT NULL,
    reason      TEXT NOT NULL,
    decided_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS watchlist_proposals (
    case_id         TEXT PRIMARY KEY,
    account         TEXT NOT NULL,
    score           INTEGER NOT NULL,   -- without points for watchlist links
    reasons         TEXT NOT NULL,
    status          TEXT NOT NULL,      -- pending, confirmed, rejected or removed
    proposed_at     TEXT NOT NULL,
    decided_by      TEXT,
    decision_reason TEXT,
    decided_at      TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    seq       INTEGER PRIMARY KEY AUTOINCREMENT,
    at        TEXT NOT NULL,
    case_id   TEXT,
    actor     TEXT NOT NULL,
    event     TEXT NOT NULL,
    detail    TEXT,
    prev_hash TEXT NOT NULL,
    hash      TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS decisions_no_update BEFORE UPDATE ON decisions
BEGIN SELECT RAISE(ABORT, 'decisions are append-only'); END;
CREATE TRIGGER IF NOT EXISTS decisions_no_delete BEFORE DELETE ON decisions
BEGIN SELECT RAISE(ABORT, 'decisions are append-only'); END;

CREATE TRIGGER IF NOT EXISTS inputs_no_update BEFORE UPDATE ON agent_inputs
BEGIN SELECT RAISE(ABORT, 'agent_inputs are append-only'); END;
CREATE TRIGGER IF NOT EXISTS inputs_no_delete BEFORE DELETE ON agent_inputs
BEGIN SELECT RAISE(ABORT, 'agent_inputs are append-only'); END;

CREATE INDEX IF NOT EXISTS idx_alerts_account ON alerts(account, ts);
CREATE INDEX IF NOT EXISTS idx_cases_status ON cases(status);
"""

# added in v7; older databases get them when first opened
RUN_COLUMNS = ("system_hash", "user_hash", "case_file_hash", "code_version", "base_url", "settings")

TXN_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_txn_sender   ON transactions(sender, ts);
CREATE INDEX IF NOT EXISTS idx_txn_receiver ON transactions(receiver, ts);
CREATE INDEX IF NOT EXISTS idx_txn_ts       ON transactions(ts);
"""


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    path = Path(path or config.DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    have = {r[1] for r in conn.execute("PRAGMA table_info(agent_runs)")}
    for col in RUN_COLUMNS:
        if col not in have:
            conn.execute(f"ALTER TABLE agent_runs ADD COLUMN {col} TEXT")
    return conn


def create_txn_indexes(conn: sqlite3.Connection) -> None:
    conn.executescript(TXN_INDEXES)


def drop_txn_indexes(conn: sqlite3.Connection) -> None:
    for name in ("idx_txn_sender", "idx_txn_receiver", "idx_txn_ts"):
        conn.execute(f"DROP INDEX IF EXISTS {name}")


def count(conn: sqlite3.Connection, table: str) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
