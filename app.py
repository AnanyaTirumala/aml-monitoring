"""Step 7: review page for investigators and compliance officers.

Run:  streamlit run app.py
Reads and writes the same SQLite file as the command line (AML_DB).
The hidden labels are never shown here.

People sign in first (aml/auth.py). The name and role come from their login.
Account numbers show only their last four digits. Sign-ins, opened cases, shown
account numbers and exports are written to the audit log.
"""
from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from aml import audit, auth, config, db, kpis, monitor, privacy, watchlist, workflow

st.set_page_config(page_title="AML case review", layout="wide")

STATUS_LABEL = {
    "ready_for_review": "Ready for review", "needs_manual_review": "Needs manual review",
    "more_info": "More information requested", "awaiting_compliance": "Awaiting compliance",
    "approved_for_report": "Approved for report (filed outside this system)", "closed": "Closed",
    "built": "Waiting for agents", "investigating": "Agents working", "new": "New",
}


def conn():
    return db.connect()


c = conn()
# The table toolbar has its own download button, which could not be logged. This hides it; it is not a security
# control, because anyone who can see a table can still copy from it.
st.markdown("<style>[data-testid='stElementToolbar']{display:none}</style>", unsafe_allow_html=True)


def log(event: str, case_id: str | None = None, **detail) -> None:
    audit.log(c, f"user:{user.username}", event, case_id, detail)
    audit.checkpoint(c)


def sign_in() -> None:
    st.title("AML case review")
    if not auth.users():
        st.info("No logins yet. In a terminal, in this folder, run:")
        st.code('python -m aml user add <username> --name "<name>" --role investigator\n'
                'python -m aml user add <username> --name "<name>" --role compliance')
        st.stop()
    with st.form("sign-in"):
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")
        if st.form_submit_button("Sign in"):
            try:
                st.session_state["token"] = auth.login(username, password)
            except auth.AuthError as e:
                # the typed name is not saved: people sometimes type their password there
                audit.log(c, "auth", "sign_in_failed", detail={"from": "review page"})
                audit.checkpoint(c)
                st.error(str(e))
            else:
                name = username.strip().lower()
                audit.log(c, f"user:{name}", "sign_in", detail={"from": "review page"})
                audit.checkpoint(c)
                st.rerun()
    st.stop()


try:
    user = auth.require(st.session_state.get("token"))
except auth.AuthError as e:
    if st.session_state.get("token"):
        st.session_state.clear()
        st.warning(str(e))
    sign_in()

token = st.session_state["token"]
role = {"investigator": "Investigator", "compliance": "Compliance officer"}[user.role]
st.sidebar.title("AML case review")
st.sidebar.write(f"**{user.name}** · {role}")
if st.sidebar.button("Sign out"):
    log("sign_out")
    auth.logout(token)
    st.session_state.clear()
    st.rerun()


def table(rows, hide=privacy.mask) -> None:
    """Show rows with account numbers masked in every text cell."""
    df = pd.DataFrame(rows)
    st.dataframe(df.map(lambda v: hide(v) if isinstance(v, str) else v), hide_index=True, width="stretch")


st.sidebar.caption(f"Database: {config.DB_PATH.name}")
st.sidebar.info("This system cannot file reports, restrict accounts or contact customers. "
                "People do that outside it.")
page = st.sidebar.radio("Page", ["Cases", "Watchlist", "KPIs", "Monitoring", "Audit log"])

# ------------------------------------------------------------------ KPIs
if page == "KPIs":
    st.header("KPIs")
    rows = [{"KPI": n, "Value": kpis.fmt(n, v), "Note": note} for n, v, note in kpis.compute(c)]
    table(rows)
    st.stop()

# ------------------------------------------------------------------ monitoring
if page == "Monitoring":
    st.header("Monitoring")
    st.caption("How the agents behave, by prompt, model and code version. Limits: MONITOR_LIMITS in aml/config.py. "
               f"No warnings below {config.MONITOR_LIMITS['min_cases']} cases.")
    versions = monitor.compute(c)
    if not versions:
        st.info("The agents have not run on this database yet.")
        st.stop()
    for v in versions:
        for w in v["warnings"]:
            st.warning(f"{v['investigator']} / {v['recommender']} · {v['code']}: {w}")
    table(monitor.table(versions))
    st.subheader("Prompt tests")
    tests = c.execute("SELECT at, passed, detail, fingerprint FROM prompt_tests ORDER BY test_id DESC LIMIT 20").fetchall()
    if tests:
        table([{"Run at (UTC)": t["at"], "Result": "passed" if t["passed"] else "FAILED",
                "Evidence check": f"{sum(x['evidence_ok'] for x in json.loads(t['detail']))} of {len(json.loads(t['detail']))}",
                "Prompts": t["fingerprint"][:12]} for t in tests])
    else:
        st.write("None yet. Run `python -m aml prompt-test`.")
    st.stop()

