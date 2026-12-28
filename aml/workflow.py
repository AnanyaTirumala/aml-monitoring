"""Step 7: people decide. The only way a case changes outcome.

Investigator  close | ask | escalate   (reason required)
Compliance    approve | reject         (only for escalated cases; must be a different person)

Both functions take a session token from auth.login. The person and the role come
from that session, so typing another name cannot get round the four-eyes rule.

Statuses:
  ready_for_review / needs_manual_review / more_info --investigator--> closed
                                                                    -> more_info
                                                                    -> awaiting_compliance
  awaiting_compliance --compliance approve--> approved_for_report
                      --compliance reject---> ready_for_review (back to the investigator)

The system never files a report, restricts an account or contacts a customer.
'approved_for_report' only records that a person may now do so outside it.
"""
from __future__ import annotations

import sqlite3

from . import audit, auth

INVESTIGATOR_FROM = ("ready_for_review", "needs_manual_review", "more_info")
INVESTIGATOR_TO = {"close": "closed", "ask": "more_info", "escalate": "awaiting_compliance"}
COMPLIANCE_TO = {"approve": "approved_for_report", "reject": "ready_for_review"}
MIN_REASON = 10


class DecisionError(ValueError):
    pass


def _check(session: str | None, role: str, reason: str) -> str:
    """Return the signed-in person's username, or refuse."""
    try:
        user = auth.require(session, role)
    except auth.AuthError as e:
        raise DecisionError(str(e)) from None
    if not reason or len(reason.strip()) < MIN_REASON:
        raise DecisionError(f"Give a reason of at least {MIN_REASON} characters.")
    return user.username


def _record(conn, case_id, role, person, decision, reason, new_status) -> None:
    at = audit.now()
    conn.execute("INSERT INTO decisions(case_id, role, person, decision, reason, decided_at) VALUES (?,?,?,?,?,?)",
                 (case_id, role, person.strip(), decision, reason.strip(), at))
    conn.execute("UPDATE cases SET status=?, updated_at=? WHERE case_id=?", (new_status, at, case_id))
    audit.log(conn, f"{role}:{person.strip()}", "decision", case_id,
              {"decision": decision, "reason": reason.strip(), "new_status": new_status})
    audit.checkpoint(conn)


def investigator_decide(conn: sqlite3.Connection, case_id: str, session: str, decision: str, reason: str) -> str:
    person = _check(session, "investigator", reason)
    if decision not in INVESTIGATOR_TO:
        raise DecisionError("Choose a decision: close, ask or escalate.")
    status = conn.execute("SELECT status FROM cases WHERE case_id=?", (case_id,)).fetchone()[0]
    if status not in INVESTIGATOR_FROM:
        raise DecisionError(f"An investigator cannot decide a case that is '{status}'.")
    new = INVESTIGATOR_TO[decision]
    _record(conn, case_id, "investigator", person, decision, reason, new)
    return new


def compliance_decide(conn: sqlite3.Connection, case_id: str, session: str, decision: str, reason: str) -> str:
    person = _check(session, "compliance", reason)
    if decision not in COMPLIANCE_TO:
        raise DecisionError("Choose a decision: approve or reject.")
    status = conn.execute("SELECT status FROM cases WHERE case_id=?", (case_id,)).fetchone()[0]
    if status != "awaiting_compliance":
        raise DecisionError(f"Compliance can only decide escalated cases; this one is '{status}'.")
    escalated_by = conn.execute(
        "SELECT person FROM decisions WHERE case_id=? AND role='investigator' AND decision='escalate' "
        "ORDER BY decision_id DESC LIMIT 1", (case_id,)).fetchone()[0]
    if escalated_by.strip().lower() == person.strip().lower():
        raise DecisionError("The person who escalated a case cannot also approve it.")
    new = COMPLIANCE_TO[decision]
    _record(conn, case_id, "compliance", person, decision, reason, new)
    return new


def history(conn: sqlite3.Connection, case_id: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM decisions WHERE case_id=? ORDER BY decision_id", (case_id,)).fetchall()
