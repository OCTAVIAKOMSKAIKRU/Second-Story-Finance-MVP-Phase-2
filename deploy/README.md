# Finance app on GCP: deployment runbook

**Status: not run.** Nothing below exists in GCP. Every step changes GCP or the database, so each needs the owner's
go-ahead, and the IAM details (project, accounts, roles) are confirmed with the owner at step 0, not assumed here.

Before staging: test on real phones with the local, test-only stack in [`phone-test/`](phone-test/README.md)
(throwaway database, made-up data, an Android over USB and an iPhone over a temporary tunnel).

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
| `SS_TOTP_KEY` | `database/second_factor.py` | **yes** | Secret Manager `finance-totp-key`, pinned version. Encrypts each user's authenticator key; without it nobody can sign in (the app fails closed) |
| `SS_PASSKEY_RP_ID`, `SS_PASSKEY_ORIGIN` | `database/passkeys.py` | no | service environment. The site's domain (for example `finance.example.co.za`) and its full origin (`https://finance.example.co.za`). **Fix the domain before the first user adds a passkey:** passkeys work only on the domain they were made for. Unset: passkeys answer 503 and the authenticator app still works |
| `SS_ANALYTICS_PEPPER` | `logic/analytics.py` | **yes** | Secret Manager, only when analytics is switched on (see `warehouse/setup/README.md`) |
| `SS_ANALYTICS_TOPIC` | `logic/analytics.py` | no | service environment, only when analytics is on |
| `PORT` | `Dockerfile` | no | set by Cloud Run |
| `SS_TEST_DB`, `SS_USER_RULES` | tests, `import_user_rules.py` | no | never set in production |

Count check: 2 secrets with analytics off (`DB_PASS` and `SS_TOTP_KEY`), 3 with it on (plus the pepper). Secret Manager should hold
exactly those, and the runtime account should be able to read exactly those.

## 0. Decide first (owner)

| Decision | Why | Proposed |
|---|---|---|
| GCP project for the app | Real customer data; not the `gtm-…` sandbox (warehouse standard S1) | a Finance project, shared with the Finance warehouse or separate |
| Database | Stays on Clever Cloud, or moves to Cloud SQL | stays for now; moving is its own decision |
| Who can open the app | The app has its own login | public URL, app login only |
| Budget | standard C4 | a budget with alerts before step 1 |
| The address | One site serves all three parts: `/` opens the phone app (`/app/`), the full app is at `/full/`, the API at `/api/v1/`. Keeping them on one origin keeps the sign-in cookie same-site (`SameSite=Strict`, no CORS) and one passkey domain | a finance subdomain of the Second Story domain (for example `finance.<your domain>`), the whole service behind it; no separate `api.` subdomain |
| Passkey domain (`SS_PASSKEY_RP_ID`) | A passkey belongs to the domain it was made on. The finance subdomain keeps passkeys to Finance; the parent domain would let the other Second Story products share them later. It cannot be changed after real users add passkeys without each of them adding one again | decide before the first real user; the finance subdomain unless shared sign-in across products is wanted |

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

The sign-in code key, generated straight into Secret Manager so it is never printed:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode(), end='')" \
  | gcloud secrets create finance-totp-key --data-file=- \
  --replication-policy=user-managed --locations="$REGION" --project="$PROJECT"
