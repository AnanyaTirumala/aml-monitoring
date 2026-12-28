# Agentic transaction monitoring on SAML-D

A prototype that follows one rule throughout: **rules find, agents explain, people decide.**

```text
SAML-D.csv
   ↓  load-saml                     aml/load_saml.py      → tables: transactions, labels (hidden)
1. Fixed rules raise alerts          aml/rules.py          → table: alerts
   ↓
2. Case builder (code)               aml/case_builder.py   → table: cases (case_file JSON)
   ↓
3. Investigator agent (LLM)          aml/agents.py         → cases.findings, agent_runs
   ↓
4. Risk score (fixed rules)          aml/scoring.py        → cases.score
   ↓
5. Recommendation agent (LLM)        aml/agents.py         → cases.recommendation, agent_runs
   ↓
6. Evidence check (code)             aml/evidence_check.py → cases.check_result
   ↓                                 (steps 3–6 run in order by aml/pipeline.py)
7. Investigator decides →            app.py + aml/workflow.py → table: decisions (append-only)
   compliance approves escalations
   ↓
8. Audit log and KPIs                aml/audit.py, aml/kpis.py → table: audit_log (append-only)
```

This is **v7**. It finds the same cases with the same scores as v6, and adds logins, masking, tracing, monitoring and stricter checks. The v6 code is kept in `releases/v6/`. [docs/controls.md](docs/controls.md) maps each control to its requirement.

The system never files a report, restricts an account or contacts a customer. People do that outside it.

---

## 1. Set up on your computer

You need Python 3.10 or newer.

