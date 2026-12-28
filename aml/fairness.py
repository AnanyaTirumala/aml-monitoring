"""Bias and fairness report. Reads the hidden labels, so it is for evaluation only.

  python -m aml fairness

By country, payment type and currency:
  false positives   normal payments that ended up in a case / all normal payments
  missed            laundering payments in no case / all laundering payments
  must escalate     cases the criteria force to "escalate" / cases touching the group
  agent escalated   the same for the agent's own answers, where it has run
Then every case is scored again without the points for high-risk countries.
SAML-D has no customer details such as nationality or age, so this shows
differences between payments, not between people.
"""
from __future__ import annotations

import csv
import json
import sqlite3
import time
from collections import defaultdict
from pathlib import Path

from . import config, policy, scoring

DIMENSIONS = {"Receiver country": "receiver_location", "Sender country": "sender_location",
              "Payment type": "payment_type", "Payment currency": "payment_currency"}
SMALL = 30        # fewer laundering payments or cases than this: too few to compare


def _scope_start(conn) -> str:
    run = conn.execute("SELECT detail FROM audit_log WHERE event='detection_run' ORDER BY seq DESC LIMIT 1").fetchone()
    return (json.loads(run[0]).get("alerts_from") if run else None) or ""


def by_group(conn: sqlite3.Connection) -> list[dict]:
    in_case, cases_of = set(), defaultdict(set)
    for a in conn.execute("SELECT case_id, txn_ids FROM alerts WHERE case_id IS NOT NULL"):
        for t in json.loads(a["txn_ids"]):
            in_case.add(t)
            cases_of[t].add(a["case_id"])
    must, agent = {}, {}
    for c in conn.execute("SELECT case_id, case_file, score_detail, recommendation FROM cases WHERE case_file IS NOT NULL"):
        must[c["case_id"]] = policy.criteria(json.loads(c["case_file"]), json.loads(c["score_detail"]))["allowed"] == ["escalate"]
        if c["recommendation"]:
            agent[c["case_id"]] = json.loads(c["recommendation"])["recommendation"] == "escalate"
    stats = defaultdict(lambda: [0, 0, 0, 0, set()])      # normal, normal in a case, laundering, laundering missed, cases
    cols = list(DIMENSIONS.values())
    for row in conn.execute(f"SELECT t.txn_id, l.is_laundering, {','.join('t.' + c for c in cols)} FROM transactions t "
                            "JOIN labels l USING(txn_id) WHERE t.ts>=?", (_scope_start(conn),)):
        hit = row[0] in in_case
        for i, name in enumerate(DIMENSIONS):
            s = stats[name, row[2 + i]]
            if row[1]:
                s[2] += 1
                s[3] += not hit
            else:
                s[0] += 1
                s[1] += hit
            if hit:
                s[4] |= cases_of[row[0]]
    share = lambda a, b: a / b if b else None
    out = []
    for (name, group), (n, fp, y, missed, ids) in stats.items():
        ran = [agent[i] for i in ids if i in agent]
        out.append({"dimension": name, "group": group, "normal": n, "false_positives": share(fp, n), "laundering": y,
                    "missed": share(missed, y), "cases": len(ids), "must_escalate": share(sum(must[i] for i in ids if i in must), len(ids)),
                    "agent_cases": len(ran), "agent_escalated": share(sum(ran), len(ran)),
                    "small": y < SMALL or len(ids) < SMALL})
    return sorted(out, key=lambda r: (list(DIMENSIONS).index(r["dimension"]), -r["normal"]))


def without_country_points(conn: sqlite3.Connection) -> dict:
    """What changes if sending money to a high-risk country adds no points."""
    r = {"cases": 0, "with_points": 0, "band_changed": 0, "answer_changed": 0, "largest_drop": 0,
         "laundering_with_points": 0}
    laundering = {x[0] for x in conn.execute("SELECT txn_id FROM labels WHERE is_laundering=1")}
    for c in conn.execute("SELECT case_file FROM cases WHERE case_file IS NOT NULL"):
        cf = json.loads(c["case_file"])
        old = scoring.score_case(cf)
        r["cases"] += 1
        if not any(x["key"] == "high_risk_sent" for x in old["reasons"]):
            continue
        new = scoring.score_case({**cf, "facts": [f for f in cf["facts"] if f["key"] != "high_risk_sent"]})
        r["with_points"] += 1
        r["laundering_with_points"] += any(t["id"] in laundering for t in cf["transactions"] if t["in_alert"])
        r["largest_drop"] = max(r["largest_drop"], old["score"] - new["score"])
        r["band_changed"] += old["band"] != new["band"]
        r["answer_changed"] += policy.criteria(cf, old)["allowed"] != policy.criteria(cf, new)["allowed"]
    return r


def report(conn: sqlite3.Connection, progress=print) -> Path:
    rows, change = by_group(conn), without_country_points(conn)
    pct = lambda v, d=1: "-" if v is None else f"{v:.{d}%}"
    for name in DIMENSIONS:
        progress(f"\n{name:22} {'normal':>10} {'false pos.':>10} {'launder.':>8} {'missed':>7} {'cases':>6} "
                 f"{'must esc.':>9} {'agent esc.':>10}")
        for r in (x for x in rows if x["dimension"] == name):
            progress(f"{str(r['group']):22} {r['normal']:>10,} {pct(r['false_positives'], 2):>10} {r['laundering']:>8,} "
                     f"{pct(r['missed']):>7} {r['cases']:>6,} {pct(r['must_escalate']):>9} {pct(r['agent_escalated']):>10}"
                     + ("  *" if r["small"] else ""))
    progress(f"\n* fewer than {SMALL} laundering payments or cases: too few to compare")
    progress("\nWithout the points for high-risk countries:")
    progress(f"  {change['with_points']:,} of {change['cases']:,} cases have these points; "
             f"{change['laundering_with_points']:,} of them contain laundering")
    progress(f"  {change['band_changed']:,} would move to another score band, by at most {change['largest_drop']} points")
    progress(f"  {change['answer_changed']:,} would get different allowed answers")
    config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = config.REPORTS_DIR / f"fairness-{time.strftime('%Y%m%d-%H%M%S')}.csv"
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]) if rows else ["dimension"])
        w.writeheader()
        w.writerows(rows)
    path.with_suffix(".json").write_text(json.dumps({"without_country_points": change}, indent=1))
    return path
