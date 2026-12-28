"""Orchestrator: runs steps 3 to 6 for each built case, in a fixed order.

  built -> investigating -> (step 3 investigator, step 6 check, one retry)
        -> step 4 score
        -> step 5 recommendation, step 6 check, one retry
        -> ready_for_review

If the model server fails at any point, the case becomes needs_manual_review:
the investigator still sees the case file and the score, with a warning.
Unsupported claims that survive the retry are kept, flagged and shown.
Every agent call is recorded in agent_runs and every stage in the audit log.
The exact prompt and case file are saved too (agent_inputs), so any answer can be
traced to its input: python -m aml trace --case C00012

Before anything is sent, the model address must be approved (llm.check_address)
and the prompts must have passed the fixed test cases (prompt_tests.py).
"""
from __future__ import annotations

import functools
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Callable

from . import agents, audit, config, evidence_check, llm, prompt_tests, scoring

ChatFn = Callable[[str, str, str, str], llm.LLMResult]


def _set(conn, case_id: str, **fields) -> None:
    fields["updated_at"] = audit.now()
    cols = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE cases SET {cols} WHERE case_id=?", (*fields.values(), case_id))


@functools.lru_cache
def code_version() -> str:
    """The version name plus a hash of the project's code, for example v7+3fa9c1d2e4b5."""
    h = hashlib.sha256()
    for p in sorted(Path(__file__).parent.glob("*.py")):
        h.update(p.name.encode() + p.read_bytes())
    return f"{config.VERSION}+{h.hexdigest()[:12]}"


def _save_input(conn, kind: str, content: str) -> str:
    digest = hashlib.sha256(content.encode()).hexdigest()
    conn.execute("INSERT OR IGNORE INTO agent_inputs(hash, kind, content) VALUES (?,?,?)", (digest, kind, content))
    return digest


def _settings() -> str:
    return json.dumps({"temperature": 0, "max_tokens": config.LLM_MAX_TOKENS,
                       "thinking": not config.LLM_DISABLE_THINKING}, sort_keys=True)


def _record_run(conn, case_id, agent, model, version, attempt, result=None, error=None, started=None, *, inputs):
    conn.execute(
        "INSERT INTO agent_runs(case_id, agent, model, prompt_version, attempt, started_at, seconds, ok, "
        "prompt_tokens, completion_tokens, output, error, system_hash, user_hash, case_file_hash, code_version, "
        "base_url, settings) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (case_id, agent, model, version, attempt, started, getattr(result, "seconds", None),
         1 if result and not error else 0, getattr(result, "prompt_tokens", None),
         getattr(result, "completion_tokens", None), getattr(result, "raw", None), error,
         inputs["system"], inputs["user"], inputs["case_file"], code_version(), inputs["base_url"], _settings()))


def _run_agent(conn, case_id, name, version, model, base_url, build_messages, validate, check, chat: ChatFn,
               case_file: str, decode):
    """Call an agent, validate its JSON and check its claims, retrying once with feedback.

    Returns (output, remaining_problems). Raises llm.LLMError if the model fails.
    """
    feedback = None
    out, problems = None, []
    for attempt in (1, 2):
        system, user = build_messages(feedback)
        started = audit.now()
        inputs = {"system": _save_input(conn, "system", system), "user": _save_input(conn, "user", user),
                  "case_file": _save_input(conn, "case_file", case_file), "base_url": base_url}
        try:
            result = chat(system, user, model, base_url)
        except llm.LLMBadOutput as e:
            _record_run(conn, case_id, name, model, version, attempt, result=e, error=str(e), started=started, inputs=inputs)
            if attempt == 2:
                if out is not None:          # keep the first, checked answer
                    return out, problems
                raise
            feedback = [str(e) + ". Reply with one JSON object only."]
            continue
        except llm.LLMError as e:
            _record_run(conn, case_id, name, model, version, attempt, error=str(e), started=started, inputs=inputs)
            raise
        shape = validate(result.data)
        answer = result.data if shape else decode(result.data)
        new_problems = shape or check(answer)
        _record_run(conn, case_id, name, model, version, attempt, result=result,
                    error="; ".join(shape) if shape else None, started=started, inputs=inputs)
        audit.log(conn, name, f"{name}_answered", case_id,
                  {"model": model, "prompt_version": version, "attempt": attempt, "problems": new_problems,
                   "model_address": base_url, "code_version": code_version(),
                   "input_hashes": [inputs["system"], inputs["user"], inputs["case_file"]],
                   "output_hash": hashlib.sha256((result.raw or "").encode()).hexdigest()})
        if shape:
            if attempt == 2:
                if out is not None:
                    return out, problems
                raise llm.LLMBadOutput("; ".join(shape))
            feedback = shape
            continue
        out, problems = answer, new_problems
        if not problems:
            break
        feedback = problems
    return out, problems


