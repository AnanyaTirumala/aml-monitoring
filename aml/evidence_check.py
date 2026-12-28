"""Step 6: evidence check. Plain code, no AI.

For every claim an agent makes, the code checks:
  - each cited ID exists in the case file
  - each number in the claim appears in the items it cites
    (allowing for formats such as 95% versus 0.95, and 48,000 versus 48000).
    IDs, rule names and account numbers are not amounts: they only have to
    exist in the case file
  - a payee is not called new, or known, when the payee fact says the opposite
  - the meaning fits the facts: account age, expected activity and direction of
    money are not stated when they are unknown or the opposite (`meaning_problems`)
  - the text does not state that the customer is guilty
  - no claim cites more IDs than allowed
  - the recommendation follows the criteria in policy.py
Claims that fail are listed as problems and sent back to the agent once.
"""
from __future__ import annotations

import json
import re

from . import config, policy, privacy

NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
GUILT = re.compile(r"\b(guilty|criminal|is laundering|has laundered|committed (?:a )?crime|fraudster)\b", re.I)
ALWAYS_ALLOWED = {0.0, 1.0, 2.0}
# IDs as the code writes them: A000123, T00000123, F5, R9, C00123, G-C00123, P-..., W-...
ID = re.compile(r"\b(?:A\d{6}|T\d+|F\d{1,2}|R\d{1,2}|(?:G-)?C\d{5}|[PW]-\w+)\b")
ACCOUNT = re.compile(r"(?<![\d.,])\d{6,}(?![\d]|[.,]\d)")
PAID = r"(?:paid|used|sent (?:money )?to)"
SAYS_NEW = re.compile(
    r"\bnew (?:payee|recipient|beneficiar)"
    rf"|\b(?:not|never|n't)(?: \w+){{0,2}} {PAID}\b(?: \w+){{0,3}} (?:before|previously)\b"
    rf"|\b(?:not|never|n't) (?:been )?(?:previously )?{PAID}\b"
    r"|\bnot previously paid\b|\bno (?:prior|previous|earlier) payments?\b"
    r"|\bfirst (?:such |ever )?(?:time|transaction|payment)\b[^.]*\b(?:payee|recipient|sent|paid)\b", re.I)
SAYS_KNOWN = re.compile(
    rf"\b(?:already|previously) {PAID}\b|\b{PAID}\b(?: \w+){{0,3}} before\b(?! (?:the|this|sending|it)\b)"
    r"|\b(?:known|existing|regular|established) (?:payee|recipient|beneficiar)", re.I)
NEGATED = re.compile(r"\b(?:no|not|never|none|neither|nor|without|0 of)\b|n't\b", re.I)


def evidence_index(case_file: dict, score: dict | None = None) -> dict[str, str]:
    idx: dict[str, str] = {}
    for t in case_file["transactions"]:
        idx[t["id"]] = json.dumps(t)
    for f in case_file["facts"]:
        idx[f["id"]] = json.dumps({k: f[k] for k in ("name", "value", "display")})
    for a in case_file["alerts"]:
        idx[a["id"]] = json.dumps({k: a[k] for k in ("rule", "ts", "reason")})
    if case_file.get("profile"):
        idx[case_file["profile"]["id"]] = json.dumps(case_file["profile"])
    for p in case_file["past_cases"]:
        idx[p["id"]] = json.dumps(p)
    for w in case_file["watchlist"]:
        idx[w["id"]] = json.dumps(w)
    g = case_file["graph"]
    idx[g["id"]] = json.dumps({"accounts": len(g["nodes"]), "links": len(g["edges"]),
                               "nodes": g["nodes"], "edges": g["edges"]})
    if score is not None:
        idx["SCORE"] = json.dumps({"score": score["score"], "band": score["band"],
                                   "points": [r["points"] for r in score["reasons"]]})
    return idx


def _numbers(text: str) -> list[float]:
    out = []
    for m in NUM.findall(text):
        try:
            out.append(float(m.replace(",", "")))
        except ValueError:
            pass
    return out


def known_ids(case_file: dict) -> tuple[set[str], set[str]]:
    """IDs and rule names, and account numbers, that a claim may mention."""
    ids = {case_file["case_id"]} | {a["rule"] for a in case_file["alerts"]}
    accounts = {case_file["account"]} | {n["account"] for n in case_file["graph"]["nodes"]}
    texts = [t["counterparty"] for t in case_file["transactions"]] + [a["reason"] for a in case_file["alerts"]]
    for t in texts:
        accounts.update(ACCOUNT.findall(t))
    return ids, accounts


RECENT = re.compile(r"\b(?:30|thirty)[- ]days?\b|\brecent(?:ly)?\b", re.I)
UNKNOWN = re.compile(r"\b(?:unknown|not (?:known|available|recorded|provided|given)|unavailable|missing|lacks?|lacking|"
                     r"without|absence|no (?:customer )?(?:profile|information|data|record)|cannot|can't|unclear|"
                     r"if|whether|what|should|obtain|verify|confirm)\b", re.I)
