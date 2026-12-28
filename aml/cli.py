"""Command line. Run `python -m aml --help` for the list of commands.

Typical order:
  describe       check the CSV's columns before loading
  load-saml      CSV -> transactions + labels tables
  load-reference profile, past case, watchlist and country risk CSVs -> tables
  locations      list bank locations, to check the country risk spelling
  detect         step 1: rules -> alerts
  build-cases    step 2: alerts -> cases with case files
  watchlist      list, confirm, reject or remove dynamic watchlist accounts
  suggest-cases  help choosing demo accounts (uses labels; for you, not the agents)
  user           add, list or disable logins, or set a password
  check-model    confirm the model server answers
  prompt-test    fixed cases the prompts must pass before investigate will run
  investigate    steps 3-6 for built cases
  kpis           step 8
  evaluate       compare models
  trace          show exactly what an agent was given, and check the hashes
  monitor        agent behaviour by prompt, model and code version
  fairness       error rates by country, payment type and currency
  verify-audit   confirm the audit log has not been edited
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import sys

from . import audit, auth, case_builder, config, db, evaluate, fairness, kpis, llm, load_saml, monitor, pipeline, privacy, prompt_tests, reference, rules, watchlist


def cmd_describe(a):
    info = load_saml.describe(a.csv)
    print("Columns in the file:", info["headers"])
    print("\nHow they will be used:")
    for col, field in info["mapping"].items():
        hidden = "  (hidden from rules and agents)" if field in ("is_laundering", "laundering_type") else ""
        print(f"  {col:28} -> {field}{hidden}")
    if info["unused"]:
        print("\nNot used:", info["unused"])
    print("\nFirst rows:")
    for r in info["sample"]:
        print(" ", r)


def cmd_load_saml(a):
    conn = db.connect()
    n = load_saml.load_saml(conn, a.csv, limit=a.limit, date_from=a.date_from, date_to=a.date_to, replace=a.replace)
    print(f"Loaded {n:,} transactions into {config.DB_PATH}")


def cmd_load_reference(a):
    conn = db.connect()
    reference.load_reference(conn, a.dir or config.REFERENCE_DIR)


def cmd_locations(a):
    conn = db.connect()
    risk = {r[0]: r[1] for r in conn.execute("SELECT location, risk FROM country_risk")}
    print(f"{'location':30} {'transactions':>12}  risk")
    for loc, n in conn.execute("SELECT receiver_location, COUNT(*) FROM transactions GROUP BY 1 ORDER BY 2 DESC"):
        print(f"{str(loc):30} {n:>12,}  {risk.get(loc, '-')}")
    unknown = [l for l in risk if not conn.execute("SELECT 1 FROM transactions WHERE receiver_location=? LIMIT 1", (l,)).fetchone()]
    if unknown:
        print("\nWarning: these country_risk locations never appear in the data (check spelling):", unknown)


def cmd_detect(a):
    conn = db.connect()
    n = rules.run_detection(conn, reset=a.reset, date_from=a.date_from)
    print(f"{n:,} alerts raised")


def cmd_suggest_cases(a):
    conn = db.connect()
    laundering = {r[0] for r in conn.execute("SELECT txn_id FROM labels WHERE is_laundering=1")}
    types = dict(conn.execute("SELECT txn_id, laundering_type FROM labels"))
    print("Uses the hidden labels to help YOU pick demo accounts. The agents never see this.\n")
    out = {"suspicious": [], "normal": []}
    for c in conn.execute("SELECT case_id, account FROM cases ORDER BY case_id"):
        ids, rule_ids = set(), set()
        for al in conn.execute("SELECT rule_id, txn_ids FROM alerts WHERE case_id=?", (c[0],)):
            ids |= set(json.loads(al[1]))
            rule_ids.add(al[0])
        kind = "suspicious" if ids & laundering else "normal"
        tps = sorted({types.get(i) for i in ids if types.get(i)})
        out[kind].append((c[0], c[1], ",".join(sorted(rule_ids)), len(ids), tps[:3]))
    for kind, rows_ in out.items():
        print(f"{kind.upper()} cases ({len(rows_)}), first {a.n}:")
        for r in rows_[:a.n]:
            print(f"  {r[0]}  account {r[1]}  rules {r[2]}  {r[3]} transactions  types {r[4]}")
        print()
    print("Next: add a row for each chosen account to data/reference/customer_profiles.csv, "
          "then run load-reference and build-cases --rebuild.")


def cmd_rebuild(conn):
    conn.execute("UPDATE cases SET status='new', case_file=NULL WHERE status='built'")
    conn.commit()


def cmd_build_cases_wrapper(a):
    conn = db.connect()
    if a.rebuild:
        cmd_rebuild(conn)
    n = case_builder.build_cases(conn)
    print(f"{n:,} case files built")


def _sign_in(conn, username: str) -> str:
    if not username:
        raise ValueError("Add --user with your username.")
    try:
        token = auth.login(username, getpass.getpass(f"Password for {username}: "))
    except auth.AuthError:
        audit.log(conn, "auth", "sign_in_failed", detail={"from": "command line"})
        audit.checkpoint(conn)
        raise
    audit.log(conn, f"user:{username.strip().lower()}", "sign_in", detail={"from": "command line"})
    audit.checkpoint(conn)
    return token


def cmd_user(a):
    if a.action == "list":
        for u in auth.users():
            print(f"  {u['username']:20} {u['role']:14} {u['name']}{'' if u['active'] else '  (disabled)'}")
        return
    if not a.username:
        raise ValueError("Give a username.")
    if a.action == "disable":
        auth.disable(a.username)
    else:
        if a.action == "add" and not (a.name and a.role):
            raise ValueError("Give --name and --role.")
        password = getpass.getpass(f"New password, at least {auth.MIN_PASSWORD} characters: ")
        if password != getpass.getpass("Again: "):
            raise ValueError("The passwords differ.")
        if a.action == "add":
            auth.add_user(a.username, a.name, a.role, password)
        else:
            auth.set_password(a.username, password)
    conn = db.connect()
    audit.log(conn, f"system:{getpass.getuser()}", f"user_{a.action}", detail={"username": a.username.lower(), "role": a.role})
    audit.checkpoint(conn)
    print(f"{a.username}: done")


def cmd_watchlist(a):
    conn = db.connect()
    if a.confirm or a.reject:
        case_id = a.confirm or a.reject
        print(f"{case_id}: {watchlist.decide(conn, case_id, _sign_in(conn, a.user), bool(a.confirm), a.reason)}")
    elif a.remove:
        watchlist.remove(conn, a.remove, _sign_in(conn, a.user), a.reason)
        print(f"{privacy.mask(a.remove)}: removed")
    if a.confirm or a.reject or a.remove:
        print("Run build-cases --rebuild to update cases the agents have not worked on yet.")
        return
    rows = watchlist.pending(conn)
    print(f"Waiting for a decision ({len(rows)}), own score above {config.WATCHLIST_SCORE}:")
    for r in rows:
        print(f"  {r['case_id']}  account {privacy.mask(r['account'])}  score {r['score']}  {r['reasons']}")
    listed = conn.execute("SELECT * FROM watchlist ORDER BY account").fetchall()
    print(f"On the watchlist ({len(listed)}):")
    for r in listed:
        print(f"  {privacy.mask(r['account'])}  {r['list_name']}  {r['reason']}")


def cmd_check_model(a):
    for name, model, url in (("investigator", config.INVESTIGATOR_MODEL, config.INVESTIGATOR_BASE_URL),
                             ("recommender", config.RECOMMENDER_MODEL, config.RECOMMENDER_BASE_URL)):
        try:
            r = llm.chat_json("Reply with JSON only.", 'Return {"ok": true}.', model, url)
            print(f"{name}: OK  model={model}  url={url}  {r.seconds:.1f}s  answer={r.data}")
        except (llm.LLMError, llm.ModelAddressRefused) as e:
            print(f"{name}: FAILED  model={model}  url={url}\n  {e}")
            sys.exit(1)


def cmd_investigate(a):
    conn = db.connect()
    ids = [a.case] if a.case else None
    if a.case and a.force:
        conn.execute("UPDATE cases SET status='built' WHERE case_id=? AND status IN "
                     "('needs_manual_review','ready_for_review','investigating')", (a.case,))
        conn.commit()
    counts = pipeline.process_cases(conn, ids, limit=a.limit, allow_untested=a.allow_untested)
    print("Done:", counts)


def cmd_kpis(a):
    conn = db.connect()
    for name, value, note in kpis.compute(conn):
        print(f"{name:42} {kpis.fmt(name, value):>12}  {note}")


def cmd_evaluate(a):
    conn = db.connect()
    path = evaluate.evaluate(conn, [m.strip() for m in a.models.split(",") if m.strip()], a.cases)
    print("\nReport:", path)


def cmd_verify(a):
    conn = db.connect()
    ok, seq = audit.verify(conn)
    print("Audit log intact." if ok else f"Audit log BROKEN at entry {seq}.")
    outside, message = audit.verify_checkpoints(conn, a.checkpoints)
    print(message)
    sys.exit(0 if ok and outside is not False else 1)


def cmd_prompt_test(a):
    sys.exit(0 if prompt_tests.run(db.connect()) else 1)


def cmd_monitor(a):
    rows = monitor.table(monitor.compute(db.connect()))
    for r in rows:
        print("\n".join(f"{k:14} {v}" for k, v in r.items()) + "\n")
    if not rows:
        print("The agents have not run on this database yet.")


def cmd_fairness(a):
    print("\nReport:", fairness.report(db.connect()))


def cmd_trace(a):
    conn = db.connect()
    where, value = ("run_id=?", a.run) if a.run else ("case_id=?", a.case)
    runs = conn.execute(f"SELECT * FROM agent_runs WHERE {where} ORDER BY run_id", (value,)).fetchall()
    if not runs:
        raise ValueError("No agent calls found.")
    bad = 0
    for r in runs:
        print(f"Run {r['run_id']}  {r['case_id']}  {r['agent']} attempt {r['attempt']}  {r['started_at']} UTC\n"
              f"  model {r['model']} at {r['base_url'] or 'not saved'}\n  prompt {r['prompt_version']}  "
              f"code {r['code_version'] or 'before v7'}  settings {r['settings'] or 'not saved'}")
        for kind in ("system", "user", "case_file"):
            digest = r[f"{kind}_hash"]
            if not digest:
                print(f"  {kind:10} not saved (run was made before v7)")
                continue
            row = conn.execute("SELECT content FROM agent_inputs WHERE hash=?", (digest,)).fetchone()
            ok = row and hashlib.sha256(row[0].encode()).hexdigest() == digest
            bad += not ok
            print(f"  {kind:10} {digest}  {'matches' if ok else 'DOES NOT MATCH'}")
            if a.full and row:
                print(row[0] + "\n")
        if a.full:
            print(f"  answer\n{r['output']}\n")
    sys.exit(1 if bad else 0)


def cmd_status(a):
    conn = db.connect()
    print("Database:", config.DB_PATH)
    for t in ("transactions", "labels", "customer_profiles", "past_cases", "watchlist", "watchlist_proposals", "country_risk",
              "alerts", "cases", "agent_runs", "decisions", "audit_log"):
        print(f"  {t:18} {db.count(conn, t):>12,}")
    print("Cases by status:")
    for s, n in conn.execute("SELECT status, COUNT(*) FROM cases GROUP BY 1 ORDER BY 1"):
        print(f"  {s:22} {n:>8,}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m aml", description="Agentic transaction monitoring on SAML-D")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("describe", help="show the CSV's columns and how they are used")
    s.add_argument("csv")
    s.set_defaults(fn=cmd_describe)

    s = sub.add_parser("load-saml", help="load SAML-D.csv into SQLite")
    s.add_argument("csv")
    s.add_argument("--limit", type=int, help="load only the first N rows")
    s.add_argument("--from", dest="date_from", help="first date to load, YYYY-MM-DD")
    s.add_argument("--to", dest="date_to", help="last date to load, YYYY-MM-DD")
    s.add_argument("--replace", action="store_true", help="delete loaded transactions first")
    s.set_defaults(fn=cmd_load_saml)

    s = sub.add_parser("load-reference", help="load profile, past case, watchlist and country risk CSVs")
    s.add_argument("--dir", help=f"folder with the CSVs (default {config.REFERENCE_DIR})")
    s.set_defaults(fn=cmd_load_reference)

    sub.add_parser("locations", help="list bank locations and their risk").set_defaults(fn=cmd_locations)

    s = sub.add_parser("detect", help="step 1: run the rules")
    s.add_argument("--reset", action="store_true", help="delete existing alerts and cases first")
    s.add_argument("--from", dest="date_from", help="first date to raise alerts for, YYYY-MM-DD; "
                   "earlier payments are used as history (8 weeks recommended)")
    s.set_defaults(fn=cmd_detect)

    s = sub.add_parser("build-cases", help="step 2: merge alerts and build case files")
    s.add_argument("--rebuild", action="store_true", help="rebuild case files not yet investigated")
    s.set_defaults(fn=cmd_build_cases_wrapper)

    s = sub.add_parser("suggest-cases", help="list suspicious and normal cases to pick demo accounts")
    s.add_argument("-n", type=int, default=10)
    s.set_defaults(fn=cmd_suggest_cases)

    s = sub.add_parser("watchlist", help="dynamic watchlist: list, or decide with --user and --reason")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--confirm", metavar="CASE", help="add this case's account to the watchlist")
    g.add_argument("--reject", metavar="CASE", help="do not add it")
    g.add_argument("--remove", metavar="ACCOUNT", help="take a confirmed account off the watchlist")
    s.add_argument("--user", default="", help="your username; the password is asked for")
    s.add_argument("--reason", default="", help="at least 10 characters")
    s.set_defaults(fn=cmd_watchlist)

    sub.add_parser("check-model", help="confirm the model server answers").set_defaults(fn=cmd_check_model)

    s = sub.add_parser("investigate", help="steps 3-6: agents, score and evidence check")
    s.add_argument("--case", help="one case ID")
    s.add_argument("--limit", type=int, help="at most N cases (highest priority first)")
    s.add_argument("--force", action="store_true", help="re-run a case that was already processed")
    s.add_argument("--allow-untested", action="store_true",
                   help="run even if prompt-test has not passed; this is written to the audit log")
    s.set_defaults(fn=cmd_investigate)

    sub.add_parser("kpis", help="step 8: KPIs").set_defaults(fn=cmd_kpis)

    s = sub.add_parser("evaluate", help="compare models on labelled cases")
    s.add_argument("--models", required=True, help="comma-separated; model or model@http://host:port/v1")
    s.add_argument("--cases", type=int, default=20)
    s.set_defaults(fn=cmd_evaluate)

    s = sub.add_parser("user", help="manage logins")
    s.add_argument("action", choices=["add", "list", "disable", "password"])
    s.add_argument("username", nargs="?")
    s.add_argument("--name", help="the person's name")
    s.add_argument("--role", choices=auth.ROLES)
    s.set_defaults(fn=cmd_user)

    sub.add_parser("prompt-test", help="run the fixed cases the prompts must pass").set_defaults(fn=cmd_prompt_test)
    sub.add_parser("monitor", help="agent behaviour by version, with warnings").set_defaults(fn=cmd_monitor)
    sub.add_parser("fairness", help="error rates by country, payment type and currency").set_defaults(fn=cmd_fairness)

    s = sub.add_parser("trace", help="show what an agent was given")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--case")
    g.add_argument("--run", type=int)
    s.add_argument("--full", action="store_true", help="print the full prompt, case file and answer")
    s.set_defaults(fn=cmd_trace)

    s = sub.add_parser("verify-audit", help="check the audit log and its saved checkpoints")
    s.add_argument("--checkpoints", help="a checkpoint file from another place, such as the server")
    s.set_defaults(fn=cmd_verify)
    sub.add_parser("status", help="row counts and case statuses").set_defaults(fn=cmd_status)

    a = p.parse_args(argv)
    try:
        a.fn(a)
    except (RuntimeError, ValueError, FileNotFoundError) as e:
        print("Error:", e, file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
