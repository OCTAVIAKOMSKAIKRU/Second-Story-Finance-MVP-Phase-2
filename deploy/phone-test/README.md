# Second Story Finance: real-phone test

**TEST ONLY.** Use a throwaway database, the made-up statement and slip from `make_demo_kit.py` (section 4), a made-up username and a made-up password. Never use a real bank statement, a real receipt or a password used anywhere else.

## Why the phone needs a secure address

The app needs a secure address for three things:

- the sign-in cookie, which is marked `Secure`;
- the offline worker;
- fingerprint sign-in (passkeys).

Phone browsers accept only two kinds of secure address: `https://...`, or `http://localhost` on the phone itself. So typing your PC's Wi-Fi address (for example `http://192.168.x.x:8080`) on the phone **will not work**: sign-in fails.

| Phone | Route | Who can reach the app |
|---|---|---|
| Android (yours) | **A. USB cable + Chrome port forwarding.** The phone opens `http://localhost:8080` | only your phone, over the cable |
| iPhone (sibling's) | **B. A temporary HTTPS tunnel.** The phone opens a random `https://….trycloudflare.com` address | anyone who has the link, while the tunnel runs |

An iPhone cannot run Docker. The PC runs the app; the iPhone only opens the address in Safari.

---

## 1. Start the test stack on your PC (both routes)

Use PowerShell, in the repository folder. You need Docker Desktop running.

Build the image from the code you're testing:

```bash
docker build -t ss-finance:phone .
```

Make two throwaway values for this PowerShell window only. Don't paste them anywhere, and don't reuse them:

```bash
$env:TEST_DB_PASS = (2sc_finance_mvp\.venv\Scripts\python -c "import secrets;print(secrets.token_urlsafe(24))")
```

```bash
$env:TEST_TOTP_KEY = (2sc_finance_mvp\.venv\Scripts\python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())")
```

`compose.phone-test.yml` (this folder) holds a fresh MariaDB, a migration step and the app. The app is bound to `127.0.0.1` only, so nothing on your Wi-Fi can reach it. Start it:

```bash
docker compose -f deploy/phone-test/compose.phone-test.yml up -d
```

Check it in the PC's browser at `http://localhost:8080`. It should open the phone app. The full Streamlit app is at `/full/`.

---

## 2A. Android, over USB (private)

1. **Phone:** open Settings › About phone and tap **Build number** 7 times. Then open Settings › System › Developer options and turn on **USB debugging**.
2. Connect the cable. On the phone, allow this computer.
3. **PC Chrome:** open `chrome://inspect/#devices`, choose **Port forwarding…**, and add port `8080` → `localhost:8080`. Tick **Enable port forwarding** and keep that tab open.
4. **Phone Chrome:** open `http://localhost:8080`.

**"No signal" on this route:** the app reaches your phone over the cable, so turning off Wi-Fi and mobile data does **not** cut it off. To cut the signal, untick **Enable port forwarding** on the PC, or unplug the cable. Tick it again, or plug back in, to bring the signal back.

Fingerprint sign-in on `localhost` should work in Chrome but is not yet checked on a real phone. Item 4 below tests it.

## 2B. iPhone, over a temporary tunnel

1. Install Cloudflare's tunnel tool on the PC, once:
   ```bash
   winget install --id Cloudflare.cloudflared
   ```
2. Start a quick tunnel. Leave this window open; it prints an address like `https://words-words.trycloudflare.com`.
   ```bash
   cloudflared tunnel --url http://localhost:8080
   ```
3. In the first PowerShell window, tell the app its address so fingerprint sign-in works. Replace `<host>` with the printed name, without `https://`. This restarts the app with the new settings:
   ```bash
   $env:SS_PASSKEY_RP_ID = "<host>"; $env:SS_PASSKEY_ORIGIN = "https://<host>"; docker compose -f deploy/phone-test/compose.phone-test.yml up -d
   ```
4. Send the address to your sibling in a direct message, not a group. They open it in **Safari**.

**Rules for this route:**

- Anyone with the link can reach the app while the tunnel runs. The address is random, but it isn't private.
- Run the tunnel only while you're both testing.
- Made-up data and a made-up password only.
- If your sibling adds fingerprint or Face ID sign-in, the passkey saves to their iCloud Keychain. Afterwards they should delete it in Settings › Passwords, by searching `trycloudflare`.
- "No signal" on this route is Airplane mode.

## 3. Close everything afterwards (both routes)

1. Stop the tunnel with Ctrl+C in its window (route B).
2. Untick port forwarding (route A).
3. Remove the test app **and its database**:

```bash
docker compose -f deploy/phone-test/compose.phone-test.yml down -v
```

`down -v` deletes the throwaway database, including the test accounts. Run it in the same PowerShell window: it needs the two values from step 1.

---

## 4. The checklist

Make the files first, from the repository folder. The script needs `reportlab` and `Pillow`, which the app itself does not use:

```bash
2sc_finance_mvp\.venv\Scripts\python -m pip install reportlab pillow
```

It writes into a folder outside the repository, so the files can't be committed by accident:

```bash
2sc_finance_mvp\.venv\Scripts\python deploy/phone-test/make_demo_kit.py $HOME\Downloads\ss-phone-kit
```

Copy the three files it writes onto the phone (Downloads on Android, Files on iPhone). The amounts are made up; the store names are real South African stores so the categories read naturally:

- `statement_oct2026.pdf`: 14 lines plus the opening balance, with a deliberate misprint on the Checkers Sixty60 line (printed R 98,50; the balance moved R 89,50);
- `statement_oct2026_clean.pdf`: the same month without the misprint;
- `woolworths_receipt.png`: a Woolworths slip for R 412,75 that matches the 25 Oct Woolworths Food line.

They are made again by the script whenever needed; don't add them to the repository.

Mark each item Pass or Fail. Note anything odd, even when it passes.

| # | Do this | Expected | Pass / Fail |
|---|---|---|---|
| 1 | Open the address | The welcome screen loads. Logo top left. Nothing runs off the side; no sideways scrolling | |
| 2 | Tap **See an example first** | A full example month, labelled as made-up numbers, with no account needed. **Back** returns | |
| 3 | **Create an account** with a made-up username and password | Step 1 of 3 is done; it moves to the second lock | |
| 4 | Second lock: try **fingerprint/screen lock** first. If refused, use **Use an authenticator app instead** → **Add to my authenticator app** (or type the setup key) | The lock turns on. Recovery codes are shown (test only; no need to keep them) | |
| 5 | Step 3: choose `statement_oct2026.pdf` → **Check it** | "Read 15 lines. 1 needs your decision." The Checkers Sixty60 line is flagged | |
| 6 | On the flagged line choose **Use balance difference**, then **Save 14 lines to ledger** | Saved; it goes home | |
| 7 | **See your months** | Income, real spending, net saved and savings rate show; the internal transfer is set aside | |
| 8 | **Your ledger** → change one category, then reload the page | The change stays after the reload | |
| 9 | **Match a receipt** → take a photo with the camera (anything will do) → amount `412.75` | The size note shows a smaller copy. One payment is offered (25 Oct 2026 · WOOLWORTHS FOOD · R 412,75). **Match the receipt** succeeds | |
| 10 | **Cut the signal** (2A: untick forwarding; 2B: Airplane mode) → change another category in the ledger | "Kept on this phone: sent when there is signal" | |
| 11 | Still with no signal: close the tab or app completely, then reopen the address | The app still opens (from the phone). The home or offline screen shows the waiting change | |
| 12 | Still with no signal: check `statement_oct2026_clean.pdf` | It is kept on the phone to check later | |
| 13 | **Bring the signal back** | The waiting items send by themselves; the ledger shows the change; the "waiting" card clears | |
| 14 | Cut the signal, change a category, then try **Sign out** | A prompt warns that something is still waiting on this phone | |
| 15 | Android: turn on **TalkBack**. iPhone: turn on **VoiceOver**. Swipe through welcome and sign-in | Every button and field is read with a clear name. An error, such as a wrong code, is read out | |
| 16 | Set the phone's text size to the largest, then reopen the app | Nothing is cut off or overlapping; no sideways scrolling | |
| 17 | Sign out, then sign in again with the lock from item 4 | Signed in; your data is still there | |

## 5. What to send back

- Phone model, Android or iOS version, and browser (Chrome or Safari) version.
- Pass or Fail for each item, with a screenshot of anything that failed. Screens show made-up data only.
- The app's log, which records errors only, not passwords or codes:

```bash
docker compose -f deploy/phone-test/compose.phone-test.yml logs app > phone-test-app-log.txt
```

## What this test cannot show

- **iPhone storage limits.** Safari's policy is to clear a website's stored data after about 7 days without a visit. Items left waiting on an iPhone for longer than that could be lost. A one-day test won't show it.
- **Home Screen copy on iPhone.** If your sibling adds the app to the Home Screen, it gets its own storage, separate from Safari. Items kept in Safari won't appear there.
- **Real signal.** Real South African network conditions (slow 3G, a signal that comes and goes) are only roughly copied by cutting the signal by hand.
- **Real usage.** This is one Android and one iPhone, not a sample of real users.
