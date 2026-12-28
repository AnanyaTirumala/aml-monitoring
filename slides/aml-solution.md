---
marp: true
title: Agentic AI transaction monitoring
paginate: true
size: 16:9
footer: Agentic AI for transaction monitoring
style: |
  /* Green = the system. Red = people. Change the two colours here. */
  :root { --system: #0b5548; --people: #c23b22; --ink: #1b1f1e; --grey: #69716e; --rule: #cfd5d2; }
  section { background: #fff; color: var(--ink); font-family: "Helvetica Neue", Helvetica, Arial, sans-serif;
            font-size: 22px; line-height: 1.42; padding: 46px 64px 56px; place-content: start; }
  h1 { color: #fff; font-size: 66px; line-height: 1.05; letter-spacing: -1.5px; margin: 0 0 26px; }
  h2 { color: var(--ink); font-size: 36px; line-height: 1.15; letter-spacing: -0.7px; margin: 0 0 20px; }
  h3 { color: var(--ink); font-size: 22px; margin: 20px 0 4px; }
  p, ul, ol { margin: 10px 0; }
  ul, ol { padding-left: 22px; }
  li + li { margin-top: 5px; }
  li::marker { color: var(--grey); }
  strong { color: var(--system); }
  em { color: var(--people); font-style: normal; font-weight: bold; }
  table { display: table; width: 100%; border-collapse: collapse; font-size: 19px; line-height: 1.32; margin: 0 0 14px; }
  thead { border-top: 3px solid var(--ink); border-bottom: 1px solid var(--ink); }
  th, td { background: none !important; border: 0 !important; text-align: left; vertical-align: top; padding: 7px 18px 7px 0 !important; }
  th { color: var(--ink); font-size: 0.86em; }
  tr { background: none !important; border: 0; }
  tbody tr { border-bottom: 1px solid var(--rule); }
  footer { color: var(--grey); font-size: 13px; left: 64px; bottom: 22px; }
  section::after { color: var(--grey); font-size: 13px; right: 64px; bottom: 22px; }
  section.title { background: var(--system); color: #fff; place-content: end start; padding-bottom: 74px; font-size: 24px; }
  section.title strong, section.title em, section.title li::marker { color: #fff; }
---

<!-- _class: title -->
<!-- _paginate: false -->
<!-- _footer: "" -->

# Agentic AI for transaction monitoring

**Rules find. AI agents explain. *People decide.***

- **Problem:** monitoring systems raise many alerts, and most are false alarms. Investigators spend their time collecting data instead of judging risk.
- **Solution:** fixed rules find unusual activity. Two AI agents then prepare the evidence and suggest a next step.
- **Limit:** the system never files a report, closes a case or contacts a customer. *A person does that.*

Working prototype (v7), tested on SAML-D, a public dataset of made-up bank transactions.

<!--
Opening line: the AI does the reading and the writing, not the deciding.
SAML-D is synthetic, so no real customer data is used anywhere in this deck.
-->

---

## Two AI agents work between fixed checks

| Part | What it does | What it uses | What it cannot do |
|---|---|---|---|
| Detection rules (code) | Raise alerts using 14 fixed rules | Transactions, country risk list | Decide if a customer is guilty |
| Case builder (code) | Groups alerts into a case and calculates the facts | 30 days of history, linked accounts, profile, past cases, watchlist | Add anything not in the data |
| **Investigator agent (AI)** | Lists evidence for and against suspicion | The case file only | Search the database, use tools or decide |
| Risk score (code) | Gives 0 to 100 points from the facts | Calculated facts only | Be changed by the AI |
| **Recommendation agent (AI)** | Suggests close, ask or escalate, and drafts a summary | Facts, score, investigator's findings | Change the score or act on a case |
| Evidence check (code) | Tests AI claims against the case file | Case file, fixed criteria | Approve a case |
| *Investigator and compliance officer* | Make every decision | Everything above | Approve their own escalation |

Both agents use one open model, **Qwen3-32B**, on a private server, not a public AI service.

<!--
The agents have no tools on purpose: code collects the data, so an agent cannot look up or change anything itself.
Both agents share one model, so the second is not an independent opinion. The independent checks are the fixed code and the people.
SAML-D contains transactions only. Profiles, past cases and watchlists are supported, but were empty in the v7 run.
-->

---

<style scoped>
ol { list-style: none; counter-reset: s; display: flex; gap: 14px; padding: 0; margin: 4px 0 26px; }
ol li { margin: 0; counter-increment: s; flex: 1; border-top: 5px solid var(--system); padding-top: 8px; font-size: 17.5px; line-height: 1.32; }
ol li::before { content: counter(s); display: block; font-size: 34px; font-weight: bold; line-height: 1.1; }
ol li strong, ol li em { display: block; }
ol li:nth-child(n+6) { border-color: var(--people); }
</style>

## Every alert ends with a person's decision

1. **Detect** Rules raise an alert
2. **Build case** Code gathers history and facts
3. **Investigate** Agent lists evidence for and against
4. **Score** Fixed points, 0 to 100
5. **Recommend** Agent suggests a step, code checks it
6. *Review* Investigator closes, asks or escalates
7. *Approve* Compliance approves or rejects

| Suggestion | When it is allowed |
|---|---|
| Escalate | High score (70 or more), a strong pattern such as a network of accounts, or a watchlist link |
| Ask | One specific answer would change the decision |
| Close | Low score, only recently paid payees, and a normal explanation in the file |

- **If an AI claim fails a check:** the agent gets one retry. If it still fails, the claim is flagged for the reviewer.
- **If the AI is unavailable:** the case goes to a person with the facts and score. Nothing is made up.

<!--
Green steps are the system. Red steps are people.
The criteria are fixed in code. The agent only has a real choice between ask and close when both are allowed.
After approval, a person files any report outside this system.
-->

---

## Worked example: money sent through six accounts

**Case C00059** · rapid movement across accounts, and network behaviour

| Step | What happened |
|---|---|
| Detect | One account paid **6 new accounts** a total of **50,272.75**. All six then paid **the same final account**, 42,224.62 in total, within 16 days. Rule R10 raised 5 alerts. |
| Build case | The alerts became one case with 12 linked payments. None of the six had been paid before. |
| Investigate | **For:** money reached one account through several others. **Against:** these could be normal supplier payments. **Missing:** customer profile and payment purpose. |
| Score | **65 out of 100** (medium), all from the network pattern |
| Recommend | **Escalate**, because a network pattern requires it. The evidence check passed. |
| *Decide* | *An investigator reviews the evidence and escalates. A different person in compliance approves.* |

**Why people still matter:** the agent also wrote that a score of 65 "meets the threshold for escalation". The limit is 70. The pattern was the real reason, and the automatic check missed this.

<!--
Everything except the last row is the real v7 output. The human decision was demonstrated on a copy of the database; no real reviewer has decided this case.
The dataset's hidden label confirms this is a laundering pattern called scatter-gather. The agents never see the labels.
The final account also has its own case, C00012, which scored 100.
-->

---

## The system prepares, people decide

| Automated | *Investigator decides* | *Compliance decides* | *Only outside the system* |
|---|---|---|---|
| Raise alerts and build cases | Close a case | Approve an escalation | File a regulatory report |
| Calculate facts and score | Ask for more information | Reject it and send it back | Restrict or close an account |
| Draft evidence and a summary | Escalate to compliance | | Contact the customer |
| Suggest a next step | Add or remove a watchlist account | | |

### How this is enforced

- **Two people:** whoever escalates a case cannot approve it.
- **Reasons:** every decision needs a written reason, which cannot be edited later.
- **No nudging:** the AI's suggestion is shown, but no answer is selected in advance.
- **No shortcut:** the system has no function to file reports, restrict accounts or contact customers.

<!--
The role and two-person checks are in the workflow code as well as on the page, so skipping the page does not skip the check.
-->

---

<style scoped>
table { font-size: 17.5px; }
td, th { padding: 6px 18px 6px 0 !important; }
</style>

## Governance: what is built, and what a bank still needs

| Risk area | Built in the prototype | Still needed for a bank |
|---|---|---|
| Privacy and access | Logins, two roles, masked account numbers, codes in prompts | Bank sign-in, encryption, retention rules |
| Explainability | Claims cite evidence, scores list reasons, exact AI inputs are saved | Review with real investigators |
| Hallucination | Code checks sources, numbers and key facts; failures are flagged | A stronger check of meaning |
| Model and prompt monitoring | 8 fixed tests before use, results by version, warning limits | Live alerts and independent validation |
| Bias and fairness | Error rates by country, payment type and currency | Tests by customer group (not in this data) |
| Audit logging | Linked log that shows tampering, with separate checkpoints | Storage that database users cannot change |
| Agent permissions | No tools or database access; hidden instructions removed | Independent security testing |
| Regulation and data residency | Self-hosted model, approved addresses only, draft map to MAS and PDPA rules | Compliance confirmation and named owners |

**Fairness result:** removing the country points changed 4 of 477 risk bands and no required outcomes. ACH payments had the highest share of missed laundering, 39%, from a small sample of 54.

<!--
Hallucination means the AI states something the data does not support.
The regulation map is docs/controls.md. It is a draft and has not been confirmed by compliance. MAS is the Monetary Authority of Singapore; PDPA is Singapore's personal data law.
Fairness compares payments, not people, because SAML-D has no customer details.
-->

---

<style scoped>
section { padding-top: 34px; }
h2 { margin-bottom: 12px; }
table { font-size: 16.5px; margin-bottom: 12px; }
th, td { padding: 4px 14px 4px 0 !important; }
th:nth-child(1), td:nth-child(1) { width: 24%; }
th:nth-child(2), td:nth-child(2), th:nth-child(3), td:nth-child(3) { width: 15.5%; }
p { font-size: 18px; margin: 0; }
</style>

## Half the cases, with more laundering caught

| Finding cases (all cases, two weeks) | Earlier (v4) | Now (v7) | What it means |
|---|---|---|---|
| False positives | 875 of 950 | **388 of 477** | Normal cases raised by mistake: 56% fewer, still 4 in 5 |
| Precision | 75 of 950 (7.9%) | **89 of 477 (18.7%)** | Cases that contain laundering: about 1 in 5, up from 1 in 13 |
| Recall | 352 of 466 (75.5%) | **380 of 466 (81.5%)** | Laundering payments that ended up in a case |
| Missed risk | 114 of 466 (24.5%) | **86 of 466 (18.5%)** | Laundering payments that no case picked up |
| Automatically enriched | 41 of 41 run | **40 of 40 run** | Cases given AI evidence. The rest were not run |

| AI agents (same 40 cases) | Before (v6) | Now (v7) | What it means |
|---|---|---|---|
| Laundering cases escalated | 13 of 20 | **13 of 20** | The other 7 got "ask", so a person still looks at them |
| Normal cases wrongly escalated | 2 of 20 | **2 of 20** | Extra work for compliance |
| Laundering cases wrongly closed | 0 of 20 | **0 of 20** | The most serious mistake. It did not happen here |
| Normal cases closed | 0 of 20 | **0 of 20** | The AI cleared none, so people must still clear them |
| Evidence check passed | 28 of 40 (70%) | **33 of 40 (83%)** | AI claims matched the case file. The rest were flagged |
| Passed without a retry | 8 of 40 | **16 of 40** | Right the first time |
| Cost per investigated alert | 36 s, 15,734 tokens | **32 s, 13,367 tokens** | Model use only, without staff or server cost |

The 40 cases are 20 with laundering and 20 normal. *Not measured yet:* investigation time, analyst productivity and recommendation acceptance. These need real reviewers.

<!--
Two comparisons, because different versions improved different things. v6 changed detection, so v4 to v7 shows the detection gain. v7 changed the agents and controls, so v6 to v7 on the same 40 cases shows the agent gain.
Precision looks at the cases we raised: how many are real? Recall looks at all the laundering: how much did we find?
The 40 cases were chosen to be half laundering. Among all 477 cases it is about 1 in 5, so do not apply the 40-case results to every case.
Escalation follows fixed criteria in code, so the agents did not find those 13 cases by themselves.
If asked: detection covers 1 to 14 May 2023 in SAML-D, which is synthetic. That period also helped shape the rules, so the result still needs confirming on other data.
-->

---

## Expected benefits, limits and next steps

| Benefit | Evidence so far |
|---|---|
| Fewer cases to review | 950 down to **477** for the same two weeks |
| More laundering caught | 352 up to **380** of 466 payments |
| Faster start for investigators | Evidence, score and draft summary are ready in about **32 seconds** per case. Time saved is *not yet measured*. |
| Easier audits | Every decision has a person, a reason and a saved trail |

### Current limits

- The data is synthetic and has no customer profiles.
- Most agent suggestions are "ask", so people still have to look at every case.

### Next steps

1. **Pilot:** investigators review about 20 cases with and without the AI, to measure time saved and acceptance.
2. **Improve:** target missed patterns. Fan-in payments, where many accounts pay one, are caught only 12 times out of 27.
3. **Prepare for a bank:** compliance review, bank sign-in, encryption and a test on real data.

<!--
Prototype: run "streamlit run app.py". The separate UI deck shows each screen.
-->
