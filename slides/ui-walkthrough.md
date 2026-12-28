---
marp: true
title: AML case review - prototype walkthrough
paginate: true
size: 16:9
footer: Prototype walkthrough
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

# Prototype walkthrough

**One case, from the queue to compliance approval**

- **Case followed:** C00059, money moving through six accounts
- **Data:** v7 results on SAML-D, a public dataset of made-up transactions
- *Demo users:* the two decisions shown were made on a copy of the results, to show the screens

<!-- The demo decisions are not in the v7 results, so they do not affect the KPIs. -->

---

## Sign in

- Each person has their own login.
- The login sets their **name and role**.
- Five wrong passwords lock it for 15 minutes.

![bg right:67% fit](images/01-sign-in.png)

<!-- The name and role on each decision come from the login, not from typing. -->

---

## Case queue

- Highest-priority cases come first.
- Each row shows the **score** and the **agent's suggestion**.
- Account numbers show only the last four digits.

![bg right:67% fit](images/02-case-queue.png)

<!-- The investigator sees cases waiting for review by default. -->

---

## Case summary

- The top shows score, priority and suggestion.
- Below are the alerts and a **draft summary** written by AI.
- Showing full account numbers is logged.

![bg right:67% fit](images/03-case-summary.png)

<!-- The page states which parts are written by AI and which are calculated by code. -->

---

## Evidence for and against

- The agent gives **both sides**.
- Each claim lists its **source IDs**.
- Missing information is listed too.

![bg right:67% fit](images/04-evidence.png)

<!-- Known small issue: the missing-information list repeats, because the agent copies the items the system already lists. -->

---

## Facts and score

- Facts are calculated by code, not AI.
- The score shows **where every point came from**.
- Unknown items say *unknown*.

![bg right:67% fit](images/05-facts-score.png)

<!-- All 65 points come from rule R10: money reached one account through several others. -->

---

## Transactions

- The payments behind the alert.
- **out:** paid by this account.
- **linked:** paid between other accounts in the pattern.

![bg right:67% fit](images/05b-transactions.png)

<!-- Six payments go out, then six linked payments all reach the account ending 4712. -->

---

## Money flow

- Shows who paid whom, within two steps of the account.
- Labels show the total and the number of payments.

![bg right:67% fit](images/06-money-flow.png)

<!-- The graph is taller than the screen. Scroll to see the rest. -->

---

## Investigator decides

- *A person chooses* close, ask or escalate.
- Nothing is selected in advance.
- A written reason is required.

![bg right:67% fit](images/07-investigator-decision.png)

<!-- The option shown was selected by the demo user. -->

---

## Compliance approves

- *A second person* approves or rejects.
- They see who escalated the case, and why.
- Any report is filed **outside** the system.

![bg right:67% fit](images/08-compliance-decision.png)

<!-- The person who escalated the case cannot approve it. -->

---

## Watchlist

- Accounts scoring above 80 are **proposed**.
- *An investigator confirms* or rejects each one.
- Until then, a proposal has no effect.

![bg right:67% fit](images/11-watchlist.png)

<!-- 15 accounts are waiting in the v7 results. -->

---

## KPIs

- Precision, recall and missed risk.
- Evidence check pass rate, time and tokens.
- Decision KPIs stay empty until people make decisions.

![bg right:67% fit](images/09-kpis.png)

<!-- This screenshot was taken before the demo decisions. -->

---

## Monitoring

- Agent behaviour by **model, prompt and code version**.
- Warnings appear when limits are passed.
- New prompts must pass fixed tests first.

![bg right:67% fit](images/10-monitoring.png)

<!-- All 8 prompt tests gave a valid, allowed answer. Six also passed the evidence check; the minimum is half. -->

---

## Audit log

- Sign-ins, opened cases and decisions are recorded.
- Entries are **linked**, so a changed entry is detected.
- Both demo decisions are listed.

![bg right:67% fit](images/12-audit-log.png)

<!-- Saved checkpoints outside the database help detect a fully rewritten log. -->
