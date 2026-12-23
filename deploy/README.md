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

## 8. Cloud Armor in front of the service (owner decision: adds a load balancer and its cost)

The app keeps nothing about callers' addresses, so limits per address are set here, at the edge. Traffic goes
**browser → global external Application Load Balancer (Cloud Armor) → serverless NEG → Cloud Run**, and Cloud Run is
then closed to direct traffic, so the limits cannot be bypassed through the `run.app` URL. Each flag below was checked
against the help of the installed gcloud (Google Cloud SDK 570.0.0), and the limits against Google's documentation
(docs.cloud.google.com: Cloud Armor rate limiting overview; serverless NEG concepts), read on 23 Dec 2026.

Prerequisites: a domain you control (`$DOMAIN`), and the service deployed in step 6.

```bash
export DOMAIN="<app domain, e.g. finance.example.co.za>"

# 1. The security policy (an empty policy allows everything by its default rule).
gcloud compute security-policies create finance-edge --project="$PROJECT" \
  --description="Finance app: per-address limits on sign-in, registration and the API"

# 2. Rules, created in PREVIEW: Cloud Armor logs what it would do and blocks nothing yet.
#    Lower priority number = evaluated first. Expressions are CEL on the request path.
gcloud compute security-policies rules create 1000 --security-policy=finance-edge --project="$PROJECT" \
  --description="Sign-in: 10 attempts per minute per address" \
  --expression="request.path.matches('^/api/v1/sessions$')" \
  --action=throttle --rate-limit-threshold-count=10 --rate-limit-threshold-interval-sec=60 \
  --conform-action=allow --exceed-action=deny-429 --enforce-on-key=ip --preview

gcloud compute security-policies rules create 1100 --security-policy=finance-edge --project="$PROJECT" \
  --description="Registration: 5 per 10 minutes per address, then a one-hour ban" \
  --expression="request.path.matches('^/api/v1/users$')" \
  --action=rate-based-ban --rate-limit-threshold-count=5 --rate-limit-threshold-interval-sec=600 \
  --ban-duration-sec=3600 --conform-action=allow --exceed-action=deny-429 --enforce-on-key=ip --preview

gcloud compute security-policies rules create 2000 --security-policy=finance-edge --project="$PROJECT" \
  --description="Whole API: 300 requests per minute per address" \
  --expression="request.path.startsWith('/api/')" \
  --action=throttle --rate-limit-threshold-count=300 --rate-limit-threshold-interval-sec=60 \
  --conform-action=allow --exceed-action=deny-429 --enforce-on-key=ip --preview

# 3. The load balancer: a serverless NEG for the Cloud Run service, a backend service with the policy attached,
#    a URL map, a Google-managed certificate, an HTTPS proxy and a global address.
gcloud compute network-endpoint-groups create finance-neg --project="$PROJECT" --region="$REGION" \
  --network-endpoint-type=serverless --cloud-run-service=finance-app
gcloud compute backend-services create finance-backend --project="$PROJECT" --global \
  --load-balancing-scheme=EXTERNAL_MANAGED
gcloud compute backend-services add-backend finance-backend --project="$PROJECT" --global \
  --network-endpoint-group=finance-neg --network-endpoint-group-region="$REGION"
gcloud compute backend-services update finance-backend --project="$PROJECT" --global --security-policy=finance-edge
gcloud compute url-maps create finance-urlmap --project="$PROJECT" --default-service=finance-backend
gcloud compute ssl-certificates create finance-cert --project="$PROJECT" --global --domains="$DOMAIN"
gcloud compute target-https-proxies create finance-https --project="$PROJECT" \
  --url-map=finance-urlmap --ssl-certificates=finance-cert
gcloud compute addresses create finance-ip --project="$PROJECT" --global --ip-version=IPV4
gcloud compute forwarding-rules create finance-https-rule --project="$PROJECT" --global \
  --load-balancing-scheme=EXTERNAL_MANAGED --address=finance-ip --target-https-proxy=finance-https --ports=443
gcloud compute addresses describe finance-ip --project="$PROJECT" --global --format="value(address)"
```

Point `$DOMAIN`'s DNS A record at that address; the certificate becomes active once DNS resolves to it (this can take
a while). Then:

```bash
# 4. Close the direct run.app route, so all traffic passes Cloud Armor.
gcloud run services update finance-app --project="$PROJECT" --region="$REGION" \
  --ingress=internal-and-cloud-load-balancing

# 5. After a few days in preview with no false positives in the logs (Logs Explorer: resource.type="http_load_balancer",
#    jsonPayload.previewSecurityPolicy), enforce each rule:
for p in 1000 1100 2000; do
  gcloud compute security-policies rules update "$p" --security-policy=finance-edge --project="$PROJECT" --no-preview
done
```

Why these settings:

- No `--timeout` on the backend service: Google's serverless NEG documentation says the timeout "does not apply to
  backend services with serverless NEG backends", that setting it fails, and that the timeout is a fixed 60 minutes.
  That covers Streamlit's websocket, which the Cloud Run service's own `--timeout=3600` (step 6) also allows.
- The load balancer cannot tell whether the service is healthy (same document) unless Cloud Run service health or
  outlier detection is set up: test each new revision before sending traffic to it.
- The rules never match the websocket (`/_stcore/stream`) or the app's static files, so normal use is not throttled.
  Sign-in and registration are stricter than the app's own limits for one address; the app's limits (lockout per
  username, 20 new accounts per ten minutes for the service) stay as a second layer.
