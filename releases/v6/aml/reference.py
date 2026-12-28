"""Input: the tables SAML-D does not contain, which you supply as CSV files.

  customer_profiles.csv  who owns each account and what activity is expected
  past_cases.csv         earlier investigations and their outcomes
  watchlist.csv          accounts on a (made-up) watchlist
  country_risk.csv       which bank locations count as high risk

Each file replaces its table completely when loaded, except that accounts
people confirmed for the dynamic watchlist are kept. A missing file leaves the
table as it is. If no country risk file exists, the four locations that the
SAML-D authors describe as high risk are used.
"""
from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

from . import audit, watchlist

TABLES = {
    "customer_profiles": ["account", "customer_type", "occupation", "opened_on", "expected_monthly", "risk_rating", "notes"],
    "past_cases": ["case_ref", "account", "year", "outcome", "summary"],
    "watchlist": ["account", "name", "list_name", "reason"],
    "country_risk": ["location", "risk", "source"],
}

# The SAML-D dataset description names these as its high-risk locations.
# Check the exact spelling in your copy with: python -m aml.cli locations
DEFAULT_COUNTRY_RISK = [
    (loc, "high", "SAML-D dataset description") for loc in ("Mexico", "Turkey", "Morocco", "UAE")
]


def load_reference(conn: sqlite3.Connection, ref_dir: str | Path, progress=print) -> dict[str, int]:
    ref_dir = Path(ref_dir)
    loaded: dict[str, int] = {}
    for table, cols in TABLES.items():
        path = ref_dir / f"{table}.csv"
        if not path.exists():
            continue
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            missing = [c for c in cols[:2] if c not in (reader.fieldnames or [])]
            if missing:
                raise ValueError(f"{path.name} is missing columns {missing}; expected {cols}")
            rows = [tuple((r.get(c) or "").strip() or None for c in cols) for r in reader]
        if table == "watchlist":
            conn.execute("DELETE FROM watchlist WHERE list_name IS NOT ?", (watchlist.LIST_NAME,))
        else:
            conn.execute(f"DELETE FROM {table}")
        verb = "INSERT OR IGNORE" if table == "watchlist" else "INSERT"
        conn.executemany(f"{verb} INTO {table}({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", rows)
        loaded[table] = len(rows)
        progress(f"  {table}: {len(rows)} rows from {path.name}")
    if conn.execute("SELECT COUNT(*) FROM country_risk").fetchone()[0] == 0:
        conn.executemany("INSERT INTO country_risk VALUES (?,?,?)", DEFAULT_COUNTRY_RISK)
        loaded["country_risk"] = len(DEFAULT_COUNTRY_RISK)
        progress("  country_risk: using SAML-D's four high-risk locations (no country_risk.csv found)")
    audit.log(conn, "system", "reference_loaded", detail={"dir": str(ref_dir), "rows": loaded})
    conn.commit()
    return loaded
