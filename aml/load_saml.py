"""Input: read SAML-D.csv into SQLite.

What happens:
  1. Read the header row and match it to the fields we need. Names are matched
     loosely (case, spaces and underscores ignored), because the exact SAML-D
     column names vary between versions.
  2. Join Date and Time into one sortable timestamp.
  3. Give every row an ID: T + its row number, e.g. T00000042.
  4. Write transactions to `transactions`, and the answer columns
     (Is_laundering, Laundering_type) to the separate `labels` table, so no
     later step can read them by accident.
  5. Build indexes on sender, receiver and time once loading is finished.
"""
from __future__ import annotations

import csv
import re
import sqlite3
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from . import audit, db

ALIASES = {
    "time": ["time"],
    "date": ["date"],
    "sender": ["senderaccount", "sender", "fromaccount"],
    "receiver": ["receiveraccount", "receiver", "toaccount"],
    "amount": ["amount"],
    "payment_currency": ["paymentcurrency"],
    "received_currency": ["receivedcurrency", "receivingcurrency"],
    "sender_location": ["senderbanklocation", "senderlocation"],
    "receiver_location": ["receiverbanklocation", "receiverlocation"],
    "payment_type": ["paymenttype", "paymentformat"],
    "is_laundering": ["islaundering", "issuspicious"],
    "laundering_type": ["launderingtype", "typology", "type"],
}
REQUIRED = ["time", "date", "sender", "receiver", "amount"]
DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d", "%d-%m-%Y")


def _norm(h: str) -> str:
    return re.sub(r"[^a-z]", "", h.lower())


def map_headers(headers: list[str]) -> dict[str, int]:
    normed = {_norm(h): i for i, h in enumerate(headers)}
    mapping: dict[str, int] = {}
    for field, names in ALIASES.items():
        for n in names:
            if n in normed:
                mapping[field] = normed[n]
                break
    missing = [f for f in REQUIRED if f not in mapping]
    if missing:
        raise ValueError(f"Missing columns {missing}. Columns found in the file: {headers}")
    return mapping


@lru_cache(maxsize=100_000)
def _parse_date(date_s: str) -> str:
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(date_s, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"Unrecognised date: {date_s!r}")


@lru_cache(maxsize=100_000)
def _parse_time(time_s: str) -> str:
    if time_s.count(":") == 1:
        time_s += ":00"
    return datetime.strptime(time_s, "%H:%M:%S").time().isoformat()


def parse_ts(date_s: str, time_s: str) -> str:
    return f"{_parse_date(date_s.strip())} {_parse_time(time_s.strip())}"


def describe(csv_path: str | Path, rows: int = 3) -> dict:
    """Show the header and first rows, and how each column will be used."""
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        headers = next(reader)
        sample = [next(reader) for _ in range(rows)]
    mapping = map_headers(headers)
    used = {headers[i]: field for field, i in mapping.items()}
    return {"headers": headers, "mapping": used, "unused": [h for h in headers if h not in used], "sample": sample}


def load_saml(conn: sqlite3.Connection, csv_path: str | Path, limit: int | None = None,
              date_from: str | None = None, date_to: str | None = None,
              replace: bool = False, batch: int = 50_000, progress=print) -> int:
    if db.count(conn, "transactions") and not replace:
        raise RuntimeError("Transactions are already loaded. Use --replace to load again, or use a new database file.")
    if replace:
        if db.count(conn, "alerts"):
            raise RuntimeError("Alerts already exist for the old data. Start a new database file instead (set AML_DB).")
        conn.execute("DELETE FROM transactions")
        conn.execute("DELETE FROM labels")

    conn.execute("PRAGMA synchronous=OFF")
    db.drop_txn_indexes(conn)
    txn_rows, label_rows, loaded, skipped = [], [], 0, 0

    def flush():
        conn.executemany("INSERT INTO transactions VALUES (?,?,?,?,?,?,?,?,?,?)", txn_rows)
        if label_rows:
            conn.executemany("INSERT INTO labels VALUES (?,?,?)", label_rows)
        conn.commit()
        txn_rows.clear()
        label_rows.clear()

    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        m = map_headers(next(reader))
        get = lambda row, k: row[m[k]].strip() if k in m and m[k] < len(row) else None
        for n, row in enumerate(reader, start=1):
            if not row:
                continue
            try:
                ts = parse_ts(get(row, "date"), get(row, "time"))
                amount = float(get(row, "amount"))
            except (ValueError, TypeError):
                skipped += 1
                continue
            if (date_from and ts < date_from) or (date_to and ts > date_to + " 23:59:59"):
                continue
            txn_id = f"T{n:08d}"
            txn_rows.append((txn_id, ts, get(row, "sender"), get(row, "receiver"), amount,
                             get(row, "payment_currency"), get(row, "received_currency"),
                             get(row, "sender_location"), get(row, "receiver_location"),
                             get(row, "payment_type")))
            if "is_laundering" in m:
                raw = get(row, "is_laundering")
                label_rows.append((txn_id, int(float(raw)) if raw not in (None, "") else None,
                                   get(row, "laundering_type")))
            loaded += 1
            if len(txn_rows) >= batch:
                flush()
                progress(f"  {loaded:,} rows loaded")
            if limit and loaded >= limit:
                break
    flush()
    progress("  building indexes on sender, receiver and time")
    db.create_txn_indexes(conn)
    conn.execute("PRAGMA synchronous=FULL")
    audit.log(conn, "system", "transactions_loaded",
              detail={"file": str(csv_path), "rows": loaded, "skipped_bad_rows": skipped})
    conn.commit()
    return loaded
