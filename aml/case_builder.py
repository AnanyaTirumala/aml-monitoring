"""Step 2: the case builder. Plain code, no AI.

What happens for each new alert:
  1. Merge: alerts on the same account within 7 days join one case. Alerts from
     supporting rules (R2) join a case but never open one.
  2. Gather: the account's last 30 days of transactions, its customer profile,
     past cases and watchlist results for the account and anyone it dealt with.
  3. Graph: starting from the account, follow money links out to 2 hops
     (accounts that paid it or were paid by it, then their counterparties).
  4. Facts: work out the numbers the agents will reason about, such as how much
     came in, how much went out, and how long it was held. Each fact gets an ID
     (F1, F2 ...) and lists the transactions or records it came from.
  5. Priority: a fixed rule sets high, medium or low.
  6. Score: the fixed score is set now, and an account scoring above the limit
     is proposed for the dynamic watchlist (see watchlist.py).
The result is saved as one JSON case file in the `cases` table.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta

from . import audit, config, scoring, watchlist
from .rules import epoch

TXN_COLS = "txn_id, ts, sender, receiver, amount, payment_currency, received_currency, " \
           "sender_location, receiver_location, payment_type"


def _ts_minus(ts: str, days: int) -> str:
    return (datetime.fromisoformat(ts) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


def _fetch_txns(conn, ids: list[str]) -> list[sqlite3.Row]:
    rows = []
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        rows += conn.execute(f"SELECT {TXN_COLS} FROM transactions WHERE txn_id IN ({','.join('?' * len(chunk))})",
                             chunk).fetchall()
    return rows


def assign_alerts_to_cases(conn: sqlite3.Connection) -> list[str]:
    """Merge new alerts into cases. Returns the IDs of cases that gained alerts.

    An alert from a supporting rule waits for another rule to fire on the same
    account within CASE_MERGE_DAYS. If none does, it stays without a case.
    """
    n = conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
    near = config.CASE_MERGE_DAYS * 86400
    # account -> (case_id, earliest time that may still join, last alert time) for cases not yet investigated.
    # The earliest time counts from the first alert that is not a supporting one, so that running this again
    # does not pull in older supporting alerts that were left out the first time.
    open_cases = {}
    marks = ",".join("?" * len(config.SUPPORTING_RULES))
    for r in conn.execute("SELECT c.case_id, c.account, MAX(a.ts) AS last_ts, "
                          f"MIN(CASE WHEN a.rule_id NOT IN ({marks}) THEN a.ts END) AS first_ts, MIN(a.ts) AS any_ts "
                          "FROM cases c JOIN alerts a ON a.case_id = c.case_id WHERE c.status IN ('new','built') "
                          "GROUP BY c.case_id", config.SUPPORTING_RULES):
        open_cases[r["account"]] = (r["case_id"], epoch(r["first_ts"] or r["any_ts"]) - near, epoch(r["last_ts"]))
    touched: list[str] = []
    waiting: dict[str, list] = {}                    # account -> [(time, alert ID)] from supporting rules
    for a in conn.execute("SELECT alert_id, rule_id, account, ts FROM alerts WHERE case_id IS NULL ORDER BY account, ts").fetchall():
        t = epoch(a["ts"])
        current = open_cases.get(a["account"])
        if current and current[1] <= t <= current[2] + near:
            case_id, earliest, last = current
        elif a["rule_id"] in config.SUPPORTING_RULES:
            waiting.setdefault(a["account"], []).append((t, a["alert_id"]))
            continue
        else:
            n += 1
            earliest, last = t - near, t
            case_id = f"C{n:05d}"
            conn.execute("INSERT INTO cases(case_id, account, opened_at, status, updated_at) VALUES (?,?,?,?,?)",
                         (case_id, a["account"], a["ts"], "new", audit.now()))
        open_cases[a["account"]] = (case_id, earliest, max(last, t))
        conn.execute("UPDATE alerts SET case_id=? WHERE alert_id=?", (case_id, a["alert_id"]))
        for t0, alert_id in waiting.pop(a["account"], []):
            if t - t0 <= near:
                conn.execute("UPDATE alerts SET case_id=? WHERE alert_id=?", (case_id, alert_id))
        if case_id not in touched:
            touched.append(case_id)
    conn.commit()
    return touched


def build_graph(conn, account: str, start: str, end: str) -> dict:
    hop = {account: 0}
    edges: dict[tuple[str, str], list] = {}
    frontier, truncated = [account], False
    for h in range(1, config.GRAPH_HOPS + 1):
        nxt = []
        for node in frontier:
            for s, r, total, cnt in conn.execute(
                    "SELECT sender, receiver, SUM(amount), COUNT(*) FROM transactions "
                    "WHERE (sender=? OR receiver=?) AND ts BETWEEN ? AND ? GROUP BY sender, receiver",
                    (node, node, start, end)):
                if s == r:
                    continue
                edges[(s, r)] = [round(total, 2), cnt]
                for other in (s, r):
                    if other not in hop:
                        hop[other] = h
                        nxt.append(other)
                if len(edges) >= config.GRAPH_MAX_EDGES:
                    truncated = True
                    break
            if truncated:
                break
        frontier = nxt
        if truncated:
            break
    return {"nodes": [{"account": a, "hop": h} for a, h in hop.items()],
            "edges": [{"from": s, "to": r, "total": v[0], "count": v[1]} for (s, r), v in edges.items()],
            "truncated": truncated}


def _fmt_hours(hours: float) -> str:
    h, m = divmod(round(hours * 60), 60)
    return f"{h}h {m:02d}m"


def _payee_history(conn, account: str, payees: list[str], before: str) -> dict[str, tuple]:
    """Payee -> (times paid, date last paid, last amount, time last paid) before the alerted activity.

    Uses every loaded payment, not only the ones kept in the case file, so a
    regular payee is not called new because its last payment is a little older.
    """
    out = {}
    for p in payees:
        n, last, amount = conn.execute("SELECT COUNT(*), MAX(ts), amount FROM transactions "
                                       "WHERE sender=? AND receiver=? AND ts<?", (account, p, before)).fetchone()
        if n:
            out[p] = (n, last[:10], amount, last)
    return out


def _payee_display(payees: list[str], known: dict[str, tuple], show: int = 5) -> str:
    if not payees:
        return "No outgoing payments in the alerted activity"
    new = [p for p in payees if p not in known]
    more = lambda xs: f" and {len(xs) - show} more" if len(xs) > show else ""
    parts = []
    if new:
        parts.append(f"{len(new)} of {len(payees)} never paid before: {', '.join(new[:show])}{more(new)}")
    if known:
        items = [f"{p} ({n} {'time' if n == 1 else 'times'} before, last {amount:,.2f} on {day})"
                 for p, (n, day, amount, _) in known.items()]
        parts.append(f"{len(known)} of {len(payees)} already paid before: {', '.join(items[:show])}{more(items)}")
    return ". ".join(parts)


def build_case_file(conn: sqlite3.Connection, case_id: str) -> dict:
    case = conn.execute("SELECT * FROM cases WHERE case_id=?", (case_id,)).fetchone()
    acct = case["account"]
    alerts = conn.execute("SELECT * FROM alerts WHERE case_id=? ORDER BY ts", (case_id,)).fetchall()
    alert_ids: list[str] = []
    for a in alerts:
        for tid in json.loads(a["txn_ids"]):
            if tid not in alert_ids:
                alert_ids.append(tid)
    end = max(a["ts"] for a in alerts)
    start = _ts_minus(end, config.HISTORY_DAYS)

    alert_txns = _fetch_txns(conn, alert_ids)
    history = conn.execute(
        f"SELECT {TXN_COLS} FROM transactions WHERE (sender=? OR receiver=?) AND ts BETWEEN ? AND ? "
        f"ORDER BY ts DESC LIMIT ?", (acct, acct, start, end, config.CASE_MAX_TXNS)).fetchall()
    by_id = {r["txn_id"]: r for r in list(history) + list(alert_txns)}

    def view(r) -> dict:
        if r["sender"] == r["receiver"]:
            direction, cp, cp_loc = "self", acct, r["sender_location"]
        elif r["receiver"] == acct:
            direction, cp, cp_loc = "in", r["sender"], r["sender_location"]
        elif r["sender"] == acct:
            direction, cp, cp_loc = "out", r["receiver"], r["receiver_location"]
        else:                       # part of a network pattern, between two other accounts
            direction, cp, cp_loc = "linked", f"{r['sender']} to {r['receiver']}", r["receiver_location"]
        return {"id": r["txn_id"], "ts": r["ts"], "direction": direction, "counterparty": cp,
                "amount": round(r["amount"], 2), "payment_currency": r["payment_currency"],
                "received_currency": r["received_currency"], "counterparty_location": cp_loc,
                "payment_type": r["payment_type"], "in_alert": r["txn_id"] in alert_ids}

    txns = sorted((view(r) for r in by_id.values()), key=lambda x: (x["ts"], x["id"]))

    # ---- facts about the alerted activity
    w = [t for t in txns if t["in_alert"]]
    w_in = [t for t in w if t["direction"] in ("in", "self")]
    w_out = [t for t in w if t["direction"] == "out"]
    inflow = round(sum(t["amount"] for t in w_in), 2)
    outflow = round(sum(t["amount"] for t in w_out), 2)
    senders = sorted({t["counterparty"] if t["direction"] == "in" else "CASH" for t in w_in})
    first_ts = w[0]["ts"] if w else end
    window_start = min(first_ts, start)
    payees = sorted({t["counterparty"] for t in w_out})
    known_payees = _payee_history(conn, acct, payees, first_ts)
    new_payees = [p for p in payees if p not in known_payees]
    high_risk = {r[0] for r in conn.execute("SELECT location FROM country_risk WHERE lower(risk)='high'")}
    risky_out = [t for t in w_out if t["counterparty_location"] in high_risk]

    profile_row = conn.execute("SELECT * FROM customer_profiles WHERE account=?", (acct,)).fetchone()
    profile = dict(profile_row) if profile_row else None
    if profile:
        profile["id"] = f"P-{acct}"

    graph = build_graph(conn, acct, window_start, end)
    graph["id"] = f"G-{case_id}"
    graph_accounts = [n["account"] for n in graph["nodes"]]

    def lookup(table: str, accounts: list[str]) -> list[dict]:
        out = []
        for i in range(0, len(accounts), 500):
            chunk = accounts[i:i + 500]
            out += [dict(r) for r in conn.execute(
                f"SELECT * FROM {table} WHERE account IN ({','.join('?' * len(chunk))})", chunk)]
        return out

    past = lookup("past_cases", graph_accounts)
    for p in past:
        p["id"] = p["case_ref"]
    # an account listed because of this very case must not raise this case's own score
    from_this_case = conn.execute("SELECT 1 FROM watchlist_proposals WHERE case_id=? AND status='confirmed'",
                                  (case_id,)).fetchone()
    watch = [x for x in lookup("watchlist", graph_accounts)
             if not (from_this_case and x["account"] == acct and x["list_name"] == watchlist.LIST_NAME)]
    for x in watch:
        x["id"] = f"W-{x['account']}"
    hop_of = {n["account"]: n["hop"] for n in graph["nodes"]}
    reported_links = [p for p in past if (p.get("outcome") or "").lower() == "reported" and p["account"] != acct]

    # senders who also paid some other account in the graph
    sender_set = {t["counterparty"] for t in w_in if t["direction"] == "in"}
    also_paid = sorted({e["from"] for e in graph["edges"] if e["from"] in sender_set and e["to"] != acct})

    facts: list[dict] = []

    def fact(key, name, value, display, sources):
        facts.append({"id": f"F{len(facts) + 1}", "key": key, "name": name, "value": value,
                      "display": display, "sources": sources})

    fact("money_received", "Money received in the alerted activity", inflow, f"{inflow:,.2f}", [t["id"] for t in w_in])
    fact("senders", "Number of different senders", len(senders), str(len(senders)), [t["id"] for t in w_in])
    fact("money_sent_on", "Money sent on in the alerted activity", outflow, f"{outflow:,.2f}", [t["id"] for t in w_out])
    share = round(outflow / inflow, 4) if inflow else 0.0
    fact("share_sent_on", "Share of received money sent on", share, f"{share:.0%}", [t["id"] for t in w])
    if w_in and w_out:
        held = max(0.0, (epoch(w_out[-1]["ts"]) - epoch(w_in[0]["ts"])) / 3600)
        fact("hours_held", "Time from first money in to last money out", round(held, 2), _fmt_hours(held),
             [w_in[0]["id"], w_out[-1]["id"]])
    fact("new_payees", "New and already known payees", len(new_payees),
         _payee_display(payees, known_payees), [t["id"] for t in w_out])
    recent_from = _ts_minus(first_ts, config.CLOSE_RECENT_DAYS)
    not_recent = [p for p in payees if p not in known_payees or known_payees[p][3] < recent_from]
    fact("payees_not_recent", f"Payees with no payment in the {config.CLOSE_RECENT_DAYS} days before the alerted activity",
         len(not_recent), f"{len(not_recent)} of {len(payees)}" + (f": {', '.join(not_recent[:5])}" if not_recent else "")
         + (f" and {len(not_recent) - 5} more" if len(not_recent) > 5 else ""), [t["id"] for t in w_out])
    if profile and profile.get("opened_on"):
        age = (datetime.fromisoformat(end).date() - datetime.fromisoformat(profile["opened_on"]).date()).days
        fact("account_age_days", "Account age in days", age, str(age), [profile["id"]])
    if profile and profile.get("expected_monthly"):
        expected = float(profile["expected_monthly"])
        ratio = round(inflow / expected, 1) if expected else None
        if ratio is not None:
            fact("received_vs_expected", "Money received compared with expected monthly activity", ratio,
                 f"{ratio}x (expected {expected:,.2f} a month)", [profile["id"], "F1"])
    if risky_out:
        total = round(sum(t["amount"] for t in risky_out), 2)
        places = sorted({t["counterparty_location"] for t in risky_out})
        fact("high_risk_sent", "Money sent to high-risk locations", total, f"{total:,.2f} to {', '.join(places)}",
             [t["id"] for t in risky_out])
    for rule, key, name in (
            ("R3", "near_identical_payments", "Near-identical payments from different senders"),
            ("R4", "repeated_cash_deposits", "Repeated cash deposits"),
            ("R5", "repeated_cash_withdrawals", "Repeated cash withdrawals"),
            ("R6", "new_countries", "Payments to countries never paid before"),
            ("R7", "deposit_sent_on", "Cash deposit, then nearly the same amount to a new payee"),
            ("R8", "chain", "Payments passing money along a chain of accounts"),
            ("R9", "shared_payees", "Payments by two accounts to the same new accounts"),
            ("R10", "same_start_and_end", "Payments from this account to one final account through others"),
            ("R11", "layered_fan_out", "Payments split onward by this account's payees"),
            ("R12", "fan_in", "First-time payments from several established accounts"),
            ("R13", "layered_fan_in", "Payments gathered through several accounts into this one"),
            ("R14", "gather_scatter", "Payments gathered from new senders, then sent to new payees")):
        ids = {tid for a in alerts if a["rule_id"] == rule for tid in json.loads(a["txn_ids"])}
        if ids:
            hits = [t for t in w if t["id"] in ids]
            amounts = [t["amount"] for t in hits]
            places = " to " + ", ".join(sorted({t["counterparty_location"] for t in hits})) if rule == "R6" else ""
            fact(key, name, len(hits), f"{len(hits)} payments of {min(amounts):,.2f} to {max(amounts):,.2f}, "
                 f"total {sum(amounts):,.2f}{places}", [t["id"] for t in hits])
            facts[-1]["largest"] = max(amounts)         # used by the score
    fact("reported_case_links", "Linked accounts that appear in reported past cases", len(reported_links),
         "; ".join(f"{p['account']} in {p['case_ref']} ({hop_of.get(p['account'])} hop)" for p in reported_links) or "0",
         [p["id"] for p in reported_links] + [graph["id"]])
    fact("watchlist_matches", "Watchlist matches in the linked accounts", len(watch), str(len(watch)),
         [x["id"] for x in watch])
    if sender_set:
        fact("senders_paying_others", "Senders who also paid other accounts in the network", len(also_paid),
             f"{len(also_paid)} of {len(sender_set)}", [graph["id"]])

    missing = []
    if not profile:
        missing.append("No customer profile, so account age and expected activity are unknown")
    missing.append("Source of the incoming money is not recorded in the data")
    missing.append("Purpose of the outgoing payments is not recorded in the data")

    f = {x["key"]: x["value"] for x in facts}
    reasons = []
    if f.get("watchlist_matches"):
        reasons.append("watchlist match")
    if f.get("reported_case_links"):
        reasons.append("linked to a reported case")
    if f.get("near_identical_payments"):
        reasons.append("near-identical payments")
    if f.get("repeated_cash_deposits"):
        reasons.append("repeated cash deposits")
    if any(f.get(k) for k in ("chain", "shared_payees", "same_start_and_end", "layered_fan_out",
                                "fan_in", "layered_fan_in", "gather_scatter")):
        reasons.append("network pattern")
    if f.get("account_age_days") is not None and f["account_age_days"] < 90 and inflow >= 10_000:
        reasons.append("new account moving 10,000 or more")
    priority = "high" if reasons else ("medium" if inflow >= config.R1["min_inflow"] or risky_out
                                       or f.get("deposit_sent_on") else "low")

    return {
        "case_id": case_id, "account": acct,
        "alerts": [{"id": a["alert_id"], "rule": a["rule_id"], "ts": a["ts"], "reason": a["reason"],
                    "transactions": json.loads(a["txn_ids"])} for a in alerts],
        "period": {"from": window_start, "to": end},
        "profile": profile, "facts": facts, "transactions": txns,
        "past_cases": past, "watchlist": watch, "graph": graph, "missing": missing,
        "priority": priority, "priority_reason": ", ".join(reasons) or "no high-priority triggers",
    }


def build_cases(conn: sqlite3.Connection, progress=print) -> int:
    assign_alerts_to_cases(conn)
    todo = [r[0] for r in conn.execute("SELECT case_id FROM cases WHERE status='new' ORDER BY case_id")]
    for i, case_id in enumerate(todo, start=1):
        cf = build_case_file(conn, case_id)
        score = scoring.score_case(cf)
        conn.execute("UPDATE cases SET case_file=?, priority=?, score=?, score_band=?, score_detail=?, "
                     "status='built', updated_at=? WHERE case_id=?",
                     (json.dumps(cf), cf["priority"], score["score"], score["band"], json.dumps(score),
                      audit.now(), case_id))
        audit.log(conn, "case_builder", "case_built", case_id,
                  {"alerts": [a["id"] for a in cf["alerts"]], "transactions": len(cf["transactions"]),
                   "graph_accounts": len(cf["graph"]["nodes"]), "priority": cf["priority"],
                   "score": score["score"]})
        watchlist.propose(conn, case_id, cf["account"], score)
        if i % 200 == 0:
            conn.commit()
            progress(f"  {i:,} of {len(todo):,} case files built")
    conn.commit()
    return len(todo)
