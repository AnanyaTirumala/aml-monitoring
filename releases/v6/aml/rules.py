"""Step 1: fixed rules raise alerts. No AI.

What happens:
  Transactions are replayed one at a time in time order, as if arriving live.
  For every account the code keeps a 24-hour window in memory: money in, money
  out, and who it came from. After each transaction the window is updated and
  the rules are checked.

  R1  Money in and out quickly: in the last 24 hours the account received at
      least 20,000 from at least 5 senders and has sent on at least 90% of it.
      Checked when money leaves the account. Fires at most once per account
      per 24 hours.
  R2  Large payment to a high-risk country: a single payment over 10,000 to a
      location marked high risk in country_risk. Never opens a case by itself
      (see config.SUPPORTING_RULES).

  R3  Near-identical payments (possible structuring): in the last 7 days, at
      least 4 non-cash payments of 2,000 to 10,000 arrived, each from a
      different sender, and the amounts differ by about 5% or less.
  R4  Repeated cash deposits (possible smurfing): at least 4 cash deposits of
      1,000 or more into the account in 7 days.
  R5  Repeated cash withdrawals: at least 5 from the account in 7 days.
  R3 to R5 are checked on each payment of their kind and fire each time the
  condition holds, so later payments are covered too. The case builder merges
  these alerts into one case.

  R6 to R14 look at history and at several accounts together: see network.py.

  With date_from, earlier payments are only used as history and raise no alerts.

  Thresholds live in config.py. The labels table is never read here.
"""
from __future__ import annotations

import json
import sqlite3
import statistics
from collections import defaultdict, deque
from datetime import datetime

from . import audit, config
from .network import NetworkRules


def epoch(ts: str) -> float:
    return datetime.fromisoformat(ts).timestamp()


class PatternRules:
    """Rules R3 to R5. Keeps a 7-day window per account for each rule."""

    def __init__(self) -> None:
        self.windows: dict[tuple[str, str], deque] = defaultdict(deque)

    def _add(self, rule: str, account: str, days: int, item: tuple) -> deque:
        w = self.windows[(rule, account)]
        w.append(item)
        while w[0][0] < item[0] - days * 86400:
            w.popleft()
        return w

    def check(self, txn_id, t, sender, receiver, amount, payment_type) -> list[tuple]:
        """Return (rule, account, transaction IDs, reason) for each rule that fires."""
        item = (t, amount, sender, txn_id)
        ids = lambda w: [e[3] for e in w]
        r3, r4, r5 = config.R3, config.R4, config.R5
        if payment_type == "Cash Deposit":
            if amount >= r4["min_amount"]:
                w = self._add("R4", receiver, r4["window_days"], item)
                if len(w) >= r4["min_payments"]:
                    return [("R4", receiver, ids(w), f"{len(w)} cash deposits totalling {sum(e[1] for e in w):,.2f} "
                                                     f"within {r4['window_days']} days")]
        elif payment_type == "Cash Withdrawal":
            w = self._add("R5", sender, r5["window_days"], item)
            if len(w) >= r5["min_payments"]:
                return [("R5", sender, ids(w), f"{len(w)} cash withdrawals totalling {sum(e[1] for e in w):,.2f} "
                                               f"within {r5['window_days']} days")]
        elif sender != receiver and r3["min_amount"] <= amount < r3["max_amount"]:
            w = self._add("R3", receiver, r3["window_days"], item)
            amounts = [e[1] for e in w]
            if (len(w) >= r3["min_payments"] and len({e[2] for e in w}) == len(w)
                    and statistics.pstdev(amounts) <= r3["max_spread"] * statistics.mean(amounts)):
                return [("R3", receiver, ids(w), f"{len(w)} near-identical payments of {min(amounts):,.2f} to "
                                                 f"{max(amounts):,.2f} from {len(w)} different senders "
                                                 f"within {r3['window_days']} days")]
        return []


