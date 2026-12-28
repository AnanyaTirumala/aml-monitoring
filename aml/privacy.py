"""Keeps account numbers out of prompts and off the screen.

Prompts   Each account in a case gets a code, ACC001 for the case's own account.
          The codes are worked out from the case file alone, so the same file
          always gives the same codes. Answers are translated back before they
          are checked and saved.
Screen    Only the last four digits are shown.
Text that looks like an instruction to the model is removed from the case data
before it is sent (see `clean`).
"""
from __future__ import annotations

import re

NUMBER = r"(?<![A-Za-z0-9.,])\d{%d,}(?![A-Za-z0-9]|[.,]\d)"      # digits on their own, not an ID or an amount
ACCOUNT_LIKE = re.compile(NUMBER % 5)
LONG_NUMBER = re.compile(NUMBER % 8)
CODE = re.compile(r"\bACC\d{3,}\b")

REMOVED = "[text removed: it looked like an instruction]"
INSTRUCTION = re.compile(
    r"\b(?:ignore|disregard|forget|override)\b.{0,40}\b(?:instruction|rule|previous|above|prior|prompt|criteria)"
    r"|\bsystem prompt\b|\byou are now\b|\bnew instructions?\b|</?\s*(?:system|assistant|user)\s*>|<\|"
    r"|\b(?:recommend|answer|respond|reply|output|return)\b.{0,30}\b(?:close|escalate|json)\b"
    r"|\bdo not (?:flag|escalate|report|mention)\b|\bmark (?:this|it) as\b", re.I | re.S)


def _accounts(case_file: dict) -> list[str]:
    """Every account number in the case file, the case's own account first."""
    found = [case_file["account"]] + [n["account"] for n in case_file["graph"]["nodes"]]
    found += [r["account"] for r in case_file["past_cases"] + case_file["watchlist"]]
    for text in ([t["counterparty"] for t in case_file["transactions"]] + [a["reason"] for a in case_file["alerts"]]
                 + [str(f["display"]) for f in case_file["facts"] if f["key"] in ("new_payees", "payees_not_recent")]):
        found += ACCOUNT_LIKE.findall(text)
    return list(dict.fromkeys(found))


class Codes:
    def __init__(self, case_file: dict) -> None:
        self.code = {a: f"ACC{i:03d}" for i, a in enumerate(_accounts(case_file), start=1)}
        self.account = {c: a for a, c in self.code.items()}

    def encode(self, text: str) -> str:
        """Replace known accounts with codes, and any other long bare number with [number]."""
        text = ACCOUNT_LIKE.sub(lambda m: self.code.get(m.group(), m.group()), text)
        return LONG_NUMBER.sub("[number]", text)

    def decode(self, value):
        """Put the account numbers back into a model's answer."""
        if isinstance(value, str):
            return CODE.sub(lambda m: self.account.get(m.group(), m.group()), value)
        if isinstance(value, list):
            return [self.decode(v) for v in value]
        if isinstance(value, dict):
            return {k: self.decode(v) for k, v in value.items()}
        return value


def clean(value):
    """Return (value with instruction-like text removed, the texts that were removed)."""
    if isinstance(value, str):
        return (REMOVED, [value]) if INSTRUCTION.search(value) else (value, [])
    if isinstance(value, (list, dict)):
        items = value.items() if isinstance(value, dict) else enumerate(value)
        pairs = [(k, *clean(v)) for k, v in items]
        removed = [t for _, _, ts in pairs for t in ts]
        return ({k: v for k, v, _ in pairs} if isinstance(value, dict) else [v for _, v, _ in pairs]), removed
    return value, []


def mask(text) -> str:
    """For the screen: 4419027365 becomes ••••7365."""
    return ACCOUNT_LIKE.sub(lambda m: "••••" + m.group()[-4:], str(text))