# ------------------------------------------------------------------ watchlist
if page == "Watchlist":
    st.header("Dynamic watchlist")
    st.caption(f"Accounts whose own case scores above {config.WATCHLIST_SCORE} are proposed here. "
               "They affect other cases only after an investigator confirms.")
    if st.session_state.pop("watchlist_changed", False):
        st.success("Recorded. Run `python -m aml build-cases --rebuild` to update cases the agents "
                   "have not worked on yet.")
    waiting = watchlist.pending(c)
    st.subheader(f"Waiting for a decision ({len(waiting)})")
    if waiting:
        table([{"Case": r["case_id"], "Account": r["account"], "Score": r["score"], "Reasons": r["reasons"]}
               for r in waiting])
    listed = c.execute("SELECT * FROM watchlist ORDER BY account").fetchall()
    dynamic = [r["account"] for r in listed if r["list_name"] == watchlist.LIST_NAME]
    if role == "Investigator" and (waiting or dynamic):
        with st.form("watchlist"):
            actions = [("confirm", r["case_id"], r["account"]) for r in waiting]
            actions += [("reject", r["case_id"], r["account"]) for r in waiting]
            actions += [("remove", None, a) for a in dynamic]
            action, wl_case, wl_account = st.selectbox(
                "Decision", actions, format_func=lambda x: f"{x[0].capitalize()} account {privacy.mask(x[2])}"
                + (f" ({x[1]})" if x[1] else ""))
            reason = st.text_area("Reason (required)")
            if st.form_submit_button("Record decision"):
                try:
                    if action == "remove":
                        watchlist.remove(c, wl_account, token, reason)
                    else:
                        watchlist.decide(c, wl_case, token, action == "confirm", reason)
                    st.session_state["watchlist_changed"] = True
                    st.rerun()
                except workflow.DecisionError as e:
                    st.error(str(e))
    st.subheader(f"On the watchlist ({len(listed)})")
    if listed:
        table([dict(r) for r in listed])
    st.stop()

# ------------------------------------------------------------------ audit log
if page == "Audit log":
    st.header("Audit log")
    ok, seq = audit.verify(c)
    (st.success if ok else st.error)("Hash chain intact." if ok else f"Hash chain broken at entry {seq}.")
    outside, message = audit.verify_checkpoints(c)
    {True: st.success, False: st.error, None: st.info}[outside](message)
    df = pd.read_sql("SELECT seq, at, case_id, actor, event, detail FROM audit_log ORDER BY seq DESC LIMIT 500", c)
    table(df)
    st.stop()

# ------------------------------------------------------------------ queue
st.header("Cases")
default = ["ready_for_review", "needs_manual_review", "more_info"] if role == "Investigator" else ["awaiting_compliance"]
statuses = st.multiselect("Show statuses", list(STATUS_LABEL), default=default,
                          format_func=lambda s: STATUS_LABEL[s])
if not statuses:
    st.stop()
q = (f"SELECT case_id, account, status, priority, score, score_band, recommendation, opened_at FROM cases "
     f"WHERE status IN ({','.join('?' * len(statuses))}) ORDER BY "
     "CASE priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, score DESC, case_id LIMIT 500")
queue = c.execute(q, statuses).fetchall()
if not queue:
    st.info("No cases with these statuses.")
    st.stop()
table([{
    "Case": r["case_id"], "Account": r["account"], "Status": STATUS_LABEL.get(r["status"], r["status"]),
    "Priority": r["priority"], "Score": r["score"], "Band": r["score_band"],
    "Agent suggests": json.loads(r["recommendation"])["recommendation"] if r["recommendation"] else "-",
    "Opened": r["opened_at"]} for r in queue])
case_id = st.selectbox("Open case", [r["case_id"] for r in queue])

case = c.execute("SELECT * FROM cases WHERE case_id=?", (case_id,)).fetchone()
cf = json.loads(case["case_file"])
score = json.loads(case["score_detail"]) if case["score_detail"] else None
findings = json.loads(case["findings"]) if case["findings"] else None
rec = json.loads(case["recommendation"]) if case["recommendation"] else None
check = json.loads(case["check_result"]) if case["check_result"] else None

