"""Step 8: append-only audit log.

Each entry stores the hash of the one before it, so any later edit to the file
breaks the chain and `verify` reports where. Database triggers also block
UPDATE and DELETE on this table.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _hash(prev_hash: str, at: str, case_id, actor: str, event: str, detail: str) -> str:
    payload = json.dumps([prev_hash, at, case_id, actor, event, detail], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def log(conn: sqlite3.Connection, actor: str, event: str, case_id: str | None = None,
        detail: dict | None = None) -> None:
    row = conn.execute("SELECT hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
    prev_hash = row[0] if row else "GENESIS"
    at = now()
    detail_s = json.dumps(detail or {}, sort_keys=True, default=str)
    h = _hash(prev_hash, at, case_id, actor, event, detail_s)
    conn.execute(
        "INSERT INTO audit_log(at, case_id, actor, event, detail, prev_hash, hash) VALUES (?,?,?,?,?,?,?)",
        (at, case_id, actor, event, detail_s, prev_hash, h),
    )


def verify(conn: sqlite3.Connection) -> tuple[bool, int | None]:
    """Return (True, None) if the chain is intact, else (False, first broken seq)."""
    prev = "GENESIS"
    for r in conn.execute("SELECT * FROM audit_log ORDER BY seq"):
        if r["prev_hash"] != prev or _hash(prev, r["at"], r["case_id"], r["actor"], r["event"], r["detail"]) != r["hash"]:
            return False, r["seq"]
        prev = r["hash"]
    return True, None


def for_case(conn: sqlite3.Connection, case_id: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM audit_log WHERE case_id=? ORDER BY seq", (case_id,)).fetchall()
