"""Step 8: KPIs. Only here are the hidden SAML-D labels read.

A case counts as truly suspicious if any of its alerted transactions is
labelled as laundering.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime


def _ratio(a: float, b: float):
    return round(a / b, 3) if b else None


PERCENT_WORDS = ("rate", "precision", "recall", "suspicious", "enriched")


def fmt(name: str, value) -> str:
    if value is None:
        return "-"
    if isinstance(value, float) and any(w in name.lower() for w in PERCENT_WORDS):
        return f"{value:.1%}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def compute(conn: sqlite3.Connection) -> list[tuple[str, object, str]]:
    has_labels = conn.execute("SELECT COUNT(*) FROM labels").fetchone()[0] > 0
    laundering = {r[0] for r in conn.execute("SELECT txn_id FROM labels WHERE is_laundering=1")} if has_labels else set()

    # payments loaded only as history (detect --from) could not raise alerts, so do not count them as missed
    run = conn.execute("SELECT detail FROM audit_log WHERE event='detection_run' ORDER BY seq DESC LIMIT 1").fetchone()
    alerts_from = json.loads(run[0]).get("alerts_from") if run else None
    in_scope = {r[0] for r in conn.execute("SELECT l.txn_id FROM labels l JOIN transactions t USING(txn_id) "
                                           "WHERE l.is_laundering=1 AND t.ts>=?", (alerts_from or "",))}

    alerted: set[str] = set()
    case_txns: dict[str, set[str]] = {}
    for a in conn.execute("SELECT case_id, txn_ids FROM alerts"):
        ids = set(json.loads(a["txn_ids"]))
        if a["case_id"]:
            alerted |= ids                  # an alert that opened no case is never looked at, so it catches nothing
            case_txns.setdefault(a["case_id"], set()).update(ids)
    positive = {c for c, ids in case_txns.items() if ids & laundering}
    cases = conn.execute("SELECT * FROM cases").fetchall()
    n_cases = len(cases)

    rows: list[tuple[str, object, str]] = [
        ("Transactions loaded", conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0], ""),
        ("Alerts raised", conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0], ""),
        ("Alerts without a case", conn.execute("SELECT COUNT(*) FROM alerts WHERE case_id IS NULL").fetchone()[0],
         "supporting rules (R2) with no other rule on the account"),
        ("Cases", n_cases, "after merging alerts on the same account"),
    ]
    if has_labels:
        rows += [
            ("Alert precision", _ratio(len(positive), len(case_txns)), "cases containing labelled laundering / all cases"),
            ("False-positive rate", _ratio(len(case_txns) - len(positive), len(case_txns)), "cases with no labelled laundering"),
            ("Detection recall", _ratio(len(in_scope & alerted), len(in_scope)), "labelled laundering transactions caught in any case"),
            ("Missed-risk rate", _ratio(len(in_scope - alerted), len(in_scope)), "labelled laundering transactions not caught"),
        ]

    reviewed = [c for c in cases if c["status"] not in ("new", "built", "investigating")]
    enriched = [c for c in reviewed if c["findings"]]
    rows.append(("Alerts automatically enriched", _ratio(len(enriched), len(reviewed)),
                 "cases where the investigator agent succeeded"))
    checked = [c for c in reviewed if c["check_result"]]
    passed = [c for c in checked if json.loads(c["check_result"])["passed"]]
    rows.append(("Evidence check pass rate", _ratio(len(passed), len(checked)), "after one retry"))

    rec = {c["case_id"]: json.loads(c["recommendation"])["recommendation"] for c in cases if c["recommendation"]}
    first_decision = {}
    for d in conn.execute("SELECT * FROM decisions WHERE role='investigator' ORDER BY decision_id"):
        first_decision.setdefault(d["case_id"], d)
    with_both = [cid for cid in first_decision if cid in rec]
    accepted = [cid for cid in with_both if first_decision[cid]["decision"] == rec[cid]]
    rows.append(("Recommendation acceptance rate", _ratio(len(accepted), len(with_both)),
                 "investigator's first decision matched the agent"))

    ready_at = {r["case_id"]: r["at"] for r in conn.execute(
        "SELECT case_id, MIN(at) AS at FROM audit_log WHERE event IN ('ready_for_review','sent_to_manual_review') GROUP BY case_id")}
    mins = [(datetime.fromisoformat(d["decided_at"]) - datetime.fromisoformat(ready_at[cid])).total_seconds() / 60
            for cid, d in first_decision.items() if cid in ready_at]
    rows.append(("Average minutes to first decision", round(sum(mins) / len(mins), 1) if mins else None,
                 "from case ready to investigator decision"))

    if has_labels:
        escalated = [cid for cid, d in first_decision.items() if d["decision"] == "escalate"]
        closed = [cid for cid, d in first_decision.items() if d["decision"] == "close"]
        rows += [
            ("Escalations that were truly suspicious", _ratio(len([c for c in escalated if c in positive]), len(escalated)), ""),
            ("Closures that were truly suspicious", _ratio(len([c for c in closed if c in positive]), len(closed)), "missed risk after review"),
        ]

    t = conn.execute("SELECT COUNT(DISTINCT case_id), SUM(seconds), SUM(prompt_tokens), SUM(completion_tokens) "
                     "FROM agent_runs").fetchone()
    n = t[0] or 0
    rows += [
        ("Model seconds per case", round((t[1] or 0) / n, 1) if n else None, "cost proxy"),
        ("Tokens per case", round(((t[2] or 0) + (t[3] or 0)) / n) if n else None, "multiply by your price per token"),
    ]
    return rows