if st.session_state.get("viewed") != case_id:        # once each time a case is opened, not on every click
    st.session_state["viewed"] = case_id
    log("case_viewed", case_id)
shown = st.session_state.setdefault("shown", set())
hide = (lambda t: str(t)) if case_id in shown else privacy.mask

st.subheader(f"{case_id} · account {hide(cf['account'])} · {STATUS_LABEL.get(case['status'], case['status'])}")
left, right = st.columns(2)
if case_id not in shown and left.button("Show full account numbers (logged)"):
    log("accounts_shown", case_id)
    shown.add(case_id)
    st.rerun()
export = json.dumps({"case_id": case_id, "status": case["status"], "facts": cf["facts"], "alerts": cf["alerts"],
                     "transactions": cf["transactions"], "score": score, "findings": findings,
                     "recommendation": rec, "evidence_check": check}, indent=1, default=str)
right.download_button("Export this case (logged)", hide(export), f"{case_id}.json", "application/json",
                      on_click=log, args=("case_exported", case_id), kwargs={"full_account_numbers": case_id in shown})
if case["warning"]:
    st.warning(case["warning"])
st.caption("Findings and recommendation are written by AI and checked by code. Facts and score are calculated by code.")

col1, col2, col3 = st.columns(3)
col1.metric("Risk score (fixed rules)", f"{case['score'] if case['score'] is not None else '-'}",
            case["score_band"] or "")
col2.metric("Priority", cf["priority"], cf["priority_reason"], delta_color="off")
col3.metric("Agent suggests", rec["recommendation"] if rec else "-")

tab_sum, tab_facts, tab_tx, tab_graph, tab_records, tab_hist = st.tabs(
    ["Summary", "Facts and score", "Transactions", "Money flow", "Records", "History"])

flagged = "\n".join(check["problems"]) if check else ""

with tab_sum:
    for a in cf["alerts"]:
        st.write(f"**{a['id']} · rule {a['rule']}** · {a['ts']} · {hide(a['reason'])}")
    if rec:
        st.markdown("**Draft summary (AI, for you to edit)**")
        st.write(hide(rec["summary"]))
        st.caption("Evidence: " + hide(", ".join(map(str, rec["summary_evidence"]))))
    if findings:
        st.markdown(f"**Pattern suggested:** {findings['pattern']}")
        cfor, cagainst = st.columns(2)
        for col, title, items in ((cfor, "For suspicion", findings["for_suspicion"]),
                                  (cagainst, "Against suspicion", findings["against_suspicion"])):
            col.markdown(f"**{title}**")
            for it in items:
                mark = " ⚠️ unsupported" if it["claim"][:60] in flagged else ""
                col.write(hide(f"- {it['claim']}  `{', '.join(map(str, it['evidence']))}`{mark}"))
        st.markdown("**Missing information**")
        for m in findings["missing"] + cf["missing"]:
            st.write(hide(f"- {m}"))
    if rec:
        for key, title in (("question", "Question to ask"), ("normal_explanation", "Normal explanation")):
            if rec.get(key):
                st.markdown(f"**{title}**")
                st.write(hide(f"{rec[key]['claim']}  `{', '.join(map(str, rec[key]['evidence']))}`"))
        st.markdown("**Agent's reasons**")
        for title, items in (("For its recommendation", rec["reasons_for"]), ("Against it", rec["reasons_against"])):
            st.write(f"*{title}*")
            for it in items:
                mark = " ⚠️ unsupported" if it["claim"][:60] in flagged else ""
                st.write(hide(f"- {it['claim']}  `{', '.join(map(str, it['evidence']))}`{mark}"))
    if check and check["problems"]:
        with st.expander(f"Evidence check: {len(check['problems'])} problem(s)"):
            for p in check["problems"]:
                st.write(hide(f"- {p}"))
    elif check:
        st.success("Evidence check passed: numbers and sources match the case file, and the criteria were followed.")

with tab_facts:
    table([{"ID": f["id"], "Fact": f["name"], "Value": f["display"],
            "Sources": ", ".join(f["sources"][:8]) + (" …" if len(f["sources"]) > 8 else "")}
           for f in cf["facts"]], hide)
    if score:
        st.markdown(f"**Score {score['score']} ({score['band']}) · {score['version']}**")
        for r in score["reasons"]:
            st.write(f"+{r['points']}  {r['reason']}  `{r['fact']}`")
        for n in score["not_scored"]:
            st.write(f"- {n}")