```bash
cd AML
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

`requirements.txt` installs three packages from PyPI: **streamlit** (the review page), **openai** (only its client, used to talk to vLLM; no OpenAI account is needed) and **pytest** (tests). SQLite is built into Python.

Check that everything works on made-up data before downloading anything:

```bash
python -m pytest -q tests
```

---

## 2. Download SAML-D

Kaggle only allows downloads from a signed-in account.

1. Sign in at [kaggle.com](https://www.kaggle.com).
2. Open the [SAML-D dataset page](https://www.kaggle.com/datasets/berkanoztas/synthetic-transaction-monitoring-dataset-aml).
3. Check the licence on the page. At the time of writing it is **CC BY-NC-SA 4.0**: non-commercial use, cite the authors, and share changed versions under the same licence.
4. Click **Download**, about 1 GB, and unzip it.
5. Put `SAML-D.csv` in `data/raw/`:

```bash
mkdir -p data/raw
mv ~/Downloads/SAML-D.csv data/raw/
```

Citation: B. Oztas et al., "Enhancing Anti-Money Laundering: Development of a Synthetic Transaction Monitoring Dataset", IEEE ICEBE 2023.

---

## 3. Load the data

### 3a. Check the columns first

```bash
python -m aml describe data/raw/SAML-D.csv
```

This prints the header and shows which column feeds which field. Columns are matched loosely, so `Sender_account`, `Sender account` and `sender_account` all work. `Is_laundering` and `Laundering_type` go to a separate `labels` table that rules and agents never read.

### 3b. Load into SQLite

```bash
python -m aml load-saml data/raw/SAML-D.csv
```

For each row, the loader:
- joins Date and Time into one timestamp, `YYYY-MM-DD HH:MM:SS`
- gives the row an ID, `T` plus its row number, for example `T00000042`
- writes it to `transactions`, and its labels to `labels`

It then builds indexes on sender, receiver and time. The full file takes a few minutes. To try a slice first:

```bash
python -m aml load-saml data/raw/SAML-D.csv --from 2022-10-07 --to 2022-10-20
```

The database is one file, `data/aml.db`. Use a different file by setting `AML_DB=path/to/file.db`.

### 3c. Check the location names

```bash
python -m aml locations
```

This lists every bank location and its risk level. The default high-risk list is **Mexico, Turkey, Morocco and UAE**, taken from the SAML-D description. If the spelling in your copy differs, or you want a different list, create `data/reference/country_risk.csv`. There's a template in `data/reference.example/`.

---

## 4. Add what SAML-D does not contain

SAML-D has transactions only. Put these CSV files in `data/reference/`, using the templates in `data/reference.example/`:

| File | Contents | Used for |
|---|---|---|
| `customer_profiles.csv` | Account, customer type, occupation, date opened, expected monthly amount | Account age; activity compared with expected |
| `past_cases.csv` | Earlier case reference, account, outcome (`reported` or `closed`) | Links to earlier reported cases |
| `watchlist.csv` | Account, name, list name, reason | Watchlist matches |
| `country_risk.csv` | Location, risk (`high`, `medium`, `low`) | Rule R2 and the score |

Use **made-up** entries only. Never put real people's names on a watchlist.

```bash
python -m aml load-reference
```

You can write profiles only for the accounts you choose to demo. Other accounts show "No customer profile" as missing information, and the two profile-based score rules are skipped for them.

---

## 5. Run steps 1 and 2

### Step 1: rules

```bash
python -m aml detect
```

The rules replay every transaction in time order, keeping a 24-hour window of money in and out for each account:

| Rule | Fires when | Checked |
|---|---|---|
| **R1** money in and out quickly | In 24 hours: at least 20,000 received from at least 5 senders, and at least 90% of it sent on | When money leaves; at most once per account per 24 hours |
| **R2** large payment to a high-risk country | A single payment over 10,000 to a high-risk location. Never opens a case by itself: it joins a case that another rule opened within 7 days | Every payment |
| **R3** near-identical payments (possible structuring) | In 7 days: at least 4 non-cash payments of 2,000 to 10,000, all from different senders, with amounts within about 5% | Each such payment |
| **R4** repeated cash deposits (possible smurfing) | In 7 days: at least 4 cash deposits of 1,000 or more | Each cash deposit |
| **R5** repeated cash withdrawals | In 7 days: at least 5 cash withdrawals | Each cash withdrawal |
| **R6** behaviour change | An account with 10 or more earlier payments pays 3 or more new countries in 7 days | Each non-cash payment |
| **R7** deposit then send | A cash deposit, then within 72 hours nearly the same amount (within 5%) to a new payee | Each first payment to a payee |
| **R8** chain | 3 or more payments in a row, each within 3 days and passing on 80% to 98% | Same |
| **R9** shared payees | Two accounts both pay the same 2 or more new accounts | Same |
| **R10** same start and end | Money goes from one account to another through 2 or more accounts | Same |
| **R11** layered fan-out | 2 or more payees of one account each split the money between 2 or more new accounts | Same |
| **R12** fan-in | In 10 days: 4 or more accounts that already make other payments each pay the same account for the first time, 2,000 or more each | Same |
| **R13** layered fan-in | 2 or more accounts each receive money from new senders, then pay the same account for the first time, within 14 days | Same |
| **R14** gather then scatter | An account is paid by 2 or more new senders, then pays 2 or more new payees, within 14 days | Same |

R6 to R14 (`aml/network.py`) need history to know which payees and countries are new. They stay silent for the first 28 days of loaded data. Load about 8 weeks of earlier payments and use them only as history:

```bash
export AML_DB=data/aml-v7.db
python -m aml load-saml data/raw/SAML-D.csv --from 2023-03-06 --to 2023-05-14
python -m aml load-reference
python -m aml detect --from 2023-05-01
python -m aml build-cases
```

R6 to R11 were designed on 2–30 December 2022 and checked on 3–31 March 2023. R12 to R14 were designed on 2 December 2022 – 28 February 2023 and checked on 1 March – 23 August 2023. From 2 December 2022 to 23 August 2023:

| | R1 to R11, R2 opens cases | R1 to R14, R2 only supports |
|---|---|---|
| Cases | 16,006 | 7,878 |
| Cases with laundering | 7.5% | 17.8% |
| Laundering transactions caught | 74.1% | 83.7% |

The network rules (R8 to R14) are almost never wrong here. R12 and R14 depend on the paying accounts having made other payments before. In SAML-D the customers of ordinary shops almost never have, which makes these rules look far better than they would on real data. SAML-D is synthetic, so expect many more false alarms on real bank data.

R3 to R5 were chosen by comparing candidate rules with the labels for 7–20 October 2022, then checked on 4–17 November 2022:

| Rule | Accounts flagged, Oct / Nov | Truly laundering, Oct / Nov | Laundering transactions caught, Oct / Nov |
|---|---|---|---|
| R3 | 26 / 22 | 22 / 16 | 150 / 114 |
| R4 | 28 / 23 | 9 / 5 | 46 / 24 |
| R5 | 165 / 190 | 8 / 10 | 55 / 63 |

R1 to R5 together catch 55% of labelled laundering transactions in October and 50% in November. Because the labels helped choose the rules, report results on dates that were not used here. Known limit: R3 also flags a business whose customers all pay the same fixed price.

Thresholds are in `aml/config.py`. SAML-D's amounts may need different thresholds: if you get far too many or too few alerts, change them and run `detect --reset`.

### Step 2: case builder

```bash
python -m aml build-cases
```

For each case, the case builder:
1. **Merges** alerts on the same account within 7 days into one case.
2. **Gathers** 30 days of the account's history (up to 200 transactions), plus its profile, past cases and watchlist results.
3. **Builds the graph:** accounts within 2 transfers, using the same SQLite tables (no graph database).
4. **Calculates facts** with IDs `F1`, `F2` and so on: money received, number of senders, money sent on, share sent on, time held, new payees, account age, amount compared with expected, money sent to high-risk countries, links to reported cases, watchlist matches, and senders who also paid other accounts. Each fact lists its sources.
5. **Sets the priority** with a fixed rule: high, medium or low.

The score (section 7) is also set now, and accounts scoring above 80 are proposed for the dynamic watchlist (section 8). R3, R4 and network cases get high priority.

The result is one JSON case file per case in `cases.case_file`.

### Choose your demo accounts

```bash
python -m aml suggest-cases -n 10
```

This lists cases that contain labelled laundering and cases that don't, with the SAML-D pattern names. It reads the labels to help you choose; the agents never see them. Pick one suspicious case and one normal look-alike, add profiles for both accounts, then run:

```bash
python -m aml load-reference
python -m aml build-cases --rebuild
```

---

## 6. Set up the model server (vLLM)

Follow NSCC's own instructions for requesting a GPU, environments, storage and network access. The steps below are what this project needs from that setup.

### 6a. Choose a model

The investigator is the hardest job: it reads a long case file, cites sources and must not invent facts. Use the strongest model that fits your GPU.

| GPU memory | Suggested model (Hugging Face name) | Notes |
|---|---|---|
| 40 GB A100 | `Qwen/Qwen3-32B-AWQ` (default) | 4-bit, about 19 GB, leaving room for 32k-token case files |
| 80 GB A100/H100 | `Qwen/Qwen2.5-72B-Instruct-AWQ` | 4-bit 72B |
| 2 × 80 GB | `meta-llama/Llama-3.3-70B-Instruct` | Full precision. Requires accepting Meta's licence on Hugging Face. |

Llama 70B doesn't fit well on one 40 GB card: compressed, its weights alone take about 40 GB, leaving no room for the case file. Newer open models may suit you better. Compare them with `evaluate` (section 9) rather than relying on rankings.

### 6b. Install vLLM and download the model

Do this in a Python environment on the server:

```bash
pip install vllm "huggingface_hub[cli]"

