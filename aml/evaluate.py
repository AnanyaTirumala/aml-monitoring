"""Compare models on the same labelled cases, to choose which to use.

Runs the investigator and recommendation agents (with the evidence check and
retry) for each model, without changing any case. Writes a CSV report and
prints a summary. Labels are used only to score the models, never shown to them.

Model spec: "model-name" uses AML_LLM_BASE_URL; "model-name@http://host:port/v1"
uses that server, so you can compare models running on different ports.
"""
from __future__ import annotations

import csv
import json
import random
import sqlite3
import time
from pathlib import Path

from . import agents, audit, config, evidence_check, llm, scoring


def _parse(spec: str) -> tuple[str, str]:
    if "@" in spec:
        model, url = spec.split("@", 1)
        return model, url
    return spec, config.LLM_BASE_URL


def pick_cases(conn: sqlite3.Connection, n: int, seed: int = 7) -> list[tuple[str, bool]]:
    laundering = {r[0] for r in conn.execute("SELECT txn_id FROM labels WHERE is_laundering=1")}
    pos, neg = [], []
    for c in conn.execute("SELECT case_id FROM cases WHERE case_file IS NOT NULL"):
        ids = set()
        for a in conn.execute("SELECT txn_ids FROM alerts WHERE case_id=?", (c[0],)):
            ids |= set(json.loads(a[0]))
        (pos if ids & laundering else neg).append(c[0])
    rnd = random.Random(seed)
    rnd.shuffle(pos)
    rnd.shuffle(neg)
    half = n // 2
    chosen = [(c, True) for c in pos[:half]] + [(c, False) for c in neg[:n - min(half, len(pos))]]
    return chosen[:n]


def _attempt(chat, build, validate, check, model, url, decode=lambda d: d):
    feedback, out, problems, calls, secs, tokens = None, None, [], 0, 0.0, 0
    for _ in (1, 2):
        system, user = build(feedback)
        try:
            r = chat(system, user, model, url)
        except llm.LLMBadOutput as e:
            calls += 1
            feedback = [str(e)]
            continue
        calls += 1
        secs += r.seconds
        tokens += (r.prompt_tokens or 0) + (r.completion_tokens or 0)
        shape = validate(r.data)
        if shape:
            feedback = shape
            continue
        out = decode(r.data)
        problems = check(out)
        if not problems:
            break
        feedback = problems
    return out, problems, calls, secs, tokens


def evaluate(conn: sqlite3.Connection, model_specs: list[str], n_cases: int = 20, chat=None, progress=print) -> Path:
    chat = chat or llm.chat_json
    cases = pick_cases(conn, n_cases)
    if not cases:
        raise RuntimeError("No built cases with labels. Run load-saml, detect and build-cases first.")
    config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = config.REPORTS_DIR / f"eval-{time.strftime('%Y%m%d-%H%M%S')}.csv"
    rows = []
    for spec in model_specs:
        llm.check_address(_parse(spec)[1])
    for spec in model_specs:
        model, url = _parse(spec)
        progress(f"Model {model} at {url}")
        for case_id, truly in cases:
            cf = json.loads(conn.execute("SELECT case_file FROM cases WHERE case_id=?", (case_id,)).fetchone()[0])
            score = scoring.score_case(cf)
            row = {"model": model, "case_id": case_id, "truly_suspicious": truly, "score": score["score"]}
            try:
                f, fp, c1, s1, t1 = _attempt(chat, lambda fb: agents.investigator_messages(cf, fb),
                                             agents.validate_findings, lambda d: evidence_check.check_findings(d, cf),
                                             model, url, lambda d: agents.decode(cf, d))
                if f is None:
                    raise llm.LLMBadOutput("no valid findings after retry")
                r, rp, c2, s2, t2 = _attempt(chat, lambda fb: agents.recommender_messages(cf, score, f, fb),
                                             agents.validate_recommendation,
                                             lambda d: evidence_check.check_recommendation(d, cf, score), model, url,
                                             lambda d: agents.decode(cf, d))
                if r is None:
                    raise llm.LLMBadOutput("no valid recommendation after retry")
                row.update(recommendation=r["recommendation"], check_passed=not (fp + rp),
                           unsupported_claims=len(fp + rp), calls=c1 + c2, seconds=round(s1 + s2, 1),
                           tokens=t1 + t2, error="")
            except llm.LLMError as e:
                row.update(recommendation="", check_passed=False, unsupported_claims="", calls="", seconds="",
                           tokens="", error=str(e)[:200])
            rows.append(row)
            progress(f"  {case_id} ({'suspicious' if truly else 'normal'}): {row['recommendation'] or 'ERROR'}")
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    progress("\nSummary")
    progress(f"{'model':40} {'ok':>4} {'esc|susp':>9} {'close|norm':>11} {'checks':>7} {'sec/case':>9}")
    for spec in model_specs:
        model, _ = _parse(spec)
        mr = [r for r in rows if r["model"] == model]
        ok = [r for r in mr if not r["error"]]
        sus = [r for r in ok if r["truly_suspicious"]]
        nor = [r for r in ok if not r["truly_suspicious"]]
        rate = lambda xs, cond: f"{sum(1 for x in xs if cond(x))}/{len(xs)}"
        secs = [r["seconds"] for r in ok if r["seconds"] != ""]
        progress(f"{model[:40]:40} {len(ok):>4} {rate(sus, lambda x: x['recommendation'] == 'escalate'):>9} "
                 f"{rate(nor, lambda x: x['recommendation'] == 'close'):>11} "
                 f"{rate(ok, lambda x: x['check_passed']):>7} {(sum(secs) / len(secs)) if secs else 0:>9.1f}")
    audit.log(conn, "system", "evaluation_run", detail={"models": model_specs, "cases": len(cases), "report": str(path)})
    conn.commit()
    return path
