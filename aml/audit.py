"""Step 8: append-only audit log.

Each entry stores the hash of the one before it, so any later edit to the file
breaks the chain and `verify` reports where. Database triggers also block
UPDATE and DELETE on this table.

Someone with full access could still rewrite the whole chain. So the latest
hash is also saved outside the database (`checkpoint`), after every case, every
decision and every sign-in. `verify_checkpoints` compares the log with them.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import config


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


def checkpoint_file(conn: sqlite3.Connection) -> Path:
    db_file = Path(conn.execute("PRAGMA database_list").fetchone()[2])
    return config.CHECKPOINT_DIR / f"{db_file.name}.jsonl"


def checkpoint(conn: sqlite3.Connection) -> bool:
    """Commit, then save the latest hash outside the database. Lines are only ever added."""
    conn.commit()
    row = conn.execute("SELECT seq, hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
    if row is None:
        return False
    try:
        path = checkpoint_file(conn)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps({"at": now(), "seq": row[0], "hash": row[1]}) + "\n")
        return True
    except OSError as e:
        print(f"Warning: the audit checkpoint could not be saved: {e}", file=sys.stderr)
        return False


def verify_checkpoints(conn: sqlite3.Connection, path: str | Path | None = None) -> tuple[bool | None, str]:
    """(None, ...) if there are no checkpoints, else (True or False, what was found)."""
    path = Path(path) if path else checkpoint_file(conn)
    if not path.exists():
        return None, f"No checkpoints found at {path}."
    points = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    hashes = dict(conn.execute("SELECT seq, hash FROM audit_log"))
    for p in points:
        if hashes.get(p["seq"]) != p["hash"]:
            what = "is missing" if p["seq"] not in hashes else "was changed"
            return False, f"Entry {p['seq']}, saved outside the database at {p['at']} UTC, {what}."
    return True, f"All {len(points)} saved checkpoints match."


def for_case(conn: sqlite3.Connection, case_id: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM audit_log WHERE case_id=? ORDER BY seq", (case_id,)).fetchall()