# Download once to a folder with enough space (about 20 GB for the default model).
# If compute nodes have no internet, do this on a node that does.
huggingface-cli download Qwen/Qwen3-32B-AWQ --local-dir /path/to/models/Qwen3-32B-AWQ
```

Gated models such as Llama need a Hugging Face token. Run `huggingface-cli login` yourself and paste your token. Never put it in this project's files.

### 6c. Start the server

Choose a long random key first, so other users of the shared machine can't use your server:

```bash
export AML_LLM_API_KEY=$(python -c "import secrets; print(secrets.token_hex(16))")
echo $AML_LLM_API_KEY      # keep this; you need it on your computer too

vllm serve /path/to/models/Qwen3-32B-AWQ \
  --served-model-name Qwen/Qwen3-32B-AWQ \
  --max-model-len 32768 \
  --gpu-memory-utilization 0.90 \
  --host 0.0.0.0 --port 8000 \
  --api-key "$AML_LLM_API_KEY"
```

- `--served-model-name` must match `AML_INVESTIGATOR_MODEL`.
- If loading fails with out-of-memory errors, lower `--max-model-len` to `16384`.

When the server is ready, it prints `Application startup complete`.

### 6d. Connect from your computer

If the GPU node isn't directly reachable, open an SSH tunnel. Use the host names from NSCC's instructions:

```bash
ssh -N -L 8000:<gpu-node-name>:8000 <your-user>@<nscc-login-host>
```

Then, in the terminal where you run this project:

```bash
export AML_LLM_BASE_URL=http://localhost:8000/v1
export AML_LLM_API_KEY=<the key from 6c>
export AML_INVESTIGATOR_MODEL=Qwen/Qwen3-32B-AWQ
python -m aml check-model
```

`check-model` should print `OK` for both agents. You can also run this whole project on the server itself; then use `http://localhost:8000/v1` there.

