"""Dynamic watchlist: accounts whose own case scores above config.WATCHLIST_SCORE.

What happens:
  1. When a case file is built it is scored. Points for links to watchlisted
     accounts are left out, so accounts cannot push each other onto the list.
  2. Above the limit, the account is PROPOSED. This has no effect on any case.
  3. An investigator confirms or rejects, with a reason. Only a confirmed
     account joins the `watchlist` table and counts in other cases.
  4. A confirmed account can be removed again, also with a reason.

Cases built earlier pick up a change after `build-cases --rebuild`.
"""
from __future__ import annotations

import sqlite3

from . import audit, config
from .workflow import DecisionError, _check

LIST_NAME = "dynamic"      # marks entries made here; load-reference never deletes them


def propose(conn: sqlite3.Connection, case_id: str, account: str, score: dict) -> bool:
    """Propose an account if its own score is above the limit. Never proposes a case twice."""
    own = score["score_without_watchlist"]
    row = conn.execute("SELECT status FROM watchlist_proposals WHERE case_id=?", (case_id,)).fetchone()
    if own <= config.WATCHLIST_SCORE:
        if row and row["status"] == "pending":       # the case was rebuilt and no longer qualifies
            conn.execute("DELETE FROM watchlist_proposals WHERE case_id=?", (case_id,))
            audit.log(conn, "watchlist", "proposal_withdrawn", case_id, {"account": account, "score": own})
        return False
    if (row or conn.execute("SELECT 1 FROM watchlist WHERE account=?", (account,)).fetchone()
            or conn.execute("SELECT 1 FROM watchlist_proposals WHERE account=? AND status='pending'",
                            (account,)).fetchone()):
        return False
    reasons = "; ".join(r["reason"] for r in score["reasons"] if r["key"] != "watchlist_matches")
    conn.execute("INSERT INTO watchlist_proposals(case_id, account, score, reasons, status, proposed_at) "
                 "VALUES (?,?,?,?,'pending',?)", (case_id, account, own, reasons, audit.now()))
    audit.log(conn, "watchlist", "account_proposed", case_id,
              {"account": account, "score": own, "limit": config.WATCHLIST_SCORE})
    return True


def pending(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM watchlist_proposals WHERE status='pending' "
                        "ORDER BY score DESC, case_id").fetchall()


def _close(conn, row, status: str, person: str, reason: str) -> None:
    conn.execute("UPDATE watchlist_proposals SET status=?, decided_by=?, decision_reason=?, decided_at=? "
                 "WHERE case_id=?", (status, person.strip(), reason.strip(), audit.now(), row["case_id"]))
    audit.log(conn, f"investigator:{person.strip()}", f"watchlist_{status}", row["case_id"],
              {"account": row["account"], "score": row["score"], "reason": reason.strip()})
    audit.checkpoint(conn)


def decide(conn: sqlite3.Connection, case_id: str, session: str, confirm: bool, reason: str) -> str:
    person = _check(session, "investigator", reason)
    row = conn.execute("SELECT * FROM watchlist_proposals WHERE case_id=? AND status='pending'", (case_id,)).fetchone()
    if row is None:
        raise DecisionError(f"No pending watchlist proposal for {case_id}.")
    if confirm:
        conn.execute("INSERT OR IGNORE INTO watchlist(account, name, list_name, reason) VALUES (?,NULL,?,?)",
                     (row["account"], LIST_NAME, f"{case_id} scored {row['score']}: {row['reasons']}"))
    status = "confirmed" if confirm else "rejected"
    _close(conn, row, status, person, reason)
    return status


def remove(conn: sqlite3.Connection, account: str, session: str, reason: str) -> None:
    person = _check(session, "investigator", reason)
    row = conn.execute("SELECT * FROM watchlist_proposals WHERE account=? AND status='confirmed'", (account,)).fetchone()
    if row is None:
        raise DecisionError(f"{account} is not on the dynamic watchlist.")
    conn.execute("DELETE FROM watchlist WHERE account=? AND list_name=?", (account, LIST_NAME))
    _close(conn, row, "removed", person, reason)
