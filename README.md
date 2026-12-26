# Second Story Finance

A personal-finance app for South African bank statements: upload an ABSA PDF statement, check every line against the
running balance before it counts, then see what you really earn, spend and save. Part of Second Story: *building
systems that empower creators, homeowners, and learners.*

**Status:** working prototype, run locally against MySQL. Not deployed: the Docker image and the GCP runbook exist, but
no cloud service does. Product analytics are built and switched off until a topic and a pepper are configured.

## What it does

1. **Upload**: reads an ABSA PDF statement (and a receipt photo, to match a payment).
2. **Check**: flags lines whose balance does not follow from the previous line, and lines that need a decision.
3. **Reflect**: income, real spending, net saved and savings rate. Only lines labelled Monthly Income count as income.
4. **Reconcile**: relabel lines; the app offers to remember the label as a personal rule for future statements.
5. **Vault**: saved statements and receipts, personal rules, and the usage-counts consent switch.

Every user sees only their own data. Passwords are bcrypt hashes; five failed sign-ins lock a username for five minutes,
and a refused sign-in takes the same time whether or not the username exists. New accounts are capped at 20 per ten
minutes for the whole service; limits per address belong at the edge (Cloud Armor) when it is deployed.

## Layout

| Path | What |
|---|---|
| `2sc_finance_mvp/main.py` | the Streamlit app |
| `2sc_finance_mvp/serve.py` | the image's entry point: runs `main.py`, mounts the API and compresses Streamlit's static files |
| `2sc_finance_mvp/api/` | API v1 at `/api/v1`: the same logic for the coming web app and for agents |
| `2sc_finance_mvp/logic/` | statement parsing, checks, categorisation, analytics events |
| `2sc_finance_mvp/database/` | MySQL access (one connection pool), statement saving, receipt matching |
| `2sc_finance_mvp/ui/` | theme, components, and the web assets they load |
| `2sc_finance_mvp/migrations/` | the database schema, owned by Alembic |
| `2sc_finance_mvp/tests/` | unit, app-boot and database integration tests |
| `2sc_finance_mvp/import_user_rules.py`, `migrate_phase2b.py` | one-off operations scripts (dry run by default) |
| `Dockerfile`, `deploy/` | the image, its leak check, and the GCP runbook |
| `warehouse/` | the Finance Dataform project (product events only, never ledger data) |

## Run it locally

Needs Python 3.13 and a MySQL (or MariaDB) database.

```bash
git clone https://github.com/OCTAVIAKOMSKAIKRU/Second-Story-Finance-MVP-Phase-2.git
cd Second-Story-Finance-MVP-Phase-2
python -m venv .venv
source .venv/bin/activate          # Windows Git Bash: source .venv/Scripts/activate
pip install -r requirements.lock   # the exact versions CI and the image use; requirements.txt lists the ranges
```

Create `.env` in the repository root (it is git-ignored; never commit it):

```
DB_HOST=...
DB_PORT=3306
DB_USER=...
DB_PASS=...
DB_NAME=...
SS_TOTP_KEY=...
SS_PASSKEY_RP_ID=localhost
SS_PASSKEY_ORIGIN=http://localhost:8501
```

`SS_TOTP_KEY` encrypts each user's authenticator key; without it nobody can sign in. Make one, separate from any
other environment's, and paste it into `.env`:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

`SS_PASSKEY_RP_ID` and `SS_PASSKEY_ORIGIN` name the site passkeys belong to: its domain, and the full address it is
opened at (scheme and port included). A passkey works only on the domain it was made for, so set the real domain
before anyone adds one. Without them, passkeys are off and the authenticator app still works.

Create or update the schema (back up an existing database first), then run:

```bash
cd 2sc_finance_mvp
alembic upgrade head --sql   # optional: print the SQL, changing nothing
alembic upgrade head
streamlit run serve.py
```

Open `http://localhost:8501`: the address opens the phone app (`/app/`). The full app, with the Vault and the desktop
view, is at `http://localhost:8501/full/`, and the API at `/api/v1/`. All three are one site, so one sign-in cookie
and one passkey domain cover them.

After pulling a change that adds a migration, run `alembic upgrade head` again. The app checks the schema version at
start and stops with that instruction if the database is behind; it never changes the schema itself. Reading receipt
photos also needs the Tesseract program; without it the app asks for the amount by hand.

**Diagnostics for internal testing.** Add `SS_DIAGNOSTICS=1` to `.env` (or set it in the terminal) and restart. Every
warning and error from the app and the API is then logged automatically, shown in a "Diagnostics · testing only"
panel in the sidebar with its likely cause and fix, and written to `2sc_finance_mvp/logs/diagnostics.log` (never
committed). For a summary with fixes, run `python -m logic.diagnostics` from `2sc_finance_mvp`. Codes, keys, amounts,
descriptions and email addresses are removed before anything is shown or written. It stays off unless set, and never
runs on Cloud Run, so staging and live cannot show it.

## Data on a phone