### Settings

| Variable | Default | Meaning |
|---|---|---|
| `AML_LLM_BASE_URL` | `http://localhost:8000/v1` | Model server address |
| `AML_LLM_API_KEY` | `not-set` | The key from 6c |
| `AML_INVESTIGATOR_MODEL` | `Qwen/Qwen3-32B-AWQ` | Model for step 3 |
| `AML_RECOMMENDER_MODEL` | same as investigator | Model for step 5; can be smaller |
| `AML_INVESTIGATOR_BASE_URL`, `AML_RECOMMENDER_BASE_URL` | `AML_LLM_BASE_URL` | Use two servers, one per agent |
| `AML_LLM_TIMEOUT` | `180` | Seconds before a call fails |
| `AML_LLM_DISABLE_THINKING` | `1` | Turns off Qwen3's hidden reasoning, for faster and cleaner JSON. Set to `0` for servers that reject the setting. |
| `AML_DB` | `data/aml.db` | SQLite file |
| `AML_USERS_DB` | `data/users.db` | Logins, kept apart from the cases |
| `AML_CHECKPOINT_DIR` | `audit_checkpoints/` | Where the latest audit hash is saved outside the database |

**Approved addresses.** Case data is sent only to hosts in `APPROVED_MODEL_HOSTS` in `aml/config.py`: this computer by default. Any other address is refused and logged, redirects are not followed, and proxy settings are ignored. Other hosts must use `https`. The list can't see where an SSH tunnel ends.

---

## 7. Run steps 3 to 6

```bash
python -m aml prompt-test                  # once for each new prompt or model, about 5 minutes
python -m aml investigate --limit 5        # highest priority first
python -m aml investigate --case C00012    # one case
python -m aml investigate --case C00012 --force   # run a case again
```

`investigate` refuses to run until the current prompts and model have passed `prompt-test`. It uses 8 fixed cases, two of them with an instruction hidden in the payment data. Every answer must be valid and allowed by the criteria, and at least half must pass the evidence check. `--allow-untested` skips this and is logged.

**What the model sees.** Account numbers are replaced with codes such as `ACC001`, and answers are translated back. Watchlist names are not sent. Text that looks like an instruction to the model is removed, and the reviewer sees a warning.

For each case, `aml/pipeline.py`:

