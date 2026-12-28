"""Criteria for close, ask and escalate. Plain code, no AI.

  escalate  score is High, or an R3, R4 or network (R8 to R14) pattern, or a link to a watchlisted account
  ask       otherwise, when one specific answer would change the decision
  close     score is Low, nothing above applies, no R7 pattern, every payee was also paid in the
            30 days before the alert, and the file shows a normal explanation

`criteria` works out which limits apply and is sent to the recommendation
agent. `check` compares its answer with them. The agent still chooses between
ask and close when both are open, and people make the final decision.
"""
from __future__ import annotations

from . import config


def criteria(case_file: dict, score: dict) -> dict:
    facts = {f["key"]: f for f in case_file["facts"]}
    value = lambda key: facts[key]["value"] if key in facts else 0
    must = []
    if score["score"] >= config.SCORE_HIGH:
        must.append({"why": f"Risk score is {config.SCORE_HIGH} or more", "evidence": ["SCORE"]})
    for key, why in (("near_identical_payments", "Near-identical payments from different senders"),
                     ("repeated_cash_deposits", "Repeated cash deposits"),
                     ("chain", "Money passed through a chain of accounts"),
                     ("shared_payees", "Two accounts paid the same new accounts"),
                     ("same_start_and_end", "Money reached one account through several others"),
                     ("layered_fan_out", "Payees split the money onward"),
                     ("fan_in", "Several established accounts paid this account for the first time"),
                     ("layered_fan_in", "Money was gathered through several accounts into this one"),
                     ("gather_scatter", "Money was gathered from new senders and sent on to new payees"),
                     ("watchlist_matches", "Link to an account on the watchlist")):
        if value(key):
            must.append({"why": why, "evidence": [facts[key]["id"]]})
    no_close = []
    if score["score"] >= config.SCORE_MEDIUM:
        no_close.append({"why": f"Risk score is {config.SCORE_MEDIUM} or more", "evidence": ["SCORE"]})
    if value("deposit_sent_on"):
        no_close.append({"why": "A cash deposit was sent on to a new payee",
                         "evidence": [facts["deposit_sent_on"]["id"]]})
    if value("high_risk_sent") and value("new_payees"):
        no_close.append({"why": "Money went to a high-risk location and at least one payee is new",
                         "evidence": [facts["high_risk_sent"]["id"], facts["new_payees"]["id"]]})
    # A case file built before this fact existed cannot show recent payments, so it cannot be closed.
    if "payees_not_recent" not in facts:
        no_close.append({"why": "This case file does not show when payees were last paid; rebuild it", "evidence": []})
    elif value("payees_not_recent"):
        no_close.append({"why": f"At least one payee was not paid in the {config.CLOSE_RECENT_DAYS} days before the alert",
                         "evidence": [facts["payees_not_recent"]["id"]]})
    allowed = ["escalate"] if must else ["ask"] if no_close else ["ask", "close"]
    return {"allowed": allowed, "must_escalate_because": must, "cannot_close_because": no_close}


def _filled(item) -> bool:
    return isinstance(item, dict) and bool(str(item.get("claim") or "").strip()) and bool(item.get("evidence"))


def check(rec: dict, case_file: dict, score: dict) -> list[str]:
    c = criteria(case_file, score)
    choice, problems = rec["recommendation"], []
    if choice not in c["allowed"]:
        why = "; ".join(x["why"] for x in c["must_escalate_because"] or c["cannot_close_because"])
        problems.append(f"criteria: '{choice}' is not allowed here, use {' or '.join(c['allowed'])}"
                        + (f" ({why})" if why else " (no escalation condition is met)"))
    if choice == "ask" and not _filled(rec.get("question")):
        problems.append("criteria: 'ask' needs one specific question, with evidence")
    if choice == "close" and not _filled(rec.get("normal_explanation")):
        problems.append("criteria: 'close' needs a normal explanation shown in the file, with evidence")
    return problems
