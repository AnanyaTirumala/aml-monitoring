"""All settings in one place.

Every value can be overridden with an environment variable, so the same code
runs on your laptop and on the NSCC server without edits.
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION = "v7"             # saved with every agent call, together with a hash of the code

# ---------------------------------------------------------------- storage
DATA_DIR = Path(os.environ.get("AML_DATA_DIR", ROOT / "data"))
DB_PATH = Path(os.environ.get("AML_DB", DATA_DIR / "aml.db"))
REFERENCE_DIR = Path(os.environ.get("AML_REFERENCE_DIR", DATA_DIR / "reference"))
USERS_DB = Path(os.environ.get("AML_USERS_DB", DATA_DIR / "users.db"))      # logins, kept apart from the cases
# Copies of the audit log's latest hash. Point this at a place the people who can edit the database cannot write to.
CHECKPOINT_DIR = Path(os.environ.get("AML_CHECKPOINT_DIR", ROOT / "audit_checkpoints"))
REPORTS_DIR = Path(os.environ.get("AML_REPORTS_DIR", ROOT / "reports"))

# ---------------------------------------------------------------- step 1: rules
# R1: money in and out quickly (possible mule account)
R1 = {
    "window_hours": 24,
    "min_inflow": 20_000.0,   # total received in the window
    "min_senders": 5,         # distinct senders in the window
    "pass_through": 0.90,     # share of received money sent on
}
# R2: large payment to a high-risk country (countries come from the country_risk table)
R2 = {"min_amount": 10_000.0}
# These rules never open a case by themselves. Their alerts are kept, and join a case that another
# rule opened on the same account within CASE_MERGE_DAYS. R2 alone was right in about 1 of 200 cases.
SUPPORTING_RULES = ("R2",)
# R3 to R5 were chosen by comparing candidates with the labels for 7-20 Oct 2022,
# then checked on 4-17 Nov 2022. For an honest result, evaluate on other dates.
# R3: near-identical payments from different senders (possible structuring)
R3 = {"window_days": 7, "min_payments": 4, "min_amount": 2_000.0, "max_amount": 10_000.0,
      "max_spread": 0.05}     # standard deviation of the amounts / their average
# R4: repeated cash deposits (possible smurfing)
R4 = {"window_days": 7, "min_payments": 4, "min_amount": 1_000.0}
# R5: repeated cash withdrawals. Weak signal: about 95% of flagged accounts are normal.
R5 = {"window_days": 7, "min_payments": 5}
# R6 to R11 (network.py) were designed on 2-30 Dec 2022 and checked on 3-31 Mar 2023,
# each with 8 weeks of earlier history. They need history to know which payees are new.
WARMUP_DAYS = 28           # R6 to R11 stay silent for this long after the first loaded payment
NETWORK_KEEP_DAYS = 28     # how long first-ever payments are remembered
R6 = {"window_days": 7, "min_earlier_payments": 10, "min_countries": 3}
R7 = {"window_hours": 72, "max_difference": 0.05}
R8 = {"max_days_between": 3, "min_passed_on": 0.80, "max_passed_on": 0.98, "min_payments": 3}
R9 = {"window_days": 14, "pattern_days": 21, "min_payees": 2, "min_amount": 2_000.0, "max_senders": 60}
R10 = {"window_days": 14, "pattern_days": 21, "min_middle": 2, "max_links": 30}
R11 = {"window_days": 14, "min_passed_on": 0.75, "max_passed_on": 0.98, "min_payees_each": 2, "min_middle": 2}
# R12 to R14 were designed on 2 Dec 2022 - 28 Feb 2023 and checked on 1 Mar - 23 Aug 2023.
# "Established" = the paying account has made other, earlier non-cash payments. Without this
# test about 97% of the accounts flagged are ordinary shops with new customers.
R12 = {"window_days": 10, "min_senders": 4, "min_amount": 2_000.0}
R13 = {"window_days": 14, "min_middle": 2, "min_amount": 2_000.0, "max_links": 30}
R14 = {"window_days": 14, "min_senders": 2, "min_payees": 2, "min_amount": 2_000.0}

# ---------------------------------------------------------------- step 2: case builder
CASE_MERGE_DAYS = 7        # alerts on one account within this many days share a case
HISTORY_DAYS = 30          # account history attached to each case
GRAPH_HOPS = 2             # how far the money-flow graph reaches
GRAPH_MAX_EDGES = 500      # stop growing the graph after this many links
CASE_MAX_TXNS = 200        # transactions stored in a case file
LLM_MAX_TXNS = 120         # transactions sent to the LLM (alert transactions always included)

# ---------------------------------------------------------------- steps 3 and 5: LLM agents
# Any OpenAI-compatible server works: vLLM (default), Ollama, or a hosted API.
LLM_BASE_URL = os.environ.get("AML_LLM_BASE_URL", "http://localhost:8000/v1")
LLM_API_KEY = os.environ.get("AML_LLM_API_KEY", "not-set")
# Case data is only ever sent to these hosts. Change the list here, in the code, so that a change is
# visible in the saved code version. Hosts other than this computer must use https.
# "localhost" can be an SSH tunnel: this list cannot see where a tunnel ends.
APPROVED_MODEL_HOSTS = ("localhost", "127.0.0.1", "::1")
INVESTIGATOR_MODEL = os.environ.get("AML_INVESTIGATOR_MODEL", "Qwen/Qwen3-32B-AWQ")
INVESTIGATOR_BASE_URL = os.environ.get("AML_INVESTIGATOR_BASE_URL", LLM_BASE_URL)
RECOMMENDER_MODEL = os.environ.get("AML_RECOMMENDER_MODEL", INVESTIGATOR_MODEL)
RECOMMENDER_BASE_URL = os.environ.get("AML_RECOMMENDER_BASE_URL", INVESTIGATOR_BASE_URL)
LLM_TIMEOUT = float(os.environ.get("AML_LLM_TIMEOUT", "180"))
LLM_MAX_TOKENS = int(os.environ.get("AML_LLM_MAX_TOKENS", "4000"))
# Qwen3 "thinking" adds long hidden reasoning; off by default for faster, cleaner JSON.
# Set to 0 for servers that reject the extra setting (for example hosted APIs).
LLM_DISABLE_THINKING = os.environ.get("AML_LLM_DISABLE_THINKING", "1") == "1"

MAX_IDS_PER_CLAIM = 8      # keeps answers short enough to finish
MAX_IDS_SUMMARY = 15

# ---------------------------------------------------------------- step 4: score bands
SCORE_HIGH = 70
SCORE_MEDIUM = 40
CLOSE_RECENT_DAYS = 30     # close is allowed only if every payee was also paid this recently before the alert
WATCHLIST_SCORE = 80       # above this, an account is proposed for the dynamic watchlist

# ---------------------------------------------------------------- monitoring: warning limits
MONITOR_LIMITS = {
    "min_cases": 10,              # below this, no warnings: too few cases to judge
    "pass_rate_min": 0.75,        # cases that passed the evidence check
    "json_failures_max": 0.05,    # calls whose answer was not valid JSON
    "manual_max": 0.05,           # cases the agents could not finish
    "seconds_max": 60,            # model seconds per case
    "tokens_max": 25_000,         # tokens per case
    "mix_change_max": 0.20,       # change in the share of close, ask or escalate against the version before
}
# The fixed cases a new prompt or model must pass before `investigate` accepts it (prompt_tests.py).
PROMPT_TEST_MIN_CHECKED = 0.5     # share that must pass the evidence check; every other test must pass in full
