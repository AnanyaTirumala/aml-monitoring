# Controls and requirements

**Status: draft. No mapping here has been confirmed by compliance.** This table is a starting point for their review, not legal advice or a statement that the system complies. It covers a prototype on synthetic data (SAML-D).

- **Checked** in the last column means the requirement was found in the sources below. It does not mean compliance agreed.
- **To confirm** means the exact paragraph could not be read. The MAS website was down for maintenance when this was written on 28 December 2026.
- Every owner still has to be assigned.

## Table

| Control | What it does | Requirement | Evidence | Owner | Reference |
|---|---|---|---|---|---|
| Transaction rules R1 to R14 | Find unusual activity for review | MAS Notice 626: ongoing monitoring | `aml/rules.py`, `aml/network.py`; README section 5 | To be assigned | To confirm |
| People decide, reports filed outside | The system never files a report or closes a case by itself | MAS Notice 626: suspicious transaction reporting; MAS AI guidelines: human oversight | `aml/workflow.py`; `test_a_model_that_obeys_an_attack_is_still_caught` | To be assigned | Notice 626 to confirm; AI guidelines checked |
| Four-eyes approval | One person escalates, another approves | MAS Notice 626 paragraph 15: internal policies and controls | `aml/workflow.py`; `test_roles_and_four_eyes_hold_without_the_page` | To be assigned | To confirm |
| Append-only decisions and audit log, saved checkpoints | Show who did what, and detect a rewritten log | MAS Notice 626: record keeping, and paragraph 15: audit | `aml/audit.py`; `python -m aml verify-audit`; `test_a_rewritten_log_is_detected` | To be assigned | To confirm |
| Exact prompts and case files saved | Trace any answer to its input, code and model | MAS AI guidelines: life cycle controls | `agent_inputs`; `python -m aml trace`; `test_every_call_can_be_traced_to_its_input` | To be assigned | Checked |
| Logins, roles, session limits | Only authorised people see cases | PDPA section 24: protection | `aml/auth.py`; login tests in `tests/test_controls.py` | To be assigned | Checked |
| Masked account numbers, codes in prompts | Limit who and what sees account numbers | PDPA section 24: protection | `aml/privacy.py`; `test_no_account_number_reaches_the_model_and_answers_are_translated_back` | To be assigned | Checked |
| Sign-ins, opened cases and exports logged | Show who looked at what | PDPA section 24: protection | `app.py`; `test_review_page` | To be assigned | Checked |
| Approved model addresses | Case data goes only to listed hosts | PDPA section 26: transfer outside Singapore; section 24 | `aml/llm.py`; `test_model_address` | To be assigned | Checked |
| Evidence and meaning checks | Flag claims the case file does not support | PDPA section 23: accuracy; MAS AI guidelines: testing | `aml/evidence_check.py`; meaning tests | To be assigned | Section 23 to confirm |
| Prompt tests before use | A changed prompt or model must pass fixed cases | MAS AI guidelines: selection and testing, change management | `aml/prompt_tests.py`; `prompt_tests` table | To be assigned | Checked |
| Hidden instructions removed and tested | Case data cannot steer the model unnoticed | MAS AI guidelines: cybersecurity | `aml/privacy.py`; guardrail tests | To be assigned | Checked |
| Monitoring with warning limits | Notice when the agents get worse | MAS AI guidelines: monitoring | `aml/monitor.py`; Monitoring page | To be assigned | Checked |
| Fairness report | Compare error rates between groups of payments | MAS AI guidelines: to be matched by compliance | `aml/fairness.py`; `reports/fairness-*.csv` | To be assigned | To confirm |

## Known gaps

| Gap | Why it matters |
|---|---|
| Retention periods and deletion are not built | PDPA section 25 limits how long personal data is kept, while AML record keeping sets a minimum. Compliance must set both. |
| Logins are local to one computer | A bank needs its own sign-in system, with access removed when people leave |
| Files and databases are not encrypted by this project | Relies on the computer's disk encryption and file permissions |
| Anyone who can edit the code or files can bypass the controls | Needs server permissions and reviewed releases |
| Checkpoints are saved next to the database by default | They only help if stored where database users cannot write |
| The address list cannot see through an SSH tunnel | "localhost" may lead to another machine |
| Fairness covers payments, not people | SAML-D has no nationality, age or similar customer details |
| No independent validation, model inventory entry or materiality rating | The MAS AI guidelines cover these for the whole institution |
| A second model that reviews summaries | Not built. It should only raise flags. |

## Dates

- **MAS Notice 626** (prevention of money laundering, banks): current version issued 28 March 2024, last revised 30 June 2025.
- **MAS Guidelines on AI Risk Management**: issued 7 October 2026. Oversight, inventory and materiality apply from 7 October 2027; life cycle controls and capability from 7 October 2028.

## Sources

- [MAS Notice 626](https://www.mas.gov.sg/regulation/notices/notice-626), [2025 amendment](https://www.mas.gov.sg/-/media/amld-amendments---30-june-2025/mas-notice-626-amendment--new.pdf) and [guidelines to the notice](https://www.mas.gov.sg/-/media/amld-amendments---30-june-2025/guidelines-to-mas-notice-626.pdf)
- [MAS Guidelines on AI Risk Management](https://www.mas.gov.sg/-/media/mas-media-library/regulation/guidelines/bd/guidelines-on-artificial-intelligence-risk-management-for-financial-institutions/guidelines-on-artificial-intelligence-risk-management.pdf), with summaries by [Allen & Gledhill](https://www.allenandgledhill.com/sg/publication/articles/34686/mas-publishes-ai-risk-management-guidelines-setting-out-supervisory-expectations-on-responsible-ai-adoption) and [Linklaters](https://www.linklaters.com/insights/publications/2026/november/mas-finalises-guidelines-on-ai-risk-management-for-financial-institutions)
- PDPA: [PDPC on the data protection obligations](https://www.pdpc.gov.sg/Overview-of-PDPA/The-Legislation/Personal-Data-Protection-Act/Data-Protection-Obligations) and [IAPP overview](https://iapp.org/news/a/the-personal-data-protection-framework-in-singapore)