1. **Investigator agent (step 3):** sends a compact case file with facts, up to 120 transactions, the graph and records. The model returns evidence for and against suspicion, a pattern name and missing information, citing IDs. It can't query the database or call tools.
2. **Evidence check (step 6):** code confirms that every cited ID exists and every number appears in the cited items. IDs, rule names and account numbers are not treated as amounts, but must exist in the case file. A claim that a payee is new, or was paid before, is flagged when the payee fact says the opposite for every payee. Fixed rules also flag claims that contradict the facts on account age, a missing profile, or the direction of money, such as "money was sent out" when none was. It also blocks guilt wording such as "criminal". On failure, the agent is asked once more, with the problems listed.
3. **Risk score (step 4):** fixed points calculated from the facts only, never from the AI's text:

   | Reason | Points |
   |---|---|
   | At least 90% sent on | +30 |
   | Account less than 90 days old | +15 |
   | At least 10 times expected activity | +20 |
   | Money sent to a high-risk location | +15 |
   | Linked to a reported past case | +20 |
   | Near-identical payments (R3) | +20 for 4 payments, then +15 each, at most 65 |
   | Repeated cash deposits (R4) | +15 for 4 deposits, then +15 each, at most 60 |
   | Repeated cash withdrawals (R5) | +8 for 5 withdrawals, then +3 each, at most 20. Kept low because about 95% are false alarms |
   | Network pattern (R8 to R14) | +50 each, then +2 for every payment above 4, at most 65 |
   | Deposit then send (R7) | +20, 30, 40 or 50 when the largest payment is at least 0, 2,000, 4,000 or 6,000. Replaces the "90% sent on" points |
   | Behaviour change (R6) | +8 for up to 4 payments to new countries, then +12 each, at most 45 |
   | Watchlist match | +30 |

   The total is capped at 100. High is 70 or more, Medium 40 or more. The score is versioned as `score-v4`. The grading was set on 2 December 2022 – 28 February 2023 and checked on 1 March – 23 August 2023.
4. **Recommendation agent (step 5):** receives the facts, the score and the findings. It returns close, ask or escalate, with reasons for and against and a draft summary. It can't change the score. It must follow these criteria, which `aml/policy.py` works out in code:

   | Answer | When |
   |---|---|
   | **Escalate** | Score is 70 or more, or an R3, R4 or network (R8 to R14) pattern, or a link to a watchlisted account |
   | **Ask** | Not escalate, and one specific answer would change the decision. The agent must write that question. |
   | **Close** | Score is below 40, nothing above applies, no R7 pattern, every payee was also paid in the 30 days before the alert, and the file shows a normal explanation |

   An answer that breaks the criteria is sent back once, then flagged.
5. **Evidence check again**, with one retry. Claims that still fail are kept, flagged ⚠️ and listed in a warning.
6. The case becomes `ready_for_review`.

If the model server can't be reached or returns bad output twice, the case becomes `needs_manual_review`. The investigator sees the facts and score with a warning; there are no made-up answers. Every call is saved in `agent_runs`, with model, prompt version, time, tokens and raw output, including answers that failed. Answers are limited to 4,000 tokens (`AML_LLM_MAX_TOKENS`), 8 cited IDs per claim and 15 for the summary.

**Tracing an answer.** The exact prompts and case file of every call are saved with their hashes, the code version, the settings and the server address:

```bash
python -m aml trace --case C00012          # which input produced which answer, and whether it still matches
python -m aml trace --case C00012 --full   # also print the prompts
```

The 30-day close rule was found on 1–14 May 2023 and checked on all other dates from 2 December 2022 to 23 August 2023: laundering cases that may be closed fell from 138 to 9, and normal ones from 9,149 to 4,321. Case files built before this rule must be rebuilt (`build-cases --rebuild`) before a case can be closed.

---

## 8. Step 7: people decide

Create a login for each person first. You are asked for the password, which must have at least 12 characters:

