# Finance app on GCP: deployment runbook

**Status: not run.** Nothing below exists in GCP. Every step changes GCP or the database, so each needs the owner's
go-ahead, and the IAM details (project, accounts, roles) are confirmed with the owner at step 0, not assumed here.

```
GitHub (this repo) ──Cloud Build──> Artifact Registry image ──deploy──> Cloud Run service (africa-south1)
                                                                          │  reads DB_PASS from Secret Manager
                                                                          ▼
                                                         MySQL (Clever Cloud today), schema by Alembic
```

## Settings ledger

Every setting the app reads, where it comes from, and whether it is secret. Nothing here is ever written into the
image (`deploy/check_image.sh` fails the build if one is), a file in git, a log or a chat.

| Setting | Read by | Secret | Source in Cloud Run |
|---|---|---|---|
| `DB_PASS` | `database/engine.py` | **yes** | Secret Manager `finance-db-pass`, pinned version |
| `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_NAME` | `database/engine.py` | no, but not public either | service environment |
| `SS_ANALYTICS_PEPPER` | `logic/analytics.py` | **yes** | Secret Manager, only when analytics is switched on (see `warehouse/setup/README.md`) |
| `SS_ANALYTICS_TOPIC` | `logic/analytics.py` | no | service environment, only when analytics is on |
| `PORT` | `Dockerfile` | no | set by Cloud Run |
| `SS_TEST_DB`, `SS_USER_RULES` | tests, `import_user_rules.py` | no | never set in production |

Count check: 2 secrets with analytics off (`DB_PASS` only, plus the pepper when on). Secret Manager should hold
exactly those, and the runtime account should be able to read exactly those.

## 0. Decide first (owner)

| Decision | Why | Proposed |
|---|---|---|
| GCP project for the app | Real customer data; not the `gtm-…` sandbox (warehouse standard S1) | a Finance project, shared with the Finance warehouse or separate |
| Database | Stays on Clever Cloud, or moves to Cloud SQL | stays for now; moving is its own decision |
| Who can open the app | The app has its own login | public URL, app login only |
| Budget | standard C4 | a budget with alerts before step 1 |

Then, in your own shell only:

```bash
export PROJECT="<project id>"
export REGION="africa-south1"
```

## 1. APIs and the image registry

Confirm Cloud Run is offered in `$REGION` (Console → Cloud Run → Create service → Region) before going on.

```bash
gcloud services enable run.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com \
  secretmanager.googleapis.com --project="$PROJECT"
gcloud artifacts repositories create finance --repository-format=docker --location="$REGION" --project="$PROJECT"
```

## 2. The database password

Pipe it in so it is never printed or saved (type it at the hidden prompt):

```bash
read -rs DB_PASS_INPUT && printf '%s' "$DB_PASS_INPUT" | gcloud secrets create finance-db-pass --data-file=- \
  --replication-policy=user-managed --locations="$REGION" --project="$PROJECT"; unset DB_PASS_INPUT
```

Use a password that has only ever lived in Secret Manager and your own `.env`: if it was ever shared anywhere else,
rotate it on the database first and store only the new one.

## 3. Runtime identity (no key files)

A new service account `finance-app@$PROJECT.iam.gserviceaccount.com` with **only**
`roles/secretmanager.secretAccessor` on the secret `finance-db-pass` (on the secret, not the project). Add the pepper
secret and `roles/pubsub.publisher` on the topic only when analytics is switched on.

## 4. Build the image in GCP

```bash
gcloud builds submit --tag "$REGION-docker.pkg.dev/$PROJECT/finance/app:$(git rev-parse --short HEAD)" \
  --project="$PROJECT" --region="$REGION" .
```

`.dockerignore` sends only `requirements.lock` and the app folder; `.env` files, `data/` and tests never leave your
machine. Check the result: `deploy/check_image.sh <that image>` after `docker pull`.

## 5. Bring the database schema up to date (back up first)

From `2sc_finance_mvp/` on your machine, with your usual `.env`:

```bash
alembic upgrade head --sql
```

```bash
alembic upgrade head
```

The app never migrates by itself; it stops with an instruction if the schema is behind.

## 6. Deploy

```bash
gcloud run deploy finance-app --project="$PROJECT" --region="$REGION" \
  --image="$REGION-docker.pkg.dev/$PROJECT/finance/app:<tag from step 4>" \
  --service-account="finance-app@$PROJECT.iam.gserviceaccount.com" \
  --set-env-vars="DB_HOST=<host>,DB_PORT=<port>,DB_USER=<user>,DB_NAME=<name>" \
  --set-secrets="DB_PASS=finance-db-pass:1" \
  --allow-unauthenticated --session-affinity --timeout=3600 \
  --min-instances=0 --max-instances=2 --memory=1Gi --cpu=1
```

- `--session-affinity`: Streamlit keeps each user's state in one instance; affinity keeps a user there.
- `--timeout=3600`: Streamlit holds a websocket open for the whole visit.
- `--max-instances=2` caps cost and the database connections (up to 5 per instance, so 10 at most): check the
  database plan's connection limit before raising it.
- The secret is pinned to version `1`, so a new password is a deliberate redeploy, not a surprise.

## 7. Check

- The URL shows the login page; register a **synthetic** user and upload a **synthetic** statement.
- Cloud Run logs show no traceback and no setting value.
- `gcloud secrets get-iam-policy finance-db-pass` lists only `finance-app`.

## Rollback and undo

Rollback: send traffic back to the previous revision (Cloud Run → Revisions → Manage traffic). A schema migration is
not undone by a rollback: restore the backup from step 5 if one must be.

Undo: delete the service, then the image repository, then the secret, then the service account. Deleting the secret
does not change the database password; rotate it on Clever Cloud if the secret may have been exposed.

## Known risks

- The database connection uses TLS when the server offers it, but the app does not verify the server certificate yet.
- Cost: an open browser tab keeps a websocket, and Cloud Run bills the instance while it is open.
- The image is large (about 1.3 GB, mostly OpenCV, pandas and Plotly), so cold starts are slow with `--min-instances=0`.
- No automatic deploy from GitHub yet: it needs Workload Identity Federation and the owner's IAM decisions.
- The app limits new accounts for the whole service (20 per ten minutes) and locks a username after five failed
  sign-ins, but it keeps nothing about callers' addresses, so it cannot limit one address. Before going live, put
  rate limits per address on `/api/v1/sessions` and `/api/v1/users` at the edge (Cloud Armor on a load balancer in
  front of Cloud Run); this needs the owner's decision, as it adds a load balancer and its cost.
