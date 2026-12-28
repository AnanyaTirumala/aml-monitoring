"""End-to-end tests on the made-up sample. No model server needed:
the agents are replaced by fake functions that return fixed JSON."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from aml import audit, auth, case_builder, config, db, evidence_check, kpis, llm, load_saml, pipeline, network, policy, reference, rules, scoring, watchlist, workflow  # noqa: E402
from make_sample import CAFE, MULE, SIDE_ACCOUNT, generate  # noqa: E402


PASSWORD = "correct horse battery"


@pytest.fixture(autouse=True)
def separate_files(tmp_path, monkeypatch):
    """Tests never touch the real logins, checkpoints or reports."""
    monkeypatch.setattr(config, "USERS_DB", tmp_path / "users.db")
    monkeypatch.setattr(config, "CHECKPOINT_DIR", tmp_path / "checkpoints")
    monkeypatch.setattr(config, "REPORTS_DIR", tmp_path / "reports")


def sign_in(username="ana", role="investigator"):
    if username not in {u["username"] for u in auth.users()}:
        auth.add_user(username, username.capitalize(), role, PASSWORD)
    return auth.login(username, PASSWORD)


@pytest.fixture()
def conn(tmp_path):
    csv_path = generate(tmp_path / "sample")
    c = db.connect(tmp_path / "test.db")
    load_saml.load_saml(c, csv_path, progress=lambda *_: None)
    reference.load_reference(c, csv_path.parent / "reference", progress=lambda *_: None)
    rules.run_detection(c, progress=lambda *_: None)
    case_builder.build_cases(c, progress=lambda *_: None)
    return c


def case_for(c, account):
    return c.execute("SELECT * FROM cases WHERE account=?", (account,)).fetchone()


def fake_chat(system, user, model, base_url, wrong=False):
    """Answer like a well-behaved model, citing facts exactly."""
    payload = json.loads(user.split("\n", 1)[1].split("\n\nYour previous")[0])
    facts = {f["name"]: f for f in payload["facts"]}
    f1 = facts["Money received in the alerted activity"]
    f2 = facts["Number of different senders"]
    claim_for = [{"claim": f"Received {f1['display']} from {'7' if wrong else f2['display']} senders",
                  "evidence": [f1["id"], f2["id"]]}]
    if "risk_score" in payload:
        s = payload["risk_score"]
        rec = "escalate" if s["score"] >= 70 else "close"
        data = {"recommendation": rec, "reasons_for": claim_for,
                "reasons_against": [{"claim": "Source of funds is unknown", "evidence": [f1["id"]]}],
                "question": None,
                "normal_explanation": {"claim": "The takings look like normal business", "evidence": [f1["id"]]}
                if rec == "close" else None,
                "summary": f"The rules scored this case {s['score']} ({s['band']}).",
                "summary_evidence": ["SCORE"]}
    else:
        data = {"pattern": "money in and out quickly", "for_suspicion": claim_for,
                "against_suspicion": [], "missing": ["Source of funds"]}
    return llm.LLMResult(data, model, 0.1, 100, 50, json.dumps(data))


def test_rules_raise_expected_alerts(conn):
    by_acct = {}
    for a in conn.execute("SELECT account, rule_id FROM alerts"):
        by_acct.setdefault(a[0], set()).add(a[1])
    assert by_acct[MULE] == {"R1", "R2", "R3"}
    assert by_acct[CAFE] == {"R1"}
    assert by_acct[SIDE_ACCOUNT] == {"R3"}, "the second mule account, paid 4 similar amounts"
    assert set(by_acct) == {MULE, CAFE, SIDE_ACCOUNT}, "background activity should not raise alerts"


def test_alerts_on_same_account_merge_into_one_case(conn):
    assert conn.execute("SELECT COUNT(*) FROM cases WHERE account=?", (MULE,)).fetchone()[0] == 1
    cf = json.loads(case_for(conn, MULE)["case_file"])
    assert [a["rule"] for a in cf["alerts"]] == ["R3", "R3", "R3", "R2", "R1"]


def test_case_file_facts(conn):
    cf = json.loads(case_for(conn, MULE)["case_file"])
    f = {x["key"]: x for x in cf["facts"]}
    assert f["money_received"]["value"] == 48000.0
    assert f["senders"]["value"] == 6
    assert f["money_sent_on"]["value"] == 45600.0
    assert f["share_sent_on"]["display"] == "95%"
    assert f["new_payees"]["display"].startswith("3 of 3 never paid before: ")
    assert f["account_age_days"]["value"] == 21
    assert f["received_vs_expected"]["value"] == 60.0
    assert f["reported_case_links"]["value"] == 1
    assert f["senders_paying_others"]["display"] == "4 of 6"
    assert cf["priority"] == "high"
    assert "is_laundering" not in json.dumps(cf), "labels must never reach the case file"


def test_scores(conn):
    from aml import scoring
    mule = scoring.score_case(json.loads(case_for(conn, MULE)["case_file"]))
    cafe = scoring.score_case(json.loads(case_for(conn, CAFE)["case_file"]))
    assert mule["score"] == 100 and mule["band"] == "High"
    assert cafe["score"] == 30 and cafe["band"] == "Low"


def test_pipeline_ready_for_review(conn):
    counts = pipeline.process_cases(conn, chat=fake_chat, progress=lambda *_: None)
    assert counts == {"ready_for_review": 3}
    mule = case_for(conn, MULE)
    assert json.loads(mule["recommendation"])["recommendation"] == "escalate"
    assert json.loads(mule["check_result"])["passed"] is True
    assert json.loads(case_for(conn, CAFE)["recommendation"])["recommendation"] == "close"


def test_wrong_number_is_flagged_after_retry(conn):
    calls = []

    def wrong(*a):
        calls.append(1)
        return fake_chat(*a, wrong=True)

    cid = case_for(conn, MULE)["case_id"]
    assert pipeline.process_case(conn, cid, chat=wrong) == "ready_for_review"
    case = case_for(conn, MULE)
    assert "unsupported" in case["warning"]
    assert any("[7.0]" in p for p in json.loads(case["check_result"])["problems"])
    assert len(calls) == 4, "each agent should be asked once more after a failed check"


def test_model_unavailable_goes_to_person(conn):
    def down(*a):
        raise llm.LLMUnavailable("connection refused")

    cid = case_for(conn, MULE)["case_id"]
    assert pipeline.process_case(conn, cid, chat=down) == "needs_manual_review"
    case = case_for(conn, MULE)
    assert case["score"] == 100, "the score does not depend on the model"
    assert "Investigator agent failed" in case["warning"]


def test_guilt_wording_is_flagged(conn):
    cf = json.loads(case_for(conn, MULE)["case_file"])
    idx = evidence_check.evidence_index(cf)
    probs = evidence_check.check_text("The customer is a criminal", ["F1"], idx, "x")
    assert any("guilt" in p for p in probs)


def test_decisions_and_four_eyes(conn):
    pipeline.process_cases(conn, chat=fake_chat, progress=lambda *_: None)
    cid = case_for(conn, MULE)["case_id"]
    ana, ravi = sign_in(), sign_in("ravi", "compliance")
    with pytest.raises(workflow.DecisionError):
        workflow.investigator_decide(conn, cid, ana, "escalate", "short")
    assert workflow.investigator_decide(conn, cid, ana, "escalate",
                                        "Mule pattern and link to a reported case") == "awaiting_compliance"
    with pytest.raises(workflow.DecisionError):
        workflow.compliance_decide(conn, cid, ana, "approve", "Agree with the investigator")
    assert workflow.compliance_decide(conn, cid, ravi, "approve", "Agree with the investigator") == "approved_for_report"
    cafe = case_for(conn, CAFE)["case_id"]
    assert workflow.investigator_decide(conn, cafe, ana, "close", "Normal business takings") == "closed"
    rows = {n: v for n, v, _ in kpis.compute(conn)}
    assert rows["Recommendation acceptance rate"] == 1.0
    assert rows["Alert precision"] == 0.667   # mule and side account, not the cafe
    assert rows["Escalations that were truly suspicious"] == 1.0


def test_audit_log_is_append_only_and_verifiable(conn):
    ok, _ = audit.verify(conn)
    assert ok
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE audit_log SET event='x' WHERE seq=1")
    conn.execute("INSERT INTO decisions(case_id, role, person, decision, reason, decided_at) "
                 "VALUES ('C00001','investigator','Ana','close','a test reason','2023-03-15 10:00:00')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM decisions")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE decisions SET decision='escalate'")


def test_loader_maps_ibm_style_headers():
    m = load_saml.map_headers(["Time", "Date", "Sender account", "Receiver account", "Amount", "Is Suspicious"])
    assert {"sender", "receiver", "is_laundering"} <= set(m)


# ---------------------------------------------------------------- rules R3 to R5

def fire(txns):
    """txns: (day, sender, receiver, amount, payment type) -> rules that fired"""
    p = rules.PatternRules()
    return [h[0] for i, (day, s, r, amt, kind) in enumerate(txns) for h in p.check(f"T{i}", day * 86400, s, r, amt, kind)]


def test_r3_near_identical_payments():
    base = [(d, f"S{d}", "X", 5000.0 + 50 * d, "ACH") for d in range(4)]
    assert fire(base) == ["R3"]
    assert fire(base[:3]) == [], "three payments are not enough"
    assert fire([(d, "S", "X", 5000.0, "ACH") for d in range(4)]) == [], "senders must differ"
    assert fire([(d, f"S{d}", "X", 2500.0 + 1500 * d, "ACH") for d in range(4)]) == [], "amounts must be similar"
    assert fire([(3 * d, f"S{d}", "X", 5000.0, "ACH") for d in range(4)]) == [], "must fall within 7 days"


def test_r3_also_flags_fixed_price_businesses():
    """Known limit: customers paying one fixed price look the same as structuring."""
    assert "R3" in fire([(0, f"C{i}", "SHOP", 3000.0, "Debit card") for i in range(4)])


def test_r4_and_r5_cash_patterns():
    assert fire([(d, "S", "X", 1500.0, "Cash Deposit") for d in range(4)]) == ["R4"]
    assert fire([(d, "S", "X", 900.0, "Cash Deposit") for d in range(4)]) == []
    assert fire([(d, "X", "Y", 100.0, "Cash Withdrawal") for d in range(5)]) == ["R5"]
    assert fire([(d, "X", "Y", 100.0, "Cash Withdrawal") for d in range(4)]) == []


# ---------------------------------------------------------------- score, criteria, watchlist

def case_with(**facts):
    facts.setdefault("payees_not_recent", 0)
    return {"facts": [{"id": f"F{i}", "key": k, "value": v} for i, (k, v) in enumerate(facts.items(), start=1)]}


def test_r5_alone_barely_moves_the_score_and_never_escalates():
    cf = case_with(repeated_cash_withdrawals=9)
    s = scoring.score_case(cf)
    assert (s["score"], s["band"]) == (20, "Low"), "R5 can never give more than 20 points"
    assert policy.criteria(cf, s)["allowed"] == ["ask", "close"]


@pytest.mark.parametrize("facts,allowed", [
    ({"near_identical_payments": 4}, ["escalate"]),
    ({"repeated_cash_deposits": 4}, ["escalate"]),
    ({"watchlist_matches": 1}, ["escalate"]),
    ({"high_risk_sent": 50000, "new_payees": 1}, ["ask"]),
    ({"high_risk_sent": 50000, "new_payees": 0}, ["ask", "close"]),
    ({"share_sent_on": 1.0, "high_risk_sent": 50000, "new_payees": 0}, ["ask"]),     # score 45
])
def test_criteria(facts, allowed):
    cf = case_with(**facts)
    assert policy.criteria(cf, scoring.score_case(cf))["allowed"] == allowed


def test_breaking_the_criteria_is_reported():
    cf = case_with(high_risk_sent=50000, new_payees=0)
    s = scoring.score_case(cf)
    item = {"claim": "Payee was paid before", "evidence": ["F2"]}
    assert policy.check({"recommendation": "close", "normal_explanation": item}, cf, s) == []
    assert policy.check({"recommendation": "ask", "question": item}, cf, s) == []
    assert "normal explanation" in policy.check({"recommendation": "close"}, cf, s)[0]
    assert "specific question" in policy.check({"recommendation": "ask", "question": None}, cf, s)[0]
    assert "not allowed" in policy.check({"recommendation": "escalate"}, cf, s)[0]


def test_watchlist_needs_a_person_and_ignores_watchlist_points(conn):
    cid = case_for(conn, MULE)["case_id"]
    assert [r["account"] for r in watchlist.pending(conn)] == [MULE]
    assert db.count(conn, "watchlist") == 0, "a proposal alone has no effect"
    with pytest.raises(workflow.DecisionError):
        watchlist.decide(conn, cid, sign_in(), True, "short")
    assert watchlist.decide(conn, cid, sign_in(), True, "Pattern checked by hand") == "confirmed"
    assert conn.execute("SELECT account FROM watchlist").fetchone()[0] == MULE

    # the case that put the account on the list must not gain points from it
    conn.execute("UPDATE cases SET status='new'")
    case_builder.build_cases(conn, progress=lambda *_: None)
    cf = json.loads(case_for(conn, MULE)["case_file"])
    assert cf["watchlist"] == []
    assert watchlist.pending(conn) == [], "an account is not proposed twice"

    s = scoring.score_case(case_with(near_identical_payments=6, share_sent_on=1.0, watchlist_matches=1))
    assert (s["score"], s["score_without_watchlist"]) == (100, 80)
    assert not watchlist.propose(conn, "C99999", "other", s), "80 is not above 80"

    with pytest.raises(RuntimeError):
        rules.run_detection(conn, reset=True, progress=lambda *_: None)
    watchlist.remove(conn, MULE, sign_in(), "Confirmed by mistake")
    assert db.count(conn, "watchlist") == 0
    assert audit.verify(conn)[0]


def test_reload_keeps_confirmed_accounts(conn, tmp_path):
    watchlist.decide(conn, case_for(conn, MULE)["case_id"], sign_in(), True, "Pattern checked by hand")
    reference.load_reference(conn, tmp_path / "sample" / "reference", progress=lambda *_: None)
    assert conn.execute("SELECT account FROM watchlist").fetchone()[0] == MULE


# ---------------------------------------------------------------- rules R6 to R11

def net(payments, warm=True):
    """payments: (day, sender, receiver, amount[, type, country]) -> {rule: (account, transaction IDs)}"""
    n = network.NetworkRules()
    if warm:
        n.check("W", -60 * 86400, "w1", "w2", 1.0, "ACH", "UK")
    found = {}
    for i, (day, s, r, amt, *rest) in enumerate(payments):
        kind, country = (rest + ["ACH", "UK"][len(rest):])
        for rule, account, ids, _ in n.check(f"T{i}", day * 86400, s, r, amt, kind, country):
            found[rule] = (account, set(ids))
    return found


def test_r6_new_countries():
    usual = [(d / 10, "X", "P", 100.0) for d in range(10)]
    abroad = [(2 + i, "X", f"N{i}", 500.0, "Cross-border", c) for i, c in enumerate(["Spain", "India", "USA"])]
    assert net(usual + abroad)["R6"] == ("X", {"T10", "T11", "T12"})
    assert net(usual + abroad[:2]) == {}
    assert "R6" not in net(abroad), "a new account has no usual behaviour to compare with"


def test_r7_deposit_then_send():
    dep = (0, "S", "X", 2487.70, "Cash Deposit")
    assert net([dep, (1, "X", "N", 2500.66)])["R7"] == ("X", {"T0", "T1"})
    assert net([dep, (1, "X", "N", 1500.0)]) == {}, "amount must be nearly the same"
    assert net([dep, (4, "X", "N", 2500.66)]) == {}, "must follow within 72 hours"
    assert net([(-9, "X", "N", 50.0), dep, (1, "X", "N", 2500.66)]) == {}, "payee must be new"


def test_r8_chain():
    chain = [(0, "A", "B", 1000.0), (1, "B", "C", 900.0), (2, "C", "D", 810.0), (3, "D", "A", 729.0)]
    assert net(chain)["R8"] == ("A", {"T0", "T1", "T2", "T3"})
    assert net(chain[:2]) == {}
    assert "R8" not in net(chain[:2] + [(2, "C", "D", 100.0)])


def test_r9_r10_r11_network_shapes():
    shared = [(0, "A", "P1", 5000.0), (1, "B", "P1", 6000.0), (2, "A", "P2", 7000.0), (3, "B", "P2", 8000.0)]
    assert net(shared)["R9"] == ("A", {"T0", "T1", "T2", "T3"})
    assert net(shared[:3]) == {}
    through = [(0, "A", "M1", 5000.0), (0, "A", "M2", 9000.0), (3, "M1", "Z", 1000.0), (4, "M2", "Z", 1000.0)]
    assert net(through)["R10"] == ("A", {"T0", "T1", "T2", "T3"})
    assert net(through[:3]) == {}
    fan = [(0, "A", "M1", 5000.0), (0, "A", "M2", 9000.0), (1, "M1", "x1", 4000.0), (2, "M1", "x2", 4100.0),
           (3, "M2", "y1", 8000.0), (4, "M2", "y2", 8100.0)]
    assert net(fan)["R11"] == ("A", {f"T{i}" for i in range(6)})
    assert "R11" not in net(fan[:5])
    assert net(shared + through, warm=False) == {}, "silent until there is enough history"


@pytest.mark.parametrize("key,points,allowed", [
    ("chain", 50, ["escalate"]), ("shared_payees", 50, ["escalate"]), ("same_start_and_end", 50, ["escalate"]),
    ("layered_fan_out", 50, ["escalate"]), ("fan_in", 50, ["escalate"]), ("layered_fan_in", 50, ["escalate"]),
    ("gather_scatter", 50, ["escalate"]), ("deposit_sent_on", 20, ["ask"]), ("new_countries", 8, ["ask", "close"])])
def test_new_rules_score_and_criteria(key, points, allowed):
    cf = case_with(**{key: 4, "share_sent_on": 1.0} if key == "deposit_sent_on" else {key: 4})
    s = scoring.score_case(cf)
    assert s["score"] == points
    assert policy.criteria(cf, s)["allowed"] == allowed


def test_history_raises_no_alerts_and_other_accounts_payments_are_marked(tmp_path):
    c = db.connect(tmp_path / "n.db")
    rows = [("H", "2023-01-01", "w1", "w2", 20000.0, "UAE"), ("T1", "2023-03-01", "A", "B", 5000.0, "UK"),
            ("T2", "2023-03-02", "B", "C", 4500.0, "UK"), ("T3", "2023-03-03", "C", "D", 4050.0, "UK")]
    c.executemany("INSERT INTO transactions VALUES (?,?,?,?,?,'UK pounds','UK pounds','UK',?,'ACH')",
                  [(i, f"{d} 10:00:00", s, r, a, loc) for i, d, s, r, a, loc in rows])
    c.executemany("INSERT INTO labels VALUES (?,1,'x')", [("H",), ("T1",), ("T2",), ("T3",)])
    c.execute("INSERT INTO country_risk VALUES ('UAE','high','test')")
    rules.run_detection(c, progress=lambda *_: None, date_from="2023-02-01")
    assert [r[0] for r in c.execute("SELECT rule_id FROM alerts")] == ["R8"], "the old UAE payment is history only"
    case_builder.build_cases(c, progress=lambda *_: None)
    cf = json.loads(case_for(c, "A")["case_file"])
    assert [t["direction"] for t in cf["transactions"]] == ["out", "linked", "linked"]
    assert {f["key"]: f["value"] for f in cf["facts"]}["money_sent_on"] == 5000.0
    assert cf["priority"] == "high"
    assert {n: v for n, v, _ in kpis.compute(c)}["Detection recall"] == 1.0


# ---------------------------------------------------------------- payee history and the evidence check

def payee_case(tmp_path, earlier):
    """X sends one large payment to P in the UAE, after `earlier` payments (day, amount) to P."""
    c = db.connect(tmp_path / "p.db")
    rows = [(f"T{i:08d}", f"{d} 10:00:00", "9000000001", "9000000002", a) for i, (d, a) in
            enumerate(earlier + [("2023-05-10", 50000.0)], start=1)]
    c.executemany("INSERT INTO transactions VALUES (?,?,?,?,?,'UK pounds','Dirham','UK','UAE','Cross-border')", rows)
    c.execute("INSERT INTO country_risk VALUES ('UAE','high','test')")
    rules.run_detection(c, progress=lambda *_: None, date_from="2023-05-01")
    usual, config.SUPPORTING_RULES = config.SUPPORTING_RULES, ()     # let R2 open a case, to keep the example small
    try:
        case_builder.build_cases(c, progress=lambda *_: None)
    finally:
        config.SUPPORTING_RULES = usual
    return json.loads(case_for(c, "9000000001")["case_file"])


def test_payee_paid_before_the_30_day_window_is_not_new(tmp_path):
    cf = payee_case(tmp_path, [("2023-03-10", 400.0), ("2023-03-20", 450.5)])
    f = next(x for x in cf["facts"] if x["key"] == "new_payees")
    assert len(cf["transactions"]) == 1, "the earlier payments are too old to be in the file"
    assert f["value"] == 0
    assert f["display"] == "1 of 1 already paid before: 9000000002 (2 times before, last 450.50 on 2023-03-20)"
    allowed = policy.criteria(cf, scoring.score_case(cf))
    assert allowed["allowed"] == ["ask"], "known, but not paid recently enough to close"
    assert "30 days" in allowed["cannot_close_because"][0]["why"]


@pytest.mark.parametrize("day,allowed", [("2023-04-10", ["ask", "close"]), ("2023-04-09", ["ask"])])
def test_close_needs_a_payment_in_the_last_30_days(tmp_path, day, allowed):
    cf = payee_case(tmp_path, [(day, 400.0)])        # the alert is on 2023-05-10
    assert policy.criteria(cf, scoring.score_case(cf))["allowed"] == allowed


def test_case_file_without_the_recent_payee_fact_cannot_be_closed():
    cf = case_with(repeated_cash_withdrawals=5)
    cf["facts"] = [f for f in cf["facts"] if f["key"] != "payees_not_recent"]
    assert policy.criteria(cf, scoring.score_case(cf))["allowed"] == ["ask"]


@pytest.mark.parametrize("text,known_flagged,new_flagged", [
    ("The payee had not been paid before the alerted activity.", True, False),
    ("This was the first time this payee was used.", True, False),
    ("Money was sent to a new payee.", True, False),
    ("There are no prior payments to this payee.", True, False),
    ("The payee is not new and was already paid before.", False, False),
    ("This payee was paid before.", False, True),
    ("The money went to a known payee.", False, True),
    ("It paid three countries it had never paid before.", False, False),
    ("The account did not receive any money before sending it on.", False, False),
])
def test_payee_claims_must_match_the_fact(tmp_path, text, known_flagged, new_flagged):
    (tmp_path / "a").mkdir(), (tmp_path / "b").mkdir()
    known = payee_case(tmp_path / "a", [("2023-04-20", 400.0)])
    new = payee_case(tmp_path / "b", [])
    assert bool(evidence_check.payee_problem(text, known)) == known_flagged
    assert bool(evidence_check.payee_problem(text, new)) == new_flagged


def test_ids_and_account_numbers_are_not_amounts(tmp_path):
    cf = payee_case(tmp_path, [])
    idx = evidence_check.evidence_index(cf)
    check = lambda text: evidence_check.check_text(text, ["F3"], idx, "x", cf)
    alert = cf["alerts"][0]["id"]
    assert check(f"Alert {alert} (rule R2, fact F3): 9000000001 sent 50,000.00 to 9000000002") == []
    assert "not in the case file" in check("See T99999999")[0]
    assert "not in the case file" in check("Rule R9 fired")[0], "R9 did not fire here"
    assert "9000000003" in check("It also paid 9000000003")[0], "an account that is not in the file"
    assert "77000" in check("It sent 77,000")[0]


# ---------------------------------------------------------------- long answers

def test_too_many_ids_are_reported(tmp_path):
    cf = payee_case(tmp_path, [])
    idx = evidence_check.evidence_index(cf)
    assert evidence_check.check_text("A payment was sent", ["F3"] * 8, idx, "x", cf) == []
    assert "limit is 8" in evidence_check.check_text("A payment was sent", ["F3"] * 9, idx, "x", cf)[0]
    assert evidence_check.check_text("A payment was sent", ["F3"] * 15, idx, "summary", cf) == []


def test_cut_off_answer_is_saved_and_explained(conn, monkeypatch):
    """The real llm.chat_json, with a fake server that always stops at the token limit."""
    import openai
    from types import SimpleNamespace as N
    prompts = []

    def create(**kw):
        prompts.append(kw["messages"][1]["content"])
        return N(choices=[N(message=N(content='{"pattern": "x", "for_susp'), finish_reason="length")],
                 usage=N(prompt_tokens=900, completion_tokens=kw["max_tokens"]))

    monkeypatch.setattr(openai, "OpenAI", lambda **kw: N(chat=N(completions=N(create=create))))
    cid = case_for(conn, MULE)["case_id"]
    assert pipeline.process_case(conn, cid) == "needs_manual_review"
    runs = conn.execute("SELECT * FROM agent_runs WHERE case_id=?", (cid,)).fetchall()
    assert [(r["ok"], r["output"], r["completion_tokens"]) for r in runs] == [(0, '{"pattern": "x", "for_susp', 4000)] * 2
    assert "cut off at 4000 tokens" in runs[0]["error"]
    assert "cite fewer IDs" in prompts[1], "the retry says what went wrong"


# ---------------------------------------------------------------- rules R12 to R14, and R2 as support only

def test_r12_fan_in_needs_established_senders():
    earlier = [(-20, f"S{i}", f"shop{i}", 50.0) for i in range(4)]
    fan = [(i, f"S{i}", "X", 3000.0 + 4000 * i) for i in range(4)]
    assert net(earlier + fan)["R12"] == ("X", {"T4", "T5", "T6", "T7"})
    assert "R12" not in net(fan), "a shop's new customers, with no earlier payments, are not flagged"
    assert "R12" not in net(earlier + fan[:3])
    assert "R12" not in net(earlier + [(4 * i, *f[1:]) for i, f in enumerate(fan)]), "must fall within 10 days"
    again = [(-15, f"S{i}", "X", 100.0) for i in range(4)]
    assert "R12" not in net(earlier + again + fan), "the payers must be new to the account"


def test_r13_layered_fan_in():
    pays = [(0, "A", "M1", 5000.0), (0, "B", "M2", 6000.0), (2, "M1", "X", 4000.0), (3, "M2", "X", 5000.0)]
    assert net(pays)["R13"] == ("X", {"T0", "T1", "T2", "T3"})
    assert "R13" not in net(pays[:3])
    assert "R13" not in net(pays[1:]), "both accounts in the middle must have been paid first"


def test_r14_gather_then_scatter():
    earlier = [(-20, "A", "s1", 50.0), (-20, "B", "s2", 50.0)]
    pays = [(0, "A", "X", 5000.0), (1, "B", "X", 6000.0), (2, "X", "P1", 4000.0), (3, "X", "P2", 5000.0)]
    assert net(earlier + pays)["R14"] == ("X", {"T2", "T3", "T4", "T5"})
    assert "R14" not in net(earlier + pays[:3])
    assert "R14" not in net(pays), "senders must be established"


def test_r2_joins_a_case_but_never_opens_one(tmp_path):
    c = db.connect(tmp_path / "r2.db")
    cash = lambda day, i: (f"T{i}", f"2023-05-{day:02d} 12:00:00", "A", "ATM", 100.0, "UK", "Cash Withdrawal")
    abroad = lambda i, day, s: (i, f"2023-05-{day:02d} 09:00:00", s, "P", 50000.0, "UAE", "Cross-border")
    rows = [abroad("X1", 1, "A"), abroad("X2", 9, "A"), abroad("X3", 16, "A"), abroad("X4", 28, "A"), abroad("X5", 9, "B")]
    rows += [cash(10 + i // 2, i) for i in range(5)]
    c.executemany("INSERT INTO transactions VALUES (?,?,?,?,?,'UK pounds','UK pounds','UK',?,?)", rows)
    c.executemany("INSERT INTO labels VALUES (?,1,'x')", [(r[0],) for r in rows])
    c.execute("INSERT INTO country_risk VALUES ('UAE','high','test')")
    rules.run_detection(c, progress=lambda *_: None)
    case_builder.build_cases(c, progress=lambda *_: None)
    assert [r[0] for r in c.execute("SELECT account FROM cases")] == ["A"], "B only has an R2 alert"
    attached = {json.loads(r[0])[0] for r in c.execute("SELECT txn_ids FROM alerts WHERE rule_id='R2' AND case_id IS NOT NULL")}
    assert attached == {"X2", "X3"}, "only the payments within 7 days of the other rule"
    kpi = {n: v for n, v, _ in kpis.compute(c)}
    assert kpi["Alerts without a case"] == 3
    assert kpi["Detection recall"] == 0.7, "an alert without a case catches nothing"
    assert case_builder.build_cases(c, progress=lambda *_: None) == 0, "running again changes nothing"


@pytest.mark.parametrize("key,counts,points", [
    ("near_identical_payments", (4, 5, 7, 20), (20, 35, 65, 65)), ("repeated_cash_deposits", (4, 6, 20), (15, 45, 60)),
    ("repeated_cash_withdrawals", (5, 7, 50), (8, 14, 20)), ("new_countries", (3, 5, 20), (8, 20, 45)),
    ("fan_in", (4, 8, 50), (50, 58, 65))])
def test_stronger_patterns_score_more(key, counts, points):
    assert tuple(scoring.score_case(case_with(**{key: n}))["score"] for n in counts) == points


def test_r7_points_follow_the_amount():
    def score(largest):
        cf = case_with(deposit_sent_on=2)
        cf["facts"][0]["largest"] = largest
        return scoring.score_case(cf)["score"]
    assert [score(x) for x in (100, 2000, 5999, 6000)] == [20, 30, 40, 50]