The full app (`/full/`), measured on a phone profile with an empty cache: the first visit downloads about 1.2 MB (it
was 3.2 MB before `serve.py` compressed Streamlit's files), and a repeat visit about 1 KB plus the live connection,
because those files are cached for a year. It needs a connection for every action; the phone web app below does not.

The phone web app is at `/app` (`webapp.py`, files in `web/app/`). It covers:

- sign-in with a fingerprint, face or screen lock (a passkey), with no username to type;
- password sign-in, then a code or a recovery code;
- adding the lock, passkey first, with the authenticator app as the fallback (a QR code, or the key typed in);
- checking an ABSA PDF statement: every line against the running balance, flagged lines first with a suggested
  decision, then saving with your decisions. A statement already saved stores nothing twice;
- your months (income, real spending, net saved, savings rate, where it went), and the question that confirms income;
- your ledger, line by line, with each category changed in place;
- settings: fingerprint sign-in devices, new recovery codes, and the usage-counts choice;
- matching a receipt: a photo (the phone's camera, or one already taken), the amount typed from the slip, then the
  one unmatched payment of exactly that amount. Only a fingerprint of the photo (to refuse the same photo twice) and
  the amount are kept, never the image, so the phone sends a smaller copy it makes itself: a 7.7 MB phone-sized test
  photo went as 504 KB, and the copy carries no location or camera details. The amount is typed rather than read
  from the photo, which the full app does with Tesseract, so the photo is sent once, not twice.

The API keeps nothing until you save, so saving sends the PDF a second time; the
screen shows how much data each step uses. It is plain HTML, CSS and JavaScript with system fonts, and its first visit
downloads about 35 KB (measured on a phone profile, HTTP headers included: 31.4 KB for the page and its files, then
4.1 KB once for the offline worker and its first check of those files; onboarding v2 added 2.1 KB, receipts 2.0 KB
and the offline outbox 3.2 KB of compressed files, plus the worker). It talks only to the API on
the same address and keeps no token: the session is the API's HttpOnly cookie. Its Content-Security-Policy allows
only its own files.

First visit (onboarding v2): "See an example first" shows a month view built from made-up numbers, labelled as such,
with no account and no API call. A new account sees an honest counter, "Step 1 of 3 · Account", then "Second lock",
then "First statement", which disappears once a statement is saved. Each field that asks for something says why, in
words checked against the code (for example: the PDF itself is never stored, only the lines you save). A refresh returns
to the same screen: only the screen's name is kept, after # in the address, never a file, code or number. A PDF that
cannot be read says why and what to do: password-protected, a scan or photo, damaged, not a PDF, or not an ABSA
statement. Checked against WCAG 2.2 AA in both apps: text contrast (a deeper clay, `--clay-deep`, carries small text
and white button labels), 3:1 input borders, labels on every field, 24 px tap targets, and pasting allowed.

Measured on a phone (step 6, 24 December 2026): a Pixel 7 profile in Chromium with the processor slowed 4 times, to
stand in for a mid-range Android, over two network profiles. Bytes are on the wire, headers included; times run from
the tap to the next screen being ready. Synthetic account and statement.

| Step | Down | Up | Time, 3G (1.6 Mbps, 150 ms) | Time, slow 3G (400 kbps, 400 ms) |
|---|---|---|---|---|
| First visit, empty cache, to the welcome screen (with receipts and the offline worker) | 35.5 KB | 5.4 KB | 0.7 s | 1.8 s |
| Repeat visit (each file revalidated: a 304 with no body) | 3.3 KB | 3.7 KB | 0.5 s * | 1.4 s * |
| Create an account | 0.8 KB | 1.9 KB | 1.0 s | 1.6 s |
| Open the authenticator setup (QR code) | 1.4 KB | 0.6 KB | 0.3 s | 0.6 s |
| Turn the lock on with the first code | 0.9 KB | 1.2 KB | 0.9 s | 1.1 s |
| Check a statement | 1.1 KB | + the PDF | 0.5 s | 0.7 s |
| Save it to the ledger | 0.5 KB | + the PDF | 0.4 s | 1.0 s |
| Your months | 0.9 KB | 0.6 KB | 0.2 s | 0.5 s |
| Your ledger | 1.1 KB | 1.2 KB | 0.5 s | 1.0 s |
| Change one line's category | 0.2 KB | 0.6 KB | 0.2 s | 0.5 s |

A statement is sent twice, once to check and once to save, so its upload cost is twice the file's size: the test file
is 1.9 KB, a real statement PDF is often tens to a few hundred kilobytes, and the screen shows the size before
sending. * Times before the offline worker: the throttled profile cannot reach the worker's own requests, so with it
the repeat visit's time was not re-measured; its bytes were, counted from the browser context, which sees them. A
first visit's time is to the welcome screen; the worker installs after that, in the background. Measuring found one
fault, now fixed: the page, the colours and the logo were downloaded in full on every
visit (12.9 KB) because those three were served without revalidation.

No signal (phase 3): the phone web app opens without signal, keeps work on the phone, and sends it when signal
returns.

- Opening: a service worker (`web/app/sw.js`) keeps the app's own five files, never an API answer, so no money data
  is cached by it. It asks the network first, so a new version arrives as soon as there is signal.
- Category changes made with no signal are kept on the phone and sent by themselves when signal returns, or after the
  next sign-in if the session ended meanwhile. A line no longer in the ledger is dropped.
- A statement chosen with no signal, or on the screen the app opens with when there is none, is kept on the phone. When
  there is signal, "Waiting on this phone" on Home offers "Check it now": the usual check and review, never a blind
  save. Receipts still need signal, because matching needs the ledger.
- What is kept, and where: IndexedDB in the browser, on the phone. It holds the kept category changes and statement
  PDFs, each tagged with the account that kept it, and the name of the account last signed in there; never a password,
  code or session token (a test checks every write). It is not encrypted by this app, so a statement PDF sits on the
  phone until it is saved, discarded, or found already saved; that was the owner's choice, over losing kept work when
  the browser closes the tab.
- Another account signing in on the same phone never sends the first account's items; it can remove them. Signing out
  with something still waiting asks first, then removes that account's items.
- Re-sending is safe: the server recognises a statement it already has, and a category change is the same however
  often it arrives.

Accessibility walkthrough (the same day, scripted in a browser, both apps): text contrast, input borders, labels and
tap targets checked on every screen of `/app` (welcome, register, example, sign-in, home, lock, authenticator setup,
recovery codes, statement before and after checking, months, ledger, settings) and on Streamlit's sign-in and
register; the whole sign-up done with the keyboard alone (Tab reaches every control in order, a visible focus ring,
Enter submits); each new screen moves focus to its heading so a screen reader announces it; errors are read out at
once (`role="alert"`) and confirmations politely (`role="status"`); the QR code has a text alternative; decisions
and month buttons are named groups with the chosen one exposed as pressed; and with text at 200% on a 320 px wide
screen nothing scrolls sideways (this found two faults, now fixed: a long username and the Settings buttons). Not
yet done: a session with a real screen reader (TalkBack, VoiceOver) and with real phones on a real network; those
need a person and a device.

## API

`streamlit run serve.py` serves the app and API v1 at `/api/v1` (the image does this). The contract is at
`/api/v1/openapi.json`. It calls the same functions as the app, so a statement saved through either gives the same
ledger and figures.

- Lock when it matters: a new account signs in with its password and can look around, but bank data needs a second
  lock (NIST SP 800-63B-4 AAL2), asked for just before the first statement. With the lock, sign-in is the password,
  then a 6-digit code from an authenticator app or a one-use recovery code, in the app and the API alike. The API also
  takes a passkey (fingerprint, face or screen lock) as the lock and as a sign-in on its own, and so does the phone web
  app. Signed in with the lock, you can replace your recovery codes (if they were lost, or someone else saw them):
  every old code stops working at once. A session
  ends 24 hours after sign-in, or after 1 hour unused; within the 24 hours the password alone resumes it. SMS codes
  are not offered. Details and sources: `deploy/README.md`, Session policy.
- Sign in with `POST /api/v1/sessions`: it returns a token for `Authorization: Bearer` and sets an HttpOnly cookie.
  Changes signed by the cookie must also send an `X-Requested-With` header. Only a hash of each token is stored, and
  five failures (password or code) lock a username for five minutes, as in the app.
- Every route acts only on the signed-in user's data.
- `POST /statements/check` reads and checks a PDF and saves nothing. `POST /statements` re-reads it on the server with
  the user's review decisions; sending the same file again stores nothing twice, so a queued save is safe to retry.
- Uploads are capped at 10 MB and JSON bodies at 64 KB before they are parsed.

## Tests

```bash
cd 2sc_finance_mvp
python -m pytest -q tests
```

The database tests are skipped unless `SS_TEST_DB=1` and the `DB_*` settings point at a **disposable** database: they
create and empty tables. Use synthetic data only. CI (`.github/workflows/app.yml`) runs everything against a
throwaway MariaDB, builds the image and checks it with `deploy/check_image.sh`.

## Data rules

- Real statements, payer names and exports never go into the repository, tests, logs or screenshots.
- Settings come from the environment or `.env`; in the cloud, secrets come from Secret Manager (`deploy/README.md`).
- The image is built from an allow-list (`.dockerignore`) and its contents are reconciled on every build.
- Analytics events carry counts and fixed words only, after the user says yes (`warehouse/README.md`).

## Schema

Managed by Alembic (`2sc_finance_mvp/migrations/`): `users`, `documents`, `transactions`, `user_rules`,
`consent_log`, `login_attempts`, `user_sessions` (API sign-ins), `recovery_codes` (hashes only), and one reserved
table not used yet (`receipts`). The authenticator key is stored encrypted on `users`.

Statement lines are unique per account (`uq_user_tx`: user and line), never across accounts. Migration `0004` removes
an older unique index on the line alone, if a database has one: with it, two accounts could not hold the same
statement, and the second account's save failed. It removes an index only; no row changes.

## Next

Deployment to GCP (`deploy/README.md`): testing, then staging, then live, after the owner's decisions on the project
and access.