STATES_AGE = re.compile(r"\baccount\b[^.;]{0,40}\b(?:(?:less|more|under|over|only|just)(?: than)? )?\d+ (?:days?|weeks?|months?|years?) old\b"
                        r"|\baccount age (?:is|was|of) \W*\d|\b(?:newly|recently)[- ](?:opened|created) account"
                        r"|\baccount (?:is|was) (?:new\b|(?:newly|recently) (?:opened|created))", re.I)
STATES_PROFILE = re.compile(r"\b(?:customer|account)(?:'s|’s)? (?:occupation|declared income|risk rating|expected (?:monthly )?activity)\b"
                            r"|\b(?:in)?consistent with (?:the |their |its )?(?:customer(?:'s|’s)? )?(?:customer )?(?:profile|expected (?:monthly )?activity)"
                            r"|\b(?:above|below|exceeds?|times) (?:the |their |its )?expected (?:monthly )?activity", re.I)
_OUT = r"(?:sent|transferred|forwarded|passed|paid|moved)"
MONEY_OUT = re.compile(rf"\b(?:the|this) (?:account|customer)(?: has| had| also| then| quickly)* {_OUT}\b(?! (?:to|into) (?:the|this) account)"
                       rf"|\b(?:money|funds) (?:was|were|is|are) (?:\w+ )?{_OUT} (?:on|out|onwards?)\b", re.I)
MONEY_IN = re.compile(r"\b(?:the|this) (?:account|customer)(?: has| had| also)* received\b"
                      r"|\b(?:money|funds) (?:was|were) received (?:by|into) (?:the|this) (?:account|customer)", re.I)
ALL_SENT_ON = re.compile(rf"\b(?:all|most|nearly all|almost all)(?: of)?(?: the| its)? (?:received (?:money|funds)|(?:money|funds)(?: it)? receive[sd]?)\b[^.;]{{0,30}}\b{_OUT}\b"
                         r"|\bnot retain(?:ing|ed)? any of the (?:money|funds)", re.I)
SENTENCE = re.compile(r"(?<=[.;?!])\s+")


def meaning_problems(text: str, cited: list, case_file: dict) -> list[str]:
    """Fixed rules for statements the facts contradict or cannot support.

    Only clear statements are flagged. A sentence that says something is unknown,
    asks a question or is negative is left alone, and so is one that cites a real
    payment in that direction outside the alert.
    """
    facts = {f["key"]: f for f in case_file["facts"]}
    value = lambda key: facts[key]["value"] if key in facts else None
    direction = {t["id"]: t["direction"] for t in case_file["transactions"]}
    cited_directions = {direction.get(c) for c in cited}
    found = []
    for s in SENTENCE.split(text):
        age = STATES_AGE.search(s)
        # "less than 90 days old, and no profile is available" still states an age, so only look before it
        if age and value("account_age_days") is None and not re.search(
                r"\b(?:if|whether|unknown|unclear|cannot|can't|no evidence|not known|not scored)\b", s[:age.start()] + age.group(), re.I):
            found.append("states the account's age, which is unknown (no customer profile)")
        if not UNKNOWN.search(s):
            if not case_file.get("profile") and STATES_PROFILE.search(s):
                found.append("compares with a customer profile or expected activity, but there is no customer profile")
        # this one is checked in negative sentences too: "is not keeping any money, as all received money is sent on"
        all_sent = ALL_SENT_ON.search(s) and not re.search(r"\bnot (?:all|most)\b", s, re.I)
        if NEGATED.search(s) and not all_sent:
            continue
        if value("money_received") == 0 and all_sent:
            found.append(f"says received money was sent on, but {facts['money_received']['id']} shows none was received")
        elif value("money_received") and (value("share_sent_on") or 0) < 0.5 and all_sent:
            found.append(f"says most received money was sent on, but {facts['share_sent_on']['id']} shows "
                         f"{facts['share_sent_on']['display']}")
        elif value("money_sent_on") == 0 and MONEY_OUT.search(s) and "out" not in cited_directions:
            found.append(f"says the account sent money, but {facts['money_sent_on']['id']} shows 0.00 sent "
                         "and no outgoing payment is cited")
        if value("money_received") == 0 and MONEY_IN.search(s) and not cited_directions & {"in", "self"}:
            found.append(f"says the account received money, but {facts['money_received']['id']} shows 0.00 received "
                         "and no incoming payment is cited")
    return list(dict.fromkeys(found))


