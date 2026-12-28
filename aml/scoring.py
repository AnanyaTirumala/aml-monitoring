"""Step 4: risk score. Fixed, versioned rules, no AI.

The score reads only the facts the case builder calculated, never the LLM's
text, so the same case always gets the same score, even if an agent fails.
Stronger patterns get more points: more payments, or larger amounts.
"""
from __future__ import annotations

from . import config

SCORE_VERSION = "score-v4"


def flat(test, points):
    """Fixed points when the test is true."""
    return lambda f: points if test(f["value"]) else 0


def graded(base, step, start, most):
    """`base` points when the pattern is present, plus `step` for every payment above `start`, up to `most`."""
    return lambda f: min(base + step * max(0, f["value"] - start), most) if f["value"] else 0


def by_amount(levels):
    """Points from the largest payment in the pattern: the last level reached counts."""
    return lambda f: max(pts for floor, pts in levels if f.get("largest", 0) >= floor) if f["value"] else 0


def network():
    return graded(50, 2, 4, 65)


# (fact key, points for the fact, reason shown to people)
# The grading of R3 to R7 follows how often each strength was really laundering on
# 2 Dec 2022 - 28 Feb 2023. It was checked on 1 Mar - 23 Aug 2023 (see README section 7).
RULES = [
    ("share_sent_on", flat(lambda v: v >= 0.9, 30), "At least 90% of received money was sent on"),
    ("account_age_days", flat(lambda v: v < 90, 15), "Account is less than 90 days old"),
    ("received_vs_expected", flat(lambda v: v >= 10, 20), "Money received is at least 10 times expected monthly activity"),
    ("high_risk_sent", flat(lambda v: v > 0, 15), "Money was sent to a high-risk location"),
    ("reported_case_links", flat(lambda v: v > 0, 20), "Linked to an account in a reported past case"),
    ("near_identical_payments", graded(20, 15, 4, 65), "Near-identical payments from different senders (rule R3)"),
    ("repeated_cash_deposits", graded(15, 15, 4, 60), "Repeated cash deposits (rule R4)"),
    ("repeated_cash_withdrawals", graded(8, 3, 5, 20), "Repeated cash withdrawals (rule R5)"),   # kept low on purpose
    ("chain", network(), "Money passed through a chain of accounts (rule R8)"),
    ("shared_payees", network(), "Two accounts paid the same new accounts (rule R9)"),
    ("same_start_and_end", network(), "Money reached one account through several others (rule R10)"),
    ("layered_fan_out", network(), "Payees split the money onward (rule R11)"),
    ("fan_in", network(), "Several established accounts paid in for the first time (rule R12)"),
    ("layered_fan_in", network(), "Money gathered through several accounts (rule R13)"),
    ("gather_scatter", network(), "Money gathered, then sent to new payees (rule R14)"),
    ("deposit_sent_on", by_amount([(0, 20), (2_000, 30), (4_000, 40), (6_000, 50)]),
     "Cash deposit sent on to a new payee (rule R7)"),
    ("new_countries", graded(8, 12, 4, 45), "Paid several new countries (rule R6)"),
    ("watchlist_matches", flat(lambda v: v > 0, 30), "Linked account is on the watchlist"),
]


# Worded so that it cannot be read as a fact about the account.
UNKNOWN = {"account_age_days": "Account age: unknown (no customer profile)",
           "received_vs_expected": "Expected monthly activity: unknown (no customer profile)"}


def score_case(case_file: dict) -> dict:
    facts = {f["key"]: f for f in case_file["facts"]}
    total, from_watchlist, reasons, not_scored = 0, 0, [], []
    for key, points_for, reason in RULES:
        f = facts.get(key)
        if f is None:
            if key in ("account_age_days", "received_vs_expected"):
                not_scored.append(UNKNOWN[key])
            continue
        if key == "share_sent_on" and "deposit_sent_on" in facts:
            continue                # R7 already counts that the money was sent on
        points = points_for(f)
        if points:
            total += points
            if key == "watchlist_matches":
                from_watchlist = points
            reasons.append({"key": key, "points": points, "reason": reason, "fact": f["id"]})
    own = min(total - from_watchlist, 100)      # used to propose accounts for the watchlist
    total = min(total, 100)
    band = "High" if total >= config.SCORE_HIGH else "Medium" if total >= config.SCORE_MEDIUM else "Low"
    return {"score": total, "score_without_watchlist": own, "band": band, "reasons": reasons, "not_scored": not_scored, "version": SCORE_VERSION}