```

Use a separate key for staging and production. Losing it, or replacing it, turns every user's authenticator off:
they would each need to set it up again with a recovery path you provide. Never rotate it by replacing the version
without a re-encryption step (not built yet).

## 3. Runtime identity (no key files)

A new service account `finance-app@$PROJECT.iam.gserviceaccount.com` with **only**
`roles/secretmanager.secretAccessor` on the secrets `finance-db-pass` and `finance-totp-key` (on each secret, not
the project). Add the pepper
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
  --set-env-vars="DB_HOST=<host>,DB_PORT=<port>,DB_USER=<user>,DB_NAME=<name>,SS_PASSKEY_RP_ID=<domain>,SS_PASSKEY_ORIGIN=https://<domain>" \
  --set-secrets="DB_PASS=finance-db-pass:1,SS_TOTP_KEY=finance-totp-key:1" \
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
- The rules never match the websocket (`/full/_stcore/stream`) or the app's static files, so normal use is not throttled.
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

Owner decision (23 Dec 2026): sign-in is at **NIST AAL2**, because the app holds bank-statement data. Both the API and
the Streamlit app apply the same limits.

Owner decision (24 Dec 2026), **lock when it matters**: a new account signs in with its password alone and can
explore, record consent and add the second lock, but reaches no bank data. The lock is asked for just before the
first statement or receipt ("Your bank statements deserve a second lock."). An account that already holds bank data
but has no lock must add one at sign-in. Once an account has the lock, every sign-in needs it.

- Why: the extra step at registration, before any value is shown, is where people on limited data or new to the app
  would drop off. A password-only account holds no bank data, so the risk it carries is low.
- How it is enforced: sessions have a stage. A password-only (`basic`) session is accepted only by consent, the
  lock's own setup and sign-out; every route that reads or adds bank data answers 403 `lock_required`. The Streamlit
  app shows the lock prompt in place of the uploaders, and its statement reader refuses without the lock.
- Residual risk: someone who already knows a password could add the first lock before the owner does (see Known
  risks).
- Next (Phase 2): passkeys ("use your fingerprint or screen lock") become the main lock, with the authenticator app as
  the fallback.

| | Now | Standard |
|---|---|---|
| Factors | for bank data: a passkey (the phone, unlocked by fingerprint, face or screen lock; API and the phone web app at `/app`), or the password then a 6-digit authenticator-app code (TOTP) or a saved recovery code. Without bank data: password alone, by the decision above | NIST AAL2 for bank data: **met** |
| Passkeys | user verification required on every use; no attestation asked (the phone's make and model are never collected); one-use challenges valid 5 minutes, stored as hashes; accepted only for `SS_PASSKEY_RP_ID` from `SS_PASSKEY_ORIGIN`; a signature counter that goes backwards is refused; the only lock cannot be removed | NIST 800-63B-4: synced passkeys allowed up to AAL2, phishing-resistant: **met** |
| Absolute lifetime | 24 hours from sign-in (API: database clock; Streamlit: server clock) | NIST AAL2: SHOULD be no more than 24 hours: **met** |
| Inactivity timeout | 1 hour; an idle session within its 24 hours resumes with the password alone | NIST AAL2: SHOULD be no more than 1 hour, and allows password-only resumption; ASVS V7.3.1: **met** |
| Code reuse | each code accepted once (newest accepted time step stored) | NIST: "SHALL accept a given OTP only once": **met** |
| Recovery codes | 8 codes of 100 bits, stored as bcrypt hashes, each used once and replaced on use; the owner can replace all of them at once, only when signed in with the lock (`POST /second-factor/recovery-codes`, or "New recovery codes" in the app): old codes are marked used, in one transaction | Lost or exposed codes can be cancelled by the owner without the operator: **met** |
| Authenticator key | encrypted with `SS_TOTP_KEY` (Fernet), kept outside the database | NIST: "SHALL be strongly protected against unauthorized disclosure": **met** |
| Recovery codes | 8, 100 bits each, bcrypt hashes only, one use, a replacement issued on use | NIST: at least 64 bits, hashed, invalidated and replaced on use: **met** |
| Wrong codes | count toward the same 5-in-5-minutes lockout as wrong passwords | NIST: rate limiting required: **met** |
| Sign-out | ends the session on the server at once | ASVS V7.4.1: **met** |
| Token | 256-bit random, only its SHA-256 stored; a new token after setup and after resuming | ASVS V7.2.3, V7.2.4: **met** |
| Cookie | `ssf_session`, HttpOnly, Secure, SameSite=Strict, Path=/api/, kept 24 hours | ASVS V3.3.1 (level 1): the name needs the `__Host-` or `__Secure-` prefix: **gap** |
| SMS codes | not offered | NIST lists codes over the phone network as "restricted" |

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

What this means for offline use on mobile:

- A person who comes back after more than an hour enters their password; after 24 hours, the password and a code.
  The authenticator app works without signal or data, so the extra step costs no data.
- The offline outbox (phase 3) must keep queued changes on the phone through a new sign-in and send them after it,
  so nothing queued is lost when a session ends. Built: kept items are tagged with their account and sent after that
  account signs in again (README, "No signal").
- The idle timeout is 1 hour, longer than OWASP's suggested 15 to 30 minutes for low-risk apps; it follows NIST's
  AAL2 ceiling, because shorter timeouts on mobile data would make people sign in again mid-task. Recorded here as
  the justification ASVS V7.1.1 asks for.

Open owner decisions:
- The cookie prefix, needed for ASVS level 1. It is a small code change in `api/app.py`.
- Account recovery when someone loses both their phone and their recovery codes: there is no route for it yet. Until
  there is, it is a manual, identity-checked reset by the operator (clear `totp_*` for that user and delete their
  `recovery_codes`), which itself needs a written procedure.
- Rotating `SS_TOTP_KEY` needs a re-encryption step, not built.

Account isolation check: `deploy/isolation_check.sql` is read-only and returns counts only (no usernames, amounts or
descriptions). Every row should show 0 violations: unique usernames and passkeys, every statement line in a
statement of the same account, every receipt match within one account, no rows without an owner, and unused
recovery codes only on accounts with a lock. Run it after each migration and before each release.

Onboarding funnel: `deploy/funnel.sql` is read-only and returns counts only, the same way. For accounts created in the
last 90 days it counts how many reached each step (account, lock started, lock on, first statement, income
confirmed, a second statement on a later day, a receipt matched), then how many are stuck right now (lock setup
never confirmed, lock on but no statement, statements but no income). It reads what the database already holds, so
it covers every account whatever its analytics consent. Below about 20 accounts a row is an anecdote, not a rate.
To see whether onboarding v2 helps: run it once before deploying the change and save the counts, then again after
enough new accounts have signed up (at least 20 in the window), and compare the share reaching each step.

## Rollback and undo

Rollback: send traffic back to the previous revision (Cloud Run → Revisions → Manage traffic). A schema migration is
not undone by a rollback: restore the backup from step 5 if one must be.

Undo: delete the service, then the image repository, then the secret, then the service account. Deleting the secret
does not change the database password; rotate it on Clever Cloud if the secret may have been exposed.

## Known risks

- The database connection uses TLS when the server offers it, but the app does not verify the server certificate yet.
- Losing `SS_TOTP_KEY` locks every user out of sign-in until each sets up codes again (see Session policy). Keep
  Secret Manager's versions; never destroy a version still in use.
- Cost: an open browser tab keeps a websocket, and Cloud Run bills the instance while it is open.
- The image is large (about 1.3 GB, mostly OpenCV, pandas and Plotly), so cold starts are slow with `--min-instances=0`.
- No automatic deploy from GitHub yet: it needs Workload Identity Federation and the owner's IAM decisions.
- The app limits new accounts for the whole service (20 per ten minutes) and locks a username after five failed
  sign-ins, but it keeps nothing about callers' addresses, so it cannot limit one address. Before going live, put
  rate limits per address on `/api/v1/sessions` and `/api/v1/users` at the edge: step 8 (Cloud Armor). It needs the
  owner's decision, as it adds a load balancer and its cost.
- The session cookie lacks the `__Host-`/`__Secure-` prefix: see Session policy above.
- An account adds its second lock after the password alone (NIST permits binding a first authenticator this way).
  Someone who already knows a user's password and signs in before that user does could add the lock on their own
  phone instead. With "lock when it matters" the window is longer for new accounts (until their first statement), but
  such an account holds no bank data. Users who already hold data are made to add the lock at their next sign-in.