```bash
python -m aml user add ana --name "Ana" --role investigator
python -m aml user add ravi --name "Ravi" --role compliance
python -m aml user list          # also: user disable <username>, user password <username>
streamlit run app.py
```

This opens `http://localhost:8501`.

1. **Sign in.** Your name and role come from your login. Sessions end after 30 minutes without activity. Five wrong passwords lock a login for 15 minutes.
2. **Investigator:** open a case and review the summary, facts and score, transactions, money-flow graph, records and history. Choose **close**, **ask for more information** or **escalate**, with a reason of at least 10 characters.
3. **Compliance officer:** sees escalated cases and chooses **approve** or **reject**, with a reason. The person who escalated a case can't approve it. `aml/workflow.py` checks this too, so it holds outside the page.
4. **Approve** sets the case to *approved for report*. Filing the report happens outside the system.

The agent's suggestion is shown, but no decision is chosen in advance. Account numbers show only the last four digits; **Show full account numbers** and **Export this case** are written to the audit log, as are sign-ins and opened cases.

### Dynamic watchlist

An account whose own case scores **above 80** is proposed on the **Watchlist** page. Points for links to watchlisted accounts don't count towards this, so accounts can't push each other onto the list. A proposal has no effect until an investigator confirms it with a reason. After that, linked accounts gain 30 points. The limit is `WATCHLIST_SCORE` in `aml/config.py`.

```bash
python -m aml watchlist                                               # list
python -m aml watchlist --confirm C00012 --user ana --reason "..."   # or --reject
python -m aml watchlist --remove 1234567890 --user ana --reason "..."
python -m aml build-cases --rebuild                                   # update cases not yet investigated
```

The **KPIs**, **Monitoring** and **Audit log** pages are in the sidebar. The labels are never shown in the app.

---

## 9. Step 8: KPIs, audit and model comparison

```bash
python -m aml kpis           # precision, recall, missed risk, acceptance rate, time, tokens
python -m aml monitor        # pass rate, invalid JSON, answers, time and tokens by version, with warnings
python -m aml fairness       # error rates by country, payment type and currency (reads the hidden labels)
python -m aml verify-audit   # checks the hash-chained audit log and its saved checkpoints
python -m aml status         # row counts and case statuses
```

KPIs that need the truth use the hidden labels. A case counts as truly suspicious if any of its alerted transactions is labelled laundering.

Someone with full access to the database could rewrite the whole audit log with a new, valid chain. So the latest hash is also added to `audit_checkpoints/<database name>.jsonl`, and `verify-audit` compares the two. This only protects you if that folder is somewhere database users can't write; set `AML_CHECKPOINT_DIR`. If you rename a database, pass its file with `verify-audit --checkpoints <file>`.

Warning limits for `monitor` are in `MONITOR_LIMITS` in `aml/config.py`. SAML-D has no customer details, so `fairness` compares payments, not people.

### Compare models

Run each model on the same labelled cases, without changing any case:

```bash
python -m aml evaluate --cases 20 --models "Qwen/Qwen3-32B-AWQ"
python -m aml evaluate --cases 20 --models "Qwen/Qwen3-32B-AWQ@http://localhost:8000/v1,other-model@http://localhost:8001/v1"
```

It prints how often each model escalated suspicious cases and closed normal ones, how often its claims passed the evidence check, and seconds per case. The full results go to `reports/eval-*.csv`.

---

## 10. Where everything is stored