def run_detection(conn: sqlite3.Connection, reset: bool = False, progress=print,
                  date_from: str | None = None) -> int:
    if conn.execute("SELECT COUNT(*) FROM alerts").fetchone()[0]:
        if not reset:
            raise RuntimeError("Alerts already exist. Use --reset to run detection again.")
        if conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]:
            raise RuntimeError("People have already made decisions on these cases; they cannot be deleted. "
                               "Start a new database file instead (set AML_DB).")
        if conn.execute("SELECT COUNT(*) FROM watchlist_proposals WHERE status<>'pending'").fetchone()[0]:
            raise RuntimeError("People have already decided on watchlist accounts from these cases. "
                               "Start a new database file instead (set AML_DB).")
        conn.execute("DELETE FROM watchlist_proposals")
        conn.execute("DELETE FROM alerts")
        conn.execute("DELETE FROM cases")
        conn.execute("DELETE FROM agent_runs")
        audit.log(conn, "system", "detection_reset")

    high_risk = {r[0] for r in conn.execute("SELECT location FROM country_risk WHERE lower(risk)='high'")}
    r1, r2 = config.R1, config.R2
    window_s = r1["window_hours"] * 3600
    windows: dict[str, deque] = defaultdict(deque)   # account -> (t, kind, amount, counterparty, txn_id)
    last_r1: dict[str, float] = {}
    alerts: list[tuple] = []
    patterns, network = PatternRules(), NetworkRules()
    seen = 0

    def prune(w: deque, t: float) -> None:
        while w and w[0][0] < t - window_s:
            w.popleft()

    cur = conn.execute("SELECT txn_id, ts, sender, receiver, amount, receiver_location, payment_type "
                       "FROM transactions ORDER BY ts, txn_id")
    for txn_id, ts, sender, receiver, amount, receiver_loc, payment_type in cur:
        seen += 1
        if seen % 500_000 == 0:
            progress(f"  {seen:,} transactions checked, {len(alerts):,} alerts so far")
        t = epoch(ts)

        live = not date_from or ts >= date_from      # before date_from: history only
        found = patterns.check(txn_id, t, sender, receiver, amount, payment_type)
        found += network.check(txn_id, t, sender, receiver, amount, payment_type, receiver_loc)
        if live:
            alerts += [(rule, account, ts, list(dict.fromkeys(ids)), reason) for rule, account, ids, reason in found]

        if sender == receiver:                       # e.g. a cash deposit recorded on one account
            windows[receiver].append((t, "in", amount, "CASH", txn_id))
            prune(windows[receiver], t)
            continue

        windows[receiver].append((t, "in", amount, sender, txn_id))
        windows[sender].append((t, "out", amount, receiver, txn_id))
        prune(windows[receiver], t)
        prune(windows[sender], t)

        # R2: large payment to a high-risk country
        if live and receiver_loc in high_risk and amount > r2["min_amount"]:
            alerts.append(("R2", sender, ts, [txn_id],
                           f"Sent {amount:,.2f} to an account in {receiver_loc}, a high-risk location"))

        # R1: money in and out quickly (checked on the account money just left)
        w = windows[sender]
        inflow = sum(e[2] for e in w if e[1] == "in")
        if inflow < r1["min_inflow"]:
            continue
        senders = {e[3] for e in w if e[1] == "in"}
        outflow = sum(e[2] for e in w if e[1] == "out")
        if (live and len(senders) >= r1["min_senders"] and outflow >= r1["pass_through"] * inflow
                and t - last_r1.get(sender, float("-inf")) > window_s):
            last_r1[sender] = t
            alerts.append(("R1", sender, ts, [e[4] for e in w],
                           f"Received {inflow:,.2f} from {len(senders)} senders and sent on {outflow:,.2f} "
                           f"({outflow / inflow:.0%}) within {r1['window_hours']} hours"))

    conn.executemany(
        "INSERT INTO alerts(alert_id, rule_id, account, ts, txn_ids, reason) VALUES (?,?,?,?,?,?)",
        [(f"A{i:06d}", rule, acct, ts, json.dumps(ids), reason)
         for i, (rule, acct, ts, ids, reason) in enumerate(alerts, start=1)],
    )
    audit.log(conn, "rules", "detection_run",
              detail={"transactions": seen, "alerts": len(alerts), "r1": r1, "r2": r2,
                      "r3": config.R3, "r4": config.R4, "r5": config.R5,
                      "r6": config.R6, "r7": config.R7, "r8": config.R8, "r9": config.R9, "r10": config.R10,
                      "r11": config.R11, "r12": config.R12, "r13": config.R13, "r14": config.R14,
                      "supporting_rules": config.SUPPORTING_RULES, "alerts_from": date_from,
                      "high_risk_locations": sorted(high_risk)})
    conn.commit()
    return len(alerts)