with tab_tx:
    tdf = pd.DataFrame(cf["transactions"])
    only_alert = st.checkbox("Only transactions in the alert", value=True)
    if only_alert:
        tdf = tdf[tdf["in_alert"]]
    table(tdf, hide)

with tab_graph:
    g = cf["graph"]
    st.caption(f"{len(g['nodes'])} accounts, {len(g['edges'])} links within {config.GRAPH_HOPS} hops"
               + (" (stopped early: too many links)" if g["truncated"] else ""))
    linked = {p["account"] for p in cf["past_cases"]} | {w["account"] for w in cf["watchlist"]}
    edges = sorted(g["edges"], key=lambda e: -e["total"])[:60]
    shown = {cf["account"]} | {e["from"] for e in edges} | {e["to"] for e in edges}
    lines = ["digraph G { rankdir=LR; node [shape=box, fontsize=10]; edge [fontsize=9];"]
    for n in g["nodes"]:
        if n["account"] not in shown:
            continue
        color = "#f4b183" if n["account"] == cf["account"] else "#f8cbad" if n["account"] in linked else "#e7eef3"
        lines.append(f'"{n["account"]}" [style=filled, fillcolor="{color}", label="{hide(n["account"])}\\nhop {n["hop"]}"];')
    for e in edges:
        lines.append(f'"{e["from"]}" -> "{e["to"]}" [label="{e["total"]:,.0f} ({e["count"]})"];')
    lines.append("}")
    st.graphviz_chart("\n".join(lines))
    st.caption("Orange: this account. Pink: in a past case or on the watchlist. Showing the 60 largest links.")

with tab_records:
    st.markdown("**Customer profile**")
    st.json({k: hide(v) if isinstance(v, str) else v for k, v in cf["profile"].items()} if cf["profile"]
            else {"profile": "missing"})
    st.markdown("**Past cases involving linked accounts**")
    table(cf["past_cases"], hide) if cf["past_cases"] else st.write("None")
    st.markdown("**Watchlist matches**")
    table(cf["watchlist"], hide) if cf["watchlist"] else st.write("None")

with tab_hist:
    st.markdown("**Decisions**")
    dec = workflow.history(c, case_id)
    table([dict(d) for d in dec], hide) if dec else st.write("None yet")
    st.markdown("**Audit trail**")
    table(pd.DataFrame([dict(r) for r in audit.for_case(c, case_id)])[["seq", "at", "actor", "event", "detail"]], hide)

# ------------------------------------------------------------------ decision
st.divider()
if role == "Investigator" and case["status"] in workflow.INVESTIGATOR_FROM:
    if rec:
        st.markdown(f"### Suggested decision: **{rec['recommendation'].upper()}**")
        st.caption("Suggested by the recommendation agent. You make the decision."
                   + (" ⚠️ The evidence check found problems with this case, see the Summary tab."
                      if check and check["problems"] else ""))
    else:
        st.markdown("### Suggested decision: **NONE**")
        st.caption("The agents gave no recommendation for this case. Review the facts and transactions yourself.")
    st.subheader("Your decision")
    labels = {"close": "Close: not suspicious", "ask": "Ask for more information", "escalate": "Escalate to compliance"}
    with st.form(f"inv-{case_id}"):
        choice = st.radio("Decision", list(labels), index=None, format_func=labels.get)
        reason = st.text_area("Reason (required)", placeholder="What in the evidence supports your decision?")
        if st.form_submit_button("Record decision"):
            try:
                new = workflow.investigator_decide(c, case_id, token, choice, reason)
                st.success(f"Recorded. Case is now: {STATUS_LABEL[new]}")
                st.rerun()
            except workflow.DecisionError as e:
                st.error(str(e))
elif role == "Compliance officer" and case["status"] == "awaiting_compliance":
    st.subheader("Compliance decision")
    esc = [d for d in workflow.history(c, case_id) if d["decision"] == "escalate"][-1]
    st.write(hide(f"Escalated by **{esc['person']}**: {esc['reason']}"))
    with st.form(f"comp-{case_id}"):
        choice = st.radio("Decision", ["approve", "reject"], index=None,
                          format_func={"approve": "Approve: a person may now file a report outside this system",
                                       "reject": "Reject: send back to the investigator"}.get)
        reason = st.text_area("Reason (required)")
        if st.form_submit_button("Record decision"):
            try:
                new = workflow.compliance_decide(c, case_id, token, choice, reason)
                st.success(f"Recorded. Case is now: {STATUS_LABEL[new]}")
                st.rerun()
            except workflow.DecisionError as e:
                st.error(str(e))
else:
    st.caption("No decision for your role at this stage.")
