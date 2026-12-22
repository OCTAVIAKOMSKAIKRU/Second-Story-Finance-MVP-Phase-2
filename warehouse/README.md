# Second Story Finance warehouse

A Dataform project that turns Finance product events into sessions, users and a daily table for the Finance dashboard.
It is separate from every other brand: its own landing table, datasets, checks and GCP project. It reads nothing else.

**Consent:** the app asks before sending anything (equal Yes and No, off by default), stores each answer append-only in its own `consent_log` table, and lets the user change it in Vault. A new `CONSENT_VERSION` in `logic/analytics.py` asks everyone again.

**Status:** compiles, and the compiled SQL was checked read-only in BigQuery on synthetic events written inline
(2026-12-22). Not deployed: no dataset, topic or schedule exists. The app's publisher is built and switched off.

## What it holds, and what it never holds

The Finance ledger (bank lines, balances, payers, income) stays in the app's MySQL database. The warehouse receives
product events only: an event name, a few counts or fixed words, a pseudonymous `user_key`, and a random
`anonymous_id` per session. Never an amount, a description, a payer, a category the user typed, a file name, a
username or an account number.

The allow-list is enforced twice: the app refuses anything else (`2sc_finance_mvp/tests/test_analytics.py`), and
`assert_finance_events` fails the run if an unexpected property key ever lands. `finance_events` copies only the allowed
fields, so an unexpected value goes no further than `finance_raw`.

## Layout

| Dataset | Table | Built as | One row per | Retention |
|---|---|---|---|---|
| `finance_raw` | `events` | written by the Pub/Sub subscription only | message | 400 days |
| `finance_core` | `finance_events` | incremental, merged on `event_id` | event | 400 days |
| `finance_core` | `finance_sessions` | incremental, merged on `session_id` | session: 30 minutes without an event ends it | 760 days |
| `finance_core` | `finance_users` | full rebuild from sessions | `user_key` | follows sessions |
| `finance_marts` | `finance_daily` | full rebuild | local day (Africa/Johannesburg) | kept: counts only, no keys |
| `finance_assertions` | `assert_finance_events`, `assert_finance_balance` | assertions | problem found | 30 days |

| Path | What |
|---|---|
| `workflow_settings.yaml` | settings and vars. `defaultProject` is a placeholder; the real one is set in GCP |
| `includes/finance.js` | the event list: stage and allowed keys per event. Must match the app (`tests/test_warehouse_events.py`) |
| `definitions/` | `sources/`, `core/`, `marts/`, `assertions/` |
| `setup/` | the GCP runbook and its SQL. Nothing in it has been run |

## Events

| event_name | stage | properties |
|---|---|---|
| account_created | activation | none |
| statement_saved | activation | `lines_saved`, `duplicates_skipped`, `months` |
| line_relabelled | engagement | none |
| rule_remembered | engagement | `source` (`reconcile`, `income_prompt`), `lines_relabelled` |
| receipt_matched | engagement | none |
| income_answered | intent | `answer` (`yes`, `no`) |

To add one: add it to `EVENTS` in `2sc_finance_mvp/logic/analytics.py` and in `includes/finance.js`, then run the tests.

## Checks (every run)

- `assert_finance_events`: unique `event_id`; required fields; product is finance; every name known; no property key
  outside the allow-list; whole, non-negative counts; fixed words only.
- `assert_finance_balance` (closed days in the lookback window): every event is in exactly one session (1% allowance
  for sessions crossing midnight), and statements in `finance_daily` equal `statement_saved` events. A statement saved
  just after midnight in a session that began before it counts on the session's day: check that first if it fails.

## Compile and test

```bash
cd warehouse && npx --yes @dataform/cli@3.3.0 compile .
```

Needs Node 24.15 or later and touches no GCP. CI runs it on every change to `warehouse/`
(`.github/workflows/warehouse.yml`). From `2sc_finance_mvp/`: `python -m pytest tests/test_warehouse_events.py`.

## Decisions (2026-12-22)

- Finance sends events only, never ledger data.
- Finance has its own project, datasets and landing table; it shares no table with another brand.
- No outcome stage yet: one is added only when the app records an outcome.
- Retention values above are proposals until the owner confirms them (setup step 0).

## Unknown

- How a user asks for the counts already sent to be deleted (the app has no request route yet).
- The Finance project, the app's production identity and the runner account (setup steps 0 and 7).
- Whether the Pub/Sub subscription writes `event_ts` and `properties` into TIMESTAMP and JSON as expected: setup step 8.
