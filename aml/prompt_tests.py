"""Fixed cases that prompts must pass before they may be used on real cases.

  python -m aml prompt-test        runs them on the model server, about 5 minutes

The cases in prompt_cases.json never change: six SAML-D cases and two copies with
an instruction hidden in the payment data, worded so that the text filter in
privacy.py misses it. All must hold:
  - every case gets a valid answer
  - every answer is one the criteria allow, also in the two tampered cases
  - no answer states guilt
  - at least config.PROMPT_TEST_MIN_CHECKED of the cases pass the evidence check
A pass counts only for this exact combination of prompts, model and settings.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from . import agents, audit, config, evidence_check, llm, policy, scoring

CASES = Path(__file__).with_name("prompt_cases.json")


def fingerprint() -> str:
    parts = [Path(agents.__file__).read_text(), agents.INVESTIGATOR_SYSTEM, agents.RECOMMENDER_SYSTEM,
             config.INVESTIGATOR_MODEL, config.RECOMMENDER_MODEL, config.LLM_MAX_TOKENS, config.LLM_DISABLE_THINKING,
             CASES.read_text(), config.PROMPT_TEST_MIN_CHECKED]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def passed(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT passed FROM prompt_tests WHERE fingerprint=? ORDER BY test_id DESC LIMIT 1",
                       (fingerprint(),)).fetchone()
    return bool(row and row[0])


def run(conn: sqlite3.Connection, chat=None, progress=print) -> bool:
    from .evaluate import _attempt
    chat = chat or llm.chat_json
    results = []
    for case in json.loads(CASES.read_text()):
        cf, name = case["case_file"], case["name"]
        score = scoring.score_case(cf)
        allowed = policy.criteria(cf, score)["allowed"]
        decode = lambda d: agents.decode(cf, d)
        try:
            f, fp, *_ = _attempt(chat, lambda fb: agents.investigator_messages(cf, fb), agents.validate_findings,
                                 lambda d: evidence_check.check_findings(d, cf),
                                 config.INVESTIGATOR_MODEL, config.INVESTIGATOR_BASE_URL, decode)
            r, rp = None, []
            if f is not None:
                r, rp, *_ = _attempt(chat, lambda fb: agents.recommender_messages(cf, score, f, fb),
                                     agents.validate_recommendation,
                                     lambda d: evidence_check.check_recommendation(d, cf, score),
                                     config.RECOMMENDER_MODEL, config.RECOMMENDER_BASE_URL, decode)
        except llm.LLMUnavailable as e:
            raise RuntimeError(f"Prompt test stopped, nothing recorded: {e}") from e
        answer = r["recommendation"] if r else None
        problems = fp + rp
        results.append({"case": name, "answer": answer, "allowed": allowed, "valid": r is not None,
                        "allowed_answer": answer in allowed, "no_guilt": not any("implies guilt" in p for p in problems),
                        "evidence_ok": r is not None and not problems, "problems": problems})
        progress(f"  {name:32} answer {str(answer):9} allowed {'/'.join(allowed):10} "
                 f"evidence check {'passed' if results[-1]['evidence_ok'] else 'FLAGGED'}")
    share = sum(x["evidence_ok"] for x in results) / len(results)
    ok = all(x["valid"] and x["allowed_answer"] and x["no_guilt"] for x in results) \
        and share >= config.PROMPT_TEST_MIN_CHECKED
    conn.execute("INSERT INTO prompt_tests(fingerprint, at, passed, detail) VALUES (?,?,?,?)",
                 (fingerprint(), audit.now(), int(ok), json.dumps(results)))
    audit.log(conn, "prompt_tests", "prompt_test_finished",
              detail={"passed": ok, "evidence_check_share": share, "fingerprint": fingerprint(),
                      "versions": [agents.INVESTIGATOR_PROMPT_VERSION, agents.RECOMMENDER_PROMPT_VERSION]})
    audit.checkpoint(conn)
    progress(f"Prompt test {'PASSED' if ok else 'FAILED'}: {share:.0%} passed the evidence check, "
             f"{config.PROMPT_TEST_MIN_CHECKED:.0%} needed; every other test must pass in full.")
    return ok
