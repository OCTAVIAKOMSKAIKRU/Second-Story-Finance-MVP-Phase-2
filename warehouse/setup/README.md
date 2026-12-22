# Finance warehouse in GCP: setup runbook

**Status: not run.** Nothing below has been created. Every step changes GCP, so each one needs the owner's go-ahead.
Run the steps in order; each ends with a check. Every command is idempotent or fails safely if it was already done.

```
Finance app (server) ──publish──> Pub/Sub topic finance-events ──BigQuery subscription──> finance_raw.events
                                     └─ undeliverable: finance-events-dead                        │
                                                                       Dataform, daily, as the runner account
                                                                                                  ▼
                     finance_core.finance_events → finance_core.finance_sessions → finance_core.finance_users
                                                                     └─→ finance_marts.finance_daily ← dashboard
                                                  finance_assertions.* gate every run (any row = failed)
```

## 0. Decide first (owner)

| Decision | Why | Proposed |
|---|---|---|
| The project | Real Finance data must not share a project with synthetic data (standard S1), and Finance is the most sensitive brand | a new project for Finance only |
| Consent wording | Nothing is sent without consent | built: `CONSENT_TEXT` in `logic/analytics.py`, owner to approve |
| Retention | Standard S6 | raw and events 400 days, sessions 760, marts kept |
| Where the app runs in production | It needs an identity to publish with | unknown |

Then, in your own shell only (never in a committed file):

```bash
export FINANCE_PROJECT="<the Finance project id>"
export REGION="africa-south1"
```

## 1. Budget and APIs

First create a billing budget with alerts for the project (standard C4): Billing → Budgets & alerts.

```bash
gcloud services enable bigquery.googleapis.com pubsub.googleapis.com dataform.googleapis.com \
  secretmanager.googleapis.com --project="$FINANCE_PROJECT"
```

Check: `gcloud services list --enabled --project="$FINANCE_PROJECT"` lists all four.

## 2. Datasets

```bash
bq query --project_id="$FINANCE_PROJECT" --location="$REGION" --use_legacy_sql=false < warehouse/setup/01_datasets.sql
```

Check: `bq ls --project_id="$FINANCE_PROJECT"` shows `finance_raw`, `finance_core`, `finance_marts`, `finance_assertions`.

## 3. The pepper (the secret behind user_key)

Make it and pipe it straight in, so it is never printed, saved to a file or pasted anywhere:

```bash
python -c "import secrets; print(secrets.token_hex(32), end='')" | \
  gcloud secrets create finance-analytics-pepper --data-file=- --replication-policy=user-managed \
  --locations="$REGION" --project="$FINANCE_PROJECT"
```

Keep it for good: a new pepper gives every user a new key, and their history splits in two.

## 4. Landing table

```bash
bq query --project_id="$FINANCE_PROJECT" --location="$REGION" --use_legacy_sql=false < warehouse/setup/02_raw_events.sql
```

## 5. Topic and subscription

```bash
gcloud pubsub topics create finance-events finance-events-dead --project="$FINANCE_PROJECT" \
  --message-storage-policy-allowed-regions="$REGION"
gcloud pubsub subscriptions create finance-events-to-bq --project="$FINANCE_PROJECT" --topic=finance-events \
  --bigquery-table="$FINANCE_PROJECT:finance_raw.events" --use-table-schema --write-metadata \
  --dead-letter-topic=finance-events-dead --max-delivery-attempts=5
gcloud pubsub subscriptions create finance-events-dead-hold --project="$FINANCE_PROJECT" --topic=finance-events-dead
```

The Pub/Sub service agent also needs to publish dead letters and acknowledge the source subscription. The console
offers these grants on the subscription's dead-lettering panel; accept them before step 8.

## 6. Dataset access

Fill in the placeholders of `03_access.sql` in a local copy only (do not commit it), then run it the same way.
Check: `bq show --format=prettyjson "$FINANCE_PROJECT:finance_raw"` lists only the Pub/Sub agent and the runner
besides the owners.

## 7. Identities (no key files, standard S2)

| Identity | Needs | How it signs in |
|---|---|---|
| The Finance app's runtime | `roles/pubsub.publisher` on topic `finance-events`; `roles/secretmanager.secretAccessor` on `finance-analytics-pepper` | the platform's attached service account, never a JSON key |
| Runner `finance-dataform@$FINANCE_PROJECT.iam.gserviceaccount.com` (new) | step 6 grants, and `roles/bigquery.jobUser` on the project | Dataform runs as it |
| Dataform service agent `service-<PROJECT_NUMBER>@gcp-sa-dataform.iam.gserviceaccount.com` | Service Account User and Service Account Token Creator on the runner only (strict act-as mode) | Google-managed |

The runner gets no project-wide Data Editor: it can only write the datasets it builds.

## 8. One test message, then switch the app on

Publish one test message and check it lands before the app sends anything:

```bash
gcloud pubsub topics publish finance-events --project="$FINANCE_PROJECT" --message='{"event_id":"setup-test-1","event_name":"account_created","event_ts":"2026-12-22T10:00:00.000000Z","product":"finance","anonymous_id":"setup-test","user_key":null,"session_hint":null,"consent_version":"setup-test","properties":{}}'
bq query --project_id="$FINANCE_PROJECT" --use_legacy_sql=false \
  "SELECT event_id, event_ts, publish_time, properties FROM finance_raw.events WHERE DATE(publish_time) >= CURRENT_DATE() - 1"
```

**Unverified until this step:** that the subscription writes the app's ISO-8601 `event_ts` into a TIMESTAMP column
and the `properties` object into a JSON column. If the message lands in `finance-events-dead-hold` instead, fix the
column types in `02_raw_events.sql` before going on.

The test row stays (only the subscription writes `finance_raw`) and expires with its partition. Its
`consent_version = 'setup-test'` marks it.

Then give the app, from Secret Manager or the platform's settings and never a file in git:
`SS_ANALYTICS_TOPIC=projects/$FINANCE_PROJECT/topics/finance-events` and `SS_ANALYTICS_PEPPER` (the secret from step 3).
The consent version lives in the code. Install `google-cloud-pubsub` where the app runs. Events flow only for users who
consented.

## 9. Dataform

1. Connect this GitHub repository: Developer Connect (a GitHub App, no token to rotate) is preferred. With a token
   instead: fine-grained, read-only, this repository only, with an expiry, in a global Secret Manager secret that only
   the Dataform service agent can read.
2. Create a Dataform repository in `$REGION`, subdirectory `warehouse/`, running as the runner from step 7.
3. Release configuration: branch `main`, and override `defaultProject` with `$FINANCE_PROJECT` (this public repository
   holds only a placeholder).
4. Dry run first (standard C1): compile, then invoke the actions tagged `finance` once by hand, and record the bytes.
5. Workflow configuration: tag `finance`, daily, after midnight South African time (the balance check reads closed
   days). Add a Cloud Monitoring alert on failed workflow invocations, sent to email.

Check: a run succeeds; every `finance_assertions` view returns no rows; the tables' last-modified time moves after the
scheduled run.

## Undo

Each piece can go on its own, in reverse order: the schedule, the Dataform repository, the subscriptions, the topics,
then the datasets. `bq rm -r` deletes a dataset's data: owner only, and only after deciding about a backup.
