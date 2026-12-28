"""Monitoring: how the agents behave, by prompt version, model and code version.

A case counts under the versions that produced its latest answer. Warnings use
the limits in config.MONITOR_LIMITS. Labels are not used here.
"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict

from . import config

ANSWERS = ("close", "ask", "escalate")


def compute(conn: sqlite3.Connection) -> list[dict]:
    """One row per combination of versions, oldest first."""
    runs = defaultdict(list)
    for r in conn.execute("SELECT * FROM agent_runs WHERE case_id IS NOT NULL ORDER BY run_id"):
        runs[r["case_id"]].append(r)
    cases = {c["case_id"]: c for c in conn.execute("SELECT case_id, status, recommendation, check_result FROM cases")}
    groups: dict[tuple, list] = {}
    for case_id, rs in runs.items():
        inv = [r for r in rs if r["agent"] == "investigator"][-1:]
        rec = [r for r in rs if r["agent"] == "recommender"][-1:]
        last = rs[-1]
        key = (last["model"], inv[0]["prompt_version"] if inv else "-", rec[0]["prompt_version"] if rec else "-",
               last["code_version"] or "before v7")
        same = [r for r in rs if r["prompt_version"] in key[1:3] and (r["code_version"] or "before v7") == key[3]]
        groups.setdefault(key, []).append((rs[0]["run_id"], cases.get(case_id), same))
    rows = []
    for key, items in sorted(groups.items(), key=lambda kv: min(i[0] for i in kv[1])):
        calls = [r for _, _, rs in items for r in rs]
        n = len(items)
        finished = [c for _, c, _ in items if c and c["recommendation"] and c["check_result"]
                    and c["status"] != "needs_manual_review"]
        answers = [json.loads(c["recommendation"])["recommendation"] for c in finished]
        # an unreachable server is not the model's fault, so it is counted apart
        down = [r for r in calls if (r["error"] or "").startswith(("Cannot reach", "Model server error"))]
        row = {
            "model": key[0], "investigator": key[1], "recommender": key[2], "code": key[3], "cases": n,
            "pass_rate": sum(json.loads(c["check_result"])["passed"] for c in finished) / len(finished) if finished else None,
            "json_failures": sum(not r["ok"] for r in calls if r not in down) / len(calls) if calls else None,
            "server_errors": len(down), "manual": 1 - len(finished) / n,
            **{a: answers.count(a) / len(answers) if answers else None for a in ANSWERS},
            "seconds": sum(r["seconds"] or 0 for r in calls) / n,
            "tokens": sum((r["prompt_tokens"] or 0) + (r["completion_tokens"] or 0) for r in calls) / n,
        }
        row["warnings"] = _warnings(row, rows[-1] if rows else None)
        rows.append(row)
    return rows


def _warnings(row: dict, before: dict | None) -> list[str]:
    limit, out = config.MONITOR_LIMITS, []
    if row["cases"] < limit["min_cases"]:
        return out
    if row["pass_rate"] is not None and row["pass_rate"] < limit["pass_rate_min"]:
        out.append(f"evidence check pass rate {row['pass_rate']:.0%} is below {limit['pass_rate_min']:.0%}")
    for key, name in (("json_failures", "invalid JSON"), ("manual", "cases sent to manual review")):
        if row[key] and row[key] > limit[f"{key}_max"]:
            out.append(f"{name} {row[key]:.0%} is above {limit[f'{key}_max']:.0%}")
    for key in ("seconds", "tokens"):
        if row[key] > limit[f"{key}_max"]:
            out.append(f"{key} per case {row[key]:,.0f} is above {limit[f'{key}_max']:,}")
    if before and before["cases"] >= limit["min_cases"]:
        for a in ANSWERS:
            if row[a] is not None and before[a] is not None and abs(row[a] - before[a]) > limit["mix_change_max"]:
                out.append(f"share of '{a}' went from {before[a]:.0%} to {row[a]:.0%}")
    return out


def table(rows: list[dict]) -> list[dict]:
    """The rows as text, for the page and the command line."""
    pct = lambda v: "-" if v is None else f"{v:.0%}"
    return [{"Model": r["model"], "Prompts": f"{r['investigator']} / {r['recommender']}", "Code": r["code"],
             "Cases": r["cases"], "Check passed": pct(r["pass_rate"]), "Invalid JSON": pct(r["json_failures"]),
             "Manual": pct(r["manual"]), "Close": pct(r["close"]), "Ask": pct(r["ask"]),
             "Escalate": pct(r["escalate"]), "Seconds": f"{r['seconds']:.0f}", "Tokens": f"{r['tokens']:,.0f}",
             "Warnings": "; ".join(r["warnings"]) or "none"} for r in rows]
