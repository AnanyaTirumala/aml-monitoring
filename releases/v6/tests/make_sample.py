"""Make a small, MADE-UP file in SAML-D's format, for tests and a quick demo.

It is not SAML-D. It contains:
  - a suspected mule account (4419027365): 6 senders pay in 48,000, then
    45,600 leaves within about 2 hours to 3 new payees, one in the UAE and
    one linked to a reported past case
  - a normal look-alike, a cafe (2208815530): 8 customers pay in 24,000 and
    22,000 goes to two long-standing suppliers
  - background activity between 40 other accounts
Run:  python tests/make_sample.py [output folder]   (default data/sample)
"""
from __future__ import annotations

import csv
import random
import sys
from pathlib import Path

HEADER = ["Time", "Date", "Sender_account", "Receiver_account", "Amount", "Payment_currency",
          "Received_currency", "Sender_bank_location", "Receiver_bank_location", "Payment_type",
          "Is_laundering", "Laundering_type"]

MULE, CAFE = "4419027365", "2208815530"
MULE_SENDERS = ["1180034571", "1180034582", "1180034593", "1180034604", "1180034615", "1180034626"]
SIDE_ACCOUNT = "9930012874"
PAYEES = [("7781120456", 20000.00, "11:40:12", "Cross-border", "UAE", "UAE Dirham"),
          ("6630918842", 15600.00, "11:52:40", "ACH", "UK", "UK pounds"),
          ("5512873390", 10000.00, "12:10:05", "ACH", "UK", "UK pounds")]
SUPPLIERS = ["3301457789", "3301457790"]


def row(time, date, s, r, amt, label, kind, ptype="ACH", s_loc="UK", r_loc="UK", cur="UK pounds", rcur="UK pounds"):
    return [time, date, s, r, f"{amt:.2f}", cur, rcur, s_loc, r_loc, ptype, label, kind]


def generate(out_dir: str | Path = "data/sample", seed: int = 42) -> Path:
    rnd = random.Random(seed)
    out = Path(out_dir)
    (out / "reference").mkdir(parents=True, exist_ok=True)
    rows = []

    # mule: earlier, 4 of the senders paid another new account (shows up 2 hops away)
    for i, s in enumerate(MULE_SENDERS[:4]):
        rows.append(row(f"14:{10 + i:02d}:00", "2023-03-10", s, SIDE_ACCOUNT, 3000.00 + 50 * i, 1, "Sample_Mule"))
    # mule: money in
    for i, (s, amt) in enumerate(zip(MULE_SENDERS, [7950, 8100, 8000, 7900, 8050, 8000])):
        rows.append(row(f"10:{2 + 2 * i:02d}:30", "2023-03-14", s, MULE, float(amt), 1, "Sample_Mule"))
    # mule: money out
    for payee, amt, t, ptype, loc, rcur in PAYEES:
        rows.append(row(t, "2023-03-14", MULE, payee, amt, 1, "Sample_Mule", ptype, "UK", loc, "UK pounds", rcur))

    # cafe: long-standing suppliers paid before
    for d in ("2023-03-06", "2023-03-08"):
        rows.append(row("16:00:00", d, CAFE, SUPPLIERS[0], 9000.00, 0, "Sample_Normal"))
        rows.append(row("16:30:00", d, CAFE, SUPPLIERS[1], 7000.00, 0, "Sample_Normal"))
    # cafe: busy day in, suppliers out
    # (varied amounts: identical ones would look like structuring to rule R3)
    for i, amt in enumerate([1800, 4100, 2500, 3600, 2200, 3900, 2700, 3200]):
        rows.append(row(f"{9 + i:02d}:15:00", "2023-03-12", f"55{i:08d}", CAFE, float(amt), 0, "Sample_Normal"))
    rows.append(row("17:20:00", "2023-03-12", CAFE, SUPPLIERS[0], 12000.00, 0, "Sample_Normal"))
    rows.append(row("17:45:00", "2023-03-12", CAFE, SUPPLIERS[1], 10000.00, 0, "Sample_Normal"))

    # background
    accounts = [f"60{i:08d}" for i in range(40)]
    for _ in range(260):
        s, r = rnd.sample(accounts, 2)
        day = f"2023-03-{rnd.randint(5, 15):02d}"
        t = f"{rnd.randint(7, 21):02d}:{rnd.randint(0, 59):02d}:{rnd.randint(0, 59):02d}"
        rows.append(row(t, day, s, r, round(rnd.uniform(20, 1500), 2), 0, "Sample_Normal",
                        rnd.choice(["ACH", "Debit card", "Credit card", "Cheque"])))

    rnd.shuffle(rows)                       # the loader must not rely on file order
    csv_path = out / "SAML-D-sample.csv"
    with open(csv_path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        w.writerows(rows)

    ref = out / "reference"
    with open(ref / "customer_profiles.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["account", "customer_type", "occupation", "opened_on", "expected_monthly", "risk_rating", "notes"])
        w.writerow([MULE, "individual", "student", "2023-02-21", "800", "low", "MADE-UP sample profile"])
        w.writerow([CAFE, "business", "cafe", "2019-05-01", "50000", "low", "MADE-UP sample profile"])
    with open(ref / "past_cases.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["case_ref", "account", "year", "outcome", "summary"])
        w.writerow(["C-0193", "7781120456", "2022", "reported", "MADE-UP: received funds from several new accounts"])
    with open(ref / "watchlist.csv", "w", newline="") as f:
        csv.writer(f).writerow(["account", "name", "list_name", "reason"])
    return csv_path


if __name__ == "__main__":
    p = generate(sys.argv[1] if len(sys.argv) > 1 else "data/sample")
    print("Wrote", p, "and", p.parent / "reference")