- `--enforce-on-key=ip` counts per client address as the load balancer sees it. Many South African mobile users share
  carrier addresses (CGNAT), so the thresholds are set well above what one person does; lower them only with evidence
  from the logs.
- Preview first, then enforce: a wrong rule cannot lock real users out on day one.
- Intervals: Google accepts 10, 30, 60, 120, 180, 240, 300, 600, 900, 1200, 1800, 2700 or 3600 seconds; these rules
  use 60 and 600.
- Region: the NEG must be in the same region and project as the Cloud Run service. The documentation names no region
  exclusion for `africa-south1`; the NEG command fails at once if the region is not supported.

Cost (Cloud Armor Standard, from cloud.google.com/armor/pricing, read 23 Dec 2026, USD): security policy
$0.006849315/hour (about $5 a month), each rule $0.001369863/hour (about $1 a month; three rules ≈ $3), requests
$0.75 per million. Monthly figures are hourly × 730. The load balancer's own forwarding-rule and data charges are
separate and were not confirmed here: check the Cloud Load Balancing pricing page.

Undo: remove the policy from the backend (`backend-services update finance-backend --global --security-policy=""`),
set Cloud Run ingress back to `all`, then delete the forwarding rule, proxy, certificate, URL map, backend, NEG,
address and policy, in that order.

## Session policy (ASVS 5.0 V7.1.1: timeouts documented with their justification)

| | Now | Standard |
|---|---|---|
| Absolute lifetime | 14 days from sign-in (database clock) | NIST AAL1: SHOULD be no more than 30 days: **met** |
| Inactivity timeout | none | NIST AAL1: "MAY be applied but is not required"; ASVS 5.0 V7.3.1 (level 2): required, set by risk analysis: **gap at level 2** |
| Sign-out | ends the session on the server at once | ASVS V7.4.1: **met** |
| Token | 256-bit random, only its SHA-256 stored | ASVS V7.2.3 (CSPRNG, at least 128 bits): **met** |
| Cookie | `ssf_session`, HttpOnly, Secure, SameSite=Strict, Path=/api/, kept 14 days | ASVS V3.3.1 (level 1): the name needs the `__Host-` or `__Secure-` prefix: **gap** |

What the sources say, each read from the source itself on 23 Dec 2026:

- **POPIA (South Africa), section 19** (popia.co.za): a responsible party must take "appropriate, reasonable technical
  and organisational measures" against unauthorised access, identify foreseeable risks and keep safeguards updated,
  and (19(3)) "must have due regard to generally accepted information security practices and procedures". The Act sets
  no session length; it points to recognised practice, which is why the standards below apply. **Section 22**: on
  reasonable grounds to believe personal information was accessed by an unauthorised person, notify the Regulator and
  the data subject "as soon as reasonably possible".
- **Information Regulator** (inforegulator.org.za, POPIA page): its published guidance notes cover direct marketing,
  children, special personal information, elections, lawful processing, information officers and codes of conduct.
  None sets security safeguards or session timeouts.
- **NIST SP 800-63B-4** (pages.nist.gov, version dated 26 Aug 2025): AAL1 "requires either single-factor or
  multi-factor authentication" (a password alone is AAL1); at AAL1 the overall reauthentication timeout "SHOULD be no
  more than 30 days" and an inactivity timeout "MAY be applied but is not required". AAL2 (multi-factor): no more than
  24 hours overall, inactivity no more than 1 hour. AAL3: 12 hours and 15 minutes. It also says session secrets used
  as bearer tokens "SHOULD NOT be persistent" across an app restart or device reboot.
- **OWASP ASVS 5.0.0** (github.com/OWASP/ASVS, tag v5.0.0): no fixed numbers. V7.3.1 and V7.3.2 require an inactivity
  timeout and an absolute lifetime "according to risk analysis and documented security decisions", and V7.1.1 asks for
  the justification of any deviation from NIST SP 800-63B.
- **OWASP Session Management Cheat Sheet**: "Common idle timeouts ranges are 2-5 minutes for high-value applications
  and 15-30 minutes for low risk applications."
- Not found: a published, verifiable source on how South African banks time out mobile sessions. Nothing here relies
  on it.

What this means for this app (for the owner's decision):

- With passwords only, the app is at NIST AAL1, and 14 days is within AAL1's 30-day guidance.
- The 14-day cookie is persistent, which NIST advises against for bearer tokens, and the idle timeouts OWASP
  suggests are minutes, not days. Both pull against offline use on mobile data, where people reconnect days later.
  ASVS V7.1.1 allows that trade-off only if it is written down with its reason, as here.
- For bank-statement data, a risk analysis may well call for AAL2 (a second factor) later. AAL2 would cap sessions at
  24 hours, with 1 hour of inactivity.

Open owner decisions:
- An inactivity timeout, needed for ASVS level 2. It can slide the existing `expires_at` within the 14-day cap, so it
  needs no schema change.
- The cookie prefix, needed for ASVS level 1. It is a small code change in `api/app.py`.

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
  rate limits per address on `/api/v1/sessions` and `/api/v1/users` at the edge: step 8 (Cloud Armor). It needs the
  owner's decision, as it adds a load balancer and its cost.
- Sessions have no inactivity timeout and the session cookie lacks the `__Host-`/`__Secure-` prefix: see Session
  policy above.
