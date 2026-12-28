"""Orchestrator: runs steps 3 to 6 for each built case, in a fixed order.

  built -> investigating -> (step 3 investigator, step 6 check, one retry)
        -> step 4 score
        -> step 5 recommendation, step 6 check, one retry
        -> ready_for_review

If the model server fails at any point, the case becomes needs_manual_review:
the investigator still sees the case file and the score, with a warning.
Unsupported claims that survive the retry are kept, flagged and shown.
Every agent call is recorded in agent_runs and every stage in the audit log.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Callable

from . import agents, audit, config, evidence_check, llm, scoring

ChatFn = Callable[[str, str, str, str], llm.LLMResult]


def _set(conn, case_id: str, **fields) -> None:
    fields["updated_at"] = audit.now()
    cols = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE cases SET {cols} WHERE case_id=?", (*fields.values(), case_id))


def _record_run(conn, case_id, agent, model, version, attempt, result=None, error=None, started=None):
    conn.execute(
        "INSERT INTO agent_runs(case_id, agent, model, prompt_version, attempt, started_at, seconds, ok, "
        "prompt_tokens, completion_tokens, output, error) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (case_id, agent, model, version, attempt, started, getattr(result, "seconds", None),
         1 if result and not error else 0, getattr(result, "prompt_tokens", None),
         getattr(result, "completion_tokens", None), getattr(result, "raw", None), error))


def _run_agent(conn, case_id, name, version, model, base_url, build_messages, validate, check, chat: ChatFn):
    """Call an agent, validate its JSON and check its claims, retrying once with feedback.

    Returns (output, remaining_problems). Raises llm.LLMError if the model fails.
    """
    feedback = None
    out, problems = None, []
    for attempt in (1, 2):
        system, user = build_messages(feedback)
        started = audit.now()
        try:
            result = chat(system, user, model, base_url)
        except llm.LLMBadOutput as e:
            _record_run(conn, case_id, name, model, version, attempt, result=e, error=str(e), started=started)
            if attempt == 2:
                if out is not None:          # keep the first, checked answer
                    return out, problems
                raise
            feedback = [str(e) + ". Reply with one JSON object only."]
            continue
        except llm.LLMError as e:
            _record_run(conn, case_id, name, model, version, attempt, error=str(e), started=started)
            raise
        shape = validate(result.data)
        new_problems = shape or check(result.data)
        _record_run(conn, case_id, name, model, version, attempt, result=result,
                    error="; ".join(shape) if shape else None, started=started)
        audit.log(conn, name, f"{name}_answered", case_id,
                  {"model": model, "prompt_version": version, "attempt": attempt, "problems": new_problems})
        if shape:
            if attempt == 2:
                if out is not None:
                    return out, problems
                raise llm.LLMBadOutput("; ".join(shape))
            feedback = shape
            continue
        out, problems = result.data, new_problems
        if not problems:
            break
        feedback = problems
    return out, problems


def process_case(conn: sqlite3.Connection, case_id: str, chat: ChatFn | None = None) -> str:
    chat = chat or llm.chat_json
    case = conn.execute("SELECT * FROM cases WHERE case_id=?", (case_id,)).fetchone()
    cf = json.loads(case["case_file"])
    _set(conn, case_id, status="investigating", warning=None)
    audit.log(conn, "orchestrator", "stage_started", case_id, {"stage": "investigator"})
    conn.commit()

    score = scoring.score_case(cf)
    try:
        findings, f_problems = _run_agent(
            conn, case_id, "investigator", agents.INVESTIGATOR_PROMPT_VERSION,
            config.INVESTIGATOR_MODEL, config.INVESTIGATOR_BASE_URL,
            lambda fb: agents.investigator_messages(cf, fb), agents.validate_findings,
            lambda d: evidence_check.check_findings(d, cf), chat)
    except llm.LLMError as e:
        return _manual(conn, case_id, score, f"Investigator agent failed: {e}")

    _set(conn, case_id, findings=json.dumps(findings), score=score["score"], score_band=score["band"],
         score_detail=json.dumps(score))
    audit.log(conn, "scoring", "score_set", case_id,
              {"score": score["score"], "band": score["band"], "version": score["version"]})
    conn.commit()

    try:
        rec, r_problems = _run_agent(
            conn, case_id, "recommender", agents.RECOMMENDER_PROMPT_VERSION,
            config.RECOMMENDER_MODEL, config.RECOMMENDER_BASE_URL,
            lambda fb: agents.recommender_messages(cf, score, findings, fb), agents.validate_recommendation,
            lambda d: evidence_check.check_recommendation(d, cf, score), chat)
    except llm.LLMError as e:
        return _manual(conn, case_id, score, f"Recommendation agent failed: {e}")

    problems = f_problems + r_problems
    check = {"passed": not problems, "problems": problems}
    warning = (f"The evidence check found {len(problems)} unsupported claim(s) or broken criteria after one retry. "
               "They are flagged below; do not rely on them.") if problems else None
    _set(conn, case_id, recommendation=json.dumps(rec), check_result=json.dumps(check),
         status="ready_for_review", warning=warning)
    audit.log(conn, "evidence_check", "check_finished", case_id, check)
    audit.log(conn, "orchestrator", "ready_for_review", case_id, {"recommendation": rec["recommendation"]})
    conn.commit()
    return "ready_for_review"


def _manual(conn, case_id: str, score: dict, message: str) -> str:
    _set(conn, case_id, status="needs_manual_review", score=score["score"], score_band=score["band"],
         score_detail=json.dumps(score), warning=message + ". Review the facts and transactions manually.")
    audit.log(conn, "orchestrator", "sent_to_manual_review", case_id, {"reason": message})
    conn.commit()
    return "needs_manual_review"


def process_cases(conn: sqlite3.Connection, case_ids: list[str] | None = None, limit: int | None = None,
                  chat: ChatFn | None = None, progress=print) -> dict[str, int]:
    if case_ids is None:
        q = ("SELECT case_id FROM cases WHERE status='built' ORDER BY "
             "CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, case_id")
        case_ids = [r[0] for r in conn.execute(q)]
    if limit:
        case_ids = case_ids[:limit]
    counts: dict[str, int] = {}
    for i, cid in enumerate(case_ids, start=1):
        status = process_case(conn, cid, chat)
        counts[status] = counts.get(status, 0) + 1
        progress(f"  [{i}/{len(case_ids)}] {cid}: {status}")
    return counts
