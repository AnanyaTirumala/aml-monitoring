"""Step 6: evidence check. Plain code, no AI.

For every claim an agent makes, the code checks:
  - each cited ID exists in the case file
  - each number in the claim appears in the items it cites
    (allowing for formats such as 95% versus 0.95, and 48,000 versus 48000).
    IDs, rule names and account numbers are not amounts: they only have to
    exist in the case file
  - a payee is not called new, or known, when the payee fact says the opposite
  - the text does not state that the customer is guilty
  - no claim cites more IDs than allowed
  - the recommendation follows the criteria in policy.py
Claims that fail are listed as problems and sent back to the agent once.
"""
from __future__ import annotations

import json
import re

from . import config, policy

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