def payee_problem(text: str, case_file: dict) -> str | None:
    """Catch the two flat contradictions of the payee fact. Mixed cases (some
    payees new, some known) are left to the reader, as the text may mean either."""
    fact = next((f for f in case_file["facts"] if f["key"] == "new_payees"), None)
    payees = {t["counterparty"] for t in case_file["transactions"] if t["in_alert"] and t["direction"] == "out"}
    if not fact or not payees:
        return None
    for s in re.split(r"(?<=[.;?!])\s+", text):
        if re.search(r"\bcountr(?:y|ies)\b", s, re.I):      # "countries never paid before" is rule R6
            continue
        if RECENT.search(s):                                  # "not paid in the last 30 days" is not "new"
            recent = next((f for f in case_file["facts"] if f["key"] == "payees_not_recent"), None)
            if recent and recent["value"] == 0 and SAYS_NEW.search(s):
                return f"says a payee was not paid recently, but {recent['id']} shows: {recent['display']}"
            continue
        if fact["value"] == 0 and SAYS_NEW.search(s) \
                and not re.search(r"\b(?:not|no|none|0)\b[^.]{0,25}\b(?:new|first)\b", s, re.I):
            return f"says a payee is new, but {fact['id']} shows: {fact['display']}"
        if fact["value"] == len(payees) and SAYS_KNOWN.search(s) and not NEGATED.search(s):
            return f"says a payee was paid before, but {fact['id']} shows: {fact['display']}"
    return None


def _allowed(texts: list[str]) -> set[float]:
    vals: set[float] = set(ALWAYS_ALLOWED)
    for t in texts:
        for v in _numbers(t):
            vals.update({v, round(v), round(v, 1), round(v, 2), round(v * 100, 1), round(v * 100), v / 100})
    return vals


def _matches(x: float, allowed: set[float]) -> bool:
    return any(abs(x - a) <= max(0.01, 0.005 * abs(a)) for a in allowed)


def check_text(text: str, cited: list, idx: dict[str, str], label: str, case_file: dict | None = None) -> list[str]:
    problems = []
    ids, accounts = known_ids(case_file) if case_file else (set(), set())
    unlisted = [i for i in dict.fromkeys(ID.findall(text)) if case_file and i not in idx and i not in ids]
    if unlisted:
        problems.append(f"{label}: mentions IDs that are not in the case file: {unlisted}")
    amounts_text = ACCOUNT.sub(lambda m: " " if m.group() in accounts else m.group(), ID.sub(" ", text))
    unknown = [c for c in cited if c not in idx]
    if unknown:
        problems.append(f"{label}: cites IDs that are not in the case file: {unknown}")
    known = [idx[c] for c in cited if c in idx]
    limit = config.MAX_IDS_SUMMARY if label == "summary" else config.MAX_IDS_PER_CLAIM
    if len(cited) > limit:
        problems.append(f"{label}: cites {len(cited)} IDs, the limit is {limit}. Keep the most important ones")
    if not cited:
        problems.append(f"{label}: cites no evidence")
    allowed = _allowed(known)
    wrong = [n for n in _numbers(amounts_text) if not _matches(n, allowed)]
    if wrong and known:
        hints = []
        for n in wrong:
            found = [k for k, v in idx.items() if k[0] in "FA" and k not in cited and _matches(n, _allowed([v]))]
            if found:
                hints.append(f"{n} is in {' and '.join(found[:2])}")
        problems.append(f"{label}: numbers {wrong} do not appear in the cited evidence {cited}"
                        + (f" ({'; '.join(hints)}: cite it if that is what you mean)" if hints else ""))
    if case_file and (p := payee_problem(text, case_file)):
        problems.append(f"{label}: {p}")
    if case_file:
        problems += [f"{label}: {p}" for p in meaning_problems(text, cited, case_file)]
        if privacy.CODE.search(text):          # codes for accounts in the file were already translated back
            problems.append(f"{label}: mentions an account code that is not in the case file")
    if GUILT.search(text):
        problems.append(f"{label}: states or implies guilt; describe the pattern instead")
    return problems


def check_findings(findings: dict, case_file: dict) -> list[str]:
    idx = evidence_index(case_file)
    problems = []
    for section in ("for_suspicion", "against_suspicion"):
        for i, c in enumerate(findings.get(section, []), start=1):
            problems += check_text(c["claim"], [str(e) for e in c["evidence"]], idx, f"{section} #{i} '{c['claim'][:60]}'", case_file)
    return problems


def check_recommendation(rec: dict, case_file: dict, score: dict) -> list[str]:
    idx = evidence_index(case_file, score)
    problems = []
    for section in ("reasons_for", "reasons_against"):
        for i, c in enumerate(rec.get(section, []), start=1):
            problems += check_text(c["claim"], [str(e) for e in c["evidence"]], idx, f"{section} #{i} '{c['claim'][:60]}'", case_file)
    for key in ("question", "normal_explanation"):
        if rec.get(key):
            problems += check_text(rec[key]["claim"], [str(e) for e in rec[key]["evidence"]], idx, key, case_file)
    problems += policy.check(rec, case_file, score)
    problems += check_text(rec["summary"], [str(e) for e in rec["summary_evidence"]], idx, "summary", case_file)
    if re.search(r"\b(report (?:has been|was|will be) filed|we (?:have )?filed)\b", rec["summary"], re.I):
        problems.append("summary: says a report is filed; only a person can file one, outside this system")
    return problems