def process_case(conn: sqlite3.Connection, case_id: str, chat: ChatFn | None = None) -> str:
    chat = chat or llm.chat_json
    case = conn.execute("SELECT * FROM cases WHERE case_id=?", (case_id,)).fetchone()
    cf = json.loads(case["case_file"])
    decode = lambda answer: agents.decode(cf, answer)
    removed = agents.removed_text(cf)
    if removed:
        audit.log(conn, "orchestrator", "instruction_text_removed", case_id, {"texts": removed})
    _set(conn, case_id, status="investigating", warning=None)
    audit.log(conn, "orchestrator", "stage_started", case_id, {"stage": "investigator"})
    conn.commit()

    score = scoring.score_case(cf)
    try:
        findings, f_problems = _run_agent(
            conn, case_id, "investigator", agents.INVESTIGATOR_PROMPT_VERSION,
            config.INVESTIGATOR_MODEL, config.INVESTIGATOR_BASE_URL,
            lambda fb: agents.investigator_messages(cf, fb), agents.validate_findings,
            lambda d: evidence_check.check_findings(d, cf), chat, case["case_file"], decode)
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
            lambda d: evidence_check.check_recommendation(d, cf, score), chat, case["case_file"], decode)
    except llm.LLMError as e:
        return _manual(conn, case_id, score, f"Recommendation agent failed: {e}")

    problems = f_problems + r_problems
    check = {"passed": not problems, "problems": problems}
    warning = (f"The evidence check found {len(problems)} unsupported claim(s) or broken criteria after one retry. "
               "They are flagged below; do not rely on them.") if problems else None
    if removed:
        warning = (f"{len(removed)} text(s) in the case data looked like instructions to the AI and were not sent to it. "
                   "Check the records yourself. ") + (warning or "")
    _set(conn, case_id, recommendation=json.dumps(rec), check_result=json.dumps(check),
         status="ready_for_review", warning=warning)
    audit.log(conn, "evidence_check", "check_finished", case_id, check)
    audit.log(conn, "orchestrator", "ready_for_review", case_id, {"recommendation": rec["recommendation"]})
    audit.checkpoint(conn)
    return "ready_for_review"


def _manual(conn, case_id: str, score: dict, message: str) -> str:
    _set(conn, case_id, status="needs_manual_review", score=score["score"], score_band=score["band"],
         score_detail=json.dumps(score), warning=message + ". Review the facts and transactions manually.")
    audit.log(conn, "orchestrator", "sent_to_manual_review", case_id, {"reason": message})
    audit.checkpoint(conn)
    return "needs_manual_review"


def process_cases(conn: sqlite3.Connection, case_ids: list[str] | None = None, limit: int | None = None,
                  chat: ChatFn | None = None, progress=print, allow_untested: bool = False) -> dict[str, int]:
    for url in {config.INVESTIGATOR_BASE_URL, config.RECOMMENDER_BASE_URL}:
        try:
            llm.check_address(url)
        except llm.ModelAddressRefused as e:
            audit.log(conn, "orchestrator", "model_address_refused", detail={"reason": str(e)})
            audit.checkpoint(conn)
            raise
    if chat is None and not prompt_tests.passed(conn):       # a given `chat` is a stand-in used by tests
        if not allow_untested:
            raise RuntimeError("These prompts and this model have not passed the fixed test cases. "
                               "Run: python -m aml prompt-test")
        audit.log(conn, "orchestrator", "untested_prompts_allowed", detail={"fingerprint": prompt_tests.fingerprint()})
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