| What | Where | Can it be changed? |
|---|---|---|
| Downloaded data | `data/raw/SAML-D.csv` | It's your copy |
| Transactions | `data/aml.db` → `transactions` | Reloaded only with `--replace` |
| Answers (labels) | `data/aml.db` → `labels` | Read only by KPIs, evaluation and `suggest-cases` |
| Profiles, past cases, watchlist, country risk | `data/reference/*.csv` → tables of the same name | Edit the CSV, then `load-reference` |
| Rule windows | In memory during `detect` | Rebuilt each run |
| Alerts | `alerts` | `detect --reset`, only before any decision |
| Case files, findings, scores, recommendations, checks | `cases` (JSON columns) | Rebuilt by the pipeline |
| Money-flow graph | Inside each case file, built from `transactions` | Rebuilt with the case |
| Agent calls | `agent_runs` | Kept |
| Exact prompts and case files sent | `agent_inputs` | **Append-only**, stored once per hash |
| Prompt tests | `prompt_tests` | Kept |
| Logins | `data/users.db` | With `python -m aml user` |
| Audit checkpoints | `audit_checkpoints/*.jsonl` | Only added to |
| Watchlist proposals | `watchlist_proposals`; confirmed accounts are copied to `watchlist` | By an investigator, with a reason |
| Decisions | `decisions` | **Append-only**; the database blocks edits and deletes |
| Audit log | `audit_log` | **Append-only and hash-chained**; `verify-audit` detects edits |
| Model comparisons, fairness | `reports/` | Kept |

---

## 11. Try it with made-up data

`tests/make_sample.py` writes a small, **made-up** file in SAML-D's format: a suspected mule account, a normal café look-alike and background activity. It's for testing and practice only; it isn't SAML-D.

```bash
python tests/make_sample.py data/sample
export AML_DB=data/sample/sample.db AML_REFERENCE_DIR=data/sample/reference
python -m aml load-saml data/sample/SAML-D-sample.csv
python -m aml load-reference
python -m aml detect
python -m aml build-cases
python -m aml prompt-test      # needs the model server
python -m aml investigate      # needs the model server; otherwise cases go to manual review
streamlit run app.py
```

---

## 12. Decisions made, and alternatives

| Decision | Chosen | Alternatives |
|---|---|---|
| Database | **SQLite**, one file, built into Python | DuckDB for faster analysis of all 9.5 million rows; PostgreSQL for several users |
| Graph | Built per case with SQL queries | NetworkX; Neo4j for large networks |
| Model connection | OpenAI-compatible API, working with vLLM, Ollama or hosted APIs | A provider's own SDK |
| Model server | vLLM | Ollama, which is simpler but slower with many cases |
| Default model | Qwen3-32B in 4-bit, to fit a 40 GB A100 | See section 6a |
| When the model fails | Case goes to a person; no made-up answers | Simulated answers for demos (not built) |
| Agent tools | None; agents only read the case file | Read-only lookup tools (more flexible, harder to control) |
| Score | Fixed points from facts | A trained model, which could go on your roadmap |
| Review page | Streamlit | Flask or a command-line tool |

---

## Project files

```text
aml/config.py          settings and thresholds
aml/db.py              SQLite tables
aml/load_saml.py       CSV → SQLite
aml/reference.py       profile, past case, watchlist and country risk CSVs
aml/rules.py           step 1
aml/network.py         step 1, rules R6 to R14
aml/case_builder.py    step 2
aml/agents.py          steps 3 and 5: prompts and output checks
aml/llm.py             model server connection
aml/scoring.py         step 4
aml/evidence_check.py  step 6
aml/pipeline.py        runs steps 3–6 in order
aml/policy.py          criteria for close, ask and escalate
aml/workflow.py        step 7: decisions
aml/watchlist.py       step 7: dynamic watchlist
aml/audit.py           step 8: audit log
aml/kpis.py            step 8: KPIs
aml/evaluate.py        model comparison
aml/auth.py            logins, roles and sessions
aml/privacy.py         account codes, masking, removal of hidden instructions
aml/prompt_tests.py    fixed cases that prompts must pass (prompt_cases.json)
aml/monitor.py         agent behaviour by version, with warnings
aml/fairness.py        error rates by country, payment type and currency
aml/cli.py             commands (python -m aml --help)
app.py                 review page
run_aspire_v7.pbs      ASPIRE job for v7 (run_aspire_real.pbs is v6)
docs/controls.md       controls, requirements, evidence and owners
releases/v6/           the v6 code
tests/                 made-up sample and tests
```
