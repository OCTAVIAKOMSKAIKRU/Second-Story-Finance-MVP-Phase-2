import hashlib
import logging
import time
import pandas as pd
import streamlit as st
from logic.parsers import parse_absa_robust, parse_receipt_ocr
from logic.validation import prepare_statement, apply_review, ledger_frame, candidate_matches, income_candidate
from logic.categorize import suggest_pattern, rule_can_apply, rule_label
from logic.analytics import (emit, new_anonymous_id, PURPOSE, CONSENT_VERSION, CONSENT_TEXT, consent_given,
                             needs_consent_prompt, analytics_configured)
from database.db_manager import (init_db, login_user, register_user, get_user_transactions, get_user_documents,
                                 get_document_by_hash, delete_document_bundle, rename_document, update_mysql_records,
                                 get_user_rules, list_user_rules, preview_rule, remember_rule, delete_user_rule,
                                 get_consent, record_consent)
from database.ingest import save_statement, describe_failure
from database.receipts import match_receipt
from security import is_locked, record_failure, reset_attempts
from database import second_factor as mfa
from database.db_manager import SESSION_MAX_S, SESSION_IDLE_S, has_bank_data  # NIST AAL2 limits, as the API's
from logic import totp, diagnostics
from ui.theme import apply_theme, brand_header, sidebar_logo, section, empty
from ui.components import review_ledger, saved_ledger, reflect

st.set_page_config(page_title="Second Story Finance", layout="wide")
apply_theme()

def diagnostics_panel():
    """Internal testing only (SS_DIAGNOSTICS=1, never on Cloud Run): the newest warnings and errors, redacted, each
    with its likely cause and fix. Shown before anything can stop the page, so a database failure appears too."""
    if not diagnostics.enabled(): return
    diagnostics.install()
    events = diagnostics.recent()
    with st.sidebar.expander(f"Diagnostics · testing only ({len(events)})", expanded=bool(events) and events[0]["level"] != "WARNING"):
        st.caption("Warnings and errors from this app, newest first, with codes, keys, amounts and names removed. "
                   f"Also in {diagnostics.LOG_FILE}; summary: python -m logic.diagnostics")
        if not events: st.caption("Nothing logged yet.")
        for e in events[:20]:
            st.text(f"{e['time']} {e['level']} {e['source']}\n{e['message']}")
            if e["fix"]: st.markdown(f"**Likely cause:** {e['cause']}  \n**Fix:** {e['fix']}")
            else: st.caption("No known fix yet: send this line to the developer.")

diagnostics_panel()
UPLOAD, CHECK, REFLECT, RECONCILE, VAULT = TABS = ["1 · Upload", "2 · Check", "3 · Reflect", "4 · Reconcile", "5 · Vault"]
DEFAULTS = dict(user_id=None, username=None, pending=None, flash=None, goto=None, db_ready=False, up_nonce=0, rc_nonce=0, err=None, epoch=0, teach=None, asked=(),
                anon_id=new_anonymous_id(), consent=None, consent_loaded=False, new_account=False,
                auth_stage=None, pending_uid=None, pending_name=None, setup_secret=None, show_codes=None,
                signed_in_at=0.0, last_seen=0.0, idle=False, locked=False, locking=False)
for k, v in DEFAULTS.items():
    st.session_state.setdefault(k, v)
if not st.session_state.db_ready:  # schema check once per session, not on every rerun
    st.session_state.db_ready = init_db()
    if not st.session_state.db_ready:
        st.error("The ledger is unavailable right now. Please try again shortly."); st.stop()

def sha(b): return hashlib.sha256(b).hexdigest()
def done(msg, goto=None):
    """Finish an action: a toast on the next run, optionally moving the user to the next step."""
    st.session_state.flash = msg
    if goto: st.session_state.goto = goto
    st.rerun()

def track(name, **props):
    """Product analytics (logic/analytics.py): counts only, sent only if configured and the user consented."""
    emit(name, st.session_state.user_id, st.session_state.anon_id, consent_given(st.session_state.consent), **props)

def decide_consent(granted):
    """Store the user's answer (append-only), apply it at once, and confirm in plain words."""
    ok, msg = record_consent(st.session_state.user_id, PURPOSE, CONSENT_VERSION, granted)
    if not ok: fail(msg)
    st.session_state.consent = dict(version=CONSENT_VERSION, granted=granted)
    if granted and st.session_state.new_account: track("account_created")  # sign-up happened before we could ask
    st.session_state.new_account = False
    done("Thank you. Usage counts are on; turn them off in Vault at any time." if granted
         else "Understood. Nothing about your use is sent. You can change this in Vault.")

def consent_prompt():
    """Asked once per consent version, before any event is sent. Yes and No are equal, side by side; no pre-ticked box."""
    t = CONSENT_TEXT
    with st.container(border=True):
        st.markdown(f"**{t['title']}**")
        st.markdown(t["body"]); st.markdown(t["never"]); st.caption(t["choice"])
        c1, c2 = st.columns(2)
        if c1.button("Yes, share usage counts", use_container_width=True, key="consent_yes"): decide_consent(True)
        if c2.button("No, thanks", use_container_width=True, key="consent_no"): decide_consent(False)

def fail(msg):
    """A failed action: show the message on the next run and redraw the components, so their buttons are usable again."""
    st.session_state.err = msg; st.session_state.epoch += 1
    st.rerun()

def load_ledger(uid, rules):
    return ledger_frame(get_user_transactions(uid), rules)

def read_statement(name, fb, fh, replaces=None):
    if not st.session_state.locked: return fail(LOCK_LINE + " Add it on the Upload tab first.")
    with st.spinner("Reading each line and checking it against your running balance..."):
        data = parse_absa_robust(fb)
    if not data:
        st.error("We could not read any transactions from this file. Is it an ABSA PDF statement?"); return
    d, rep = prepare_statement(pd.DataFrame(data), rules)  # rules: the signed-in user's own, loaded below
    st.session_state.pending = dict(hash=fh, name=name, df=d, report=rep, review={}, seen=False, replaces=replaces)
    done(f"Read {rep['rows_read']} lines. {rep['needs_review']} need your decision.", CHECK)

def ask_remember():
    """Reconcile: after a relabel, ask once whether to remember it for this user's future statements."""
    t = st.session_state.teach
    if not t: return
    with st.container(border=True):
        st.markdown(f"**Remember this for next time?** You labelled *{t['desc'][:70]}* as **{t['cat']}**.")
        pat = st.text_input("Lines that contain these words", value=t["pattern"], key=f"teach_pat_{t['id']}",
                            help="Keep the part that stays the same every month. Reference numbers and dates change.")
        fits = rule_label(t["desc"], t["amount"], pat, t["cat"]) is not None
        if not fits: st.warning("These words are not in this line, so the rule would never apply to it.")
        else:
            n = preview_rule(uid, pat, t["cat"])
            st.caption("Future statements get this label automatically. "
                       + (f"{n} other saved line{'s' if n != 1 else ''} will also change to {t['cat']}." if n else "No other saved lines change."))
        c1, c2 = st.columns(2)
        if c1.button("Remember", type="primary", disabled=not fits, use_container_width=True, key="teach_yes"):
            ok, msg, n = remember_rule(uid, pat, t["cat"])
            if not ok: st.error(msg); return
            track("rule_remembered", source="reconcile", lines_relabelled=n)
            st.session_state.update(teach=None, asked=(*st.session_state.asked, t["pattern"]))
            done(f"Remembered: lines with '{pat.strip().upper()}' are {t['cat']}." + (f" {n} other lines updated." if n else ""))
        if c2.button("Just this line", use_container_width=True, key="teach_no"):
            st.session_state.update(teach=None, asked=(*st.session_state.asked, t["pattern"])); st.rerun()

def ask_income(df):
    """Reflect: when nothing counts as income yet, ask once whether the likeliest credit is the salary.
    Either answer is stored as a rule, so the same credit is never asked about again."""
    c = income_candidate(df, rules)
    if not c: return
    with st.container(border=True):
        st.markdown("**No income is counted yet.** Only lines labelled Monthly Income count, because money coming in "
                    "is not always income. Is this your salary or regular income?")
        seen = f"seen in {c['months']} months" if c["months"] > 1 else "seen once"
        st.markdown(f"*{c['example'][:80]}* · **R {c['amount']:,.2f}** · {seen}")
        pat = st.text_input("Remember lines that contain", value=c["pattern"], key=f"inc_pat_{c['pattern']}",
                            help="Keep the payer's name. Reference numbers and dates change every month.")
        fits = rule_label(c["example"], c["amount"], pat, "Monthly Income") is not None
        if not fits: st.warning("These words are not in this line, so the rule would never apply to it.")
        c1, c2 = st.columns(2)
        if c1.button("Yes, count it as income", type="primary", disabled=not fits, use_container_width=True, key="inc_yes"):
            ok, msg, n = remember_rule(uid, pat, "Monthly Income")
            if ok: track("income_answered", answer="yes"); track("rule_remembered", source="income_prompt", lines_relabelled=n)
            if ok: done(f"Income counted: {n} line{'s' if n != 1 else ''} now Monthly Income. Future statements follow.")
            else: st.error(msg)
        if c2.button("No, it is not income", disabled=not fits, use_container_width=True, key="inc_no"):
            ok, msg, n = remember_rule(uid, pat, "Other Credits")
            if ok: track("income_answered", answer="no"); track("rule_remembered", source="income_prompt", lines_relabelled=n)
            if ok: done("Noted. Lines like this stay Other Credits and you will not be asked again.")
            else: st.error(msg)

# ---------------- AUTH
def sign_out(note=None):
    for k in list(st.session_state.keys()): del st.session_state[k]
    if note: st.session_state.flash = note
    st.rerun()

LOCK_LINE = "Your bank statements deserve a second lock."

def signed_in(uid_, name, locked):
    """Starts a session, for at most 24 hours. locked: signed in with the second lock (AAL2). Without it the account
    can explore but not add bank data ("lock when it matters", owner decision 2026-12-24)."""
    now = time.time()
    st.session_state.update(user_id=uid_, username=name, auth_stage=None, pending_uid=None, pending_name=None,
                            setup_secret=None, signed_in_at=now, last_seen=now, idle=False, locked=locked, locking=False)

def password_step(u, p):
    """The first factor. Returns the user_id or None, with the lockout applied."""
    if is_locked(u): st.error("Too many attempts. Please wait five minutes."); return None
    uid_ = login_user(u, p)
    if not uid_: record_failure(u); st.error("Invalid username or password")
    return uid_

REFUSED = {
    "already_used": "That code was just used. Wait for the next one in your authenticator app, then enter it once.",
    "wrong_code": "That code is not right. Use the newest code from the entry for this account in your authenticator "
                  "app (it shows the username), or one of your recovery codes.",
    "clock_off": "That code belongs to a different time. Set your phone and this computer to set the time "
                 "automatically, then try the newest code.",
    "no_lock": "This account has no code lock yet. Go back and sign in again to add one.",
    "key_unreadable": "Sign-in codes cannot be checked on this server right now (its key has changed). Use a "
                      "recovery code, or contact support.",
    "not_configured": "Sign-in codes are not configured on this server. Contact support.",
    "recovery_not_found": "That recovery code is not right, or was already used.",
}

def code_step():
    """Second factor for an account that has one: an authenticator code or a recovery code."""
    brand_header("One more step.", "Enter the 6-digit code from your authenticator app, or one of your recovery codes.", narrow=True)
    with st.form("code"):
        c = st.text_input("Code", max_chars=24, autocomplete="one-time-code")
        go = st.form_submit_button("Continue", type="primary")
    if st.button("Back"): st.session_state.update(auth_stage=None, pending_uid=None); st.rerun()
    if go:
        name = st.session_state.pending_name
        if is_locked(name): st.error("Too many attempts. Please wait five minutes."); return
        good, replacement = mfa.verify(st.session_state.pending_uid, c)
        if not good:
            record_failure(name)
            why = mfa.why_refused(st.session_state.pending_uid, c)
            logging.getLogger("ss.finance").warning("sign-in code refused: reason=%s", why)
            st.error(REFUSED.get(why, REFUSED["wrong_code"])); return
        reset_attempts(name)
        signed_in(st.session_state.pending_uid, name, locked=True)
        if replacement: st.session_state.show_codes = [replacement]
        done(f"Welcome back, {name}.")

def setup_step():
    """Adding the second lock: an authenticator app. Its key is shown once, then confirmed with a first code."""
    brand_header(LOCK_LINE, "Add a code from an authenticator app on your phone. It works offline and uses no data.", narrow=True)
    uid_ = st.session_state.user_id or st.session_state.pending_uid
    name = st.session_state.username or st.session_state.pending_name
    if mfa.status(uid_)["authenticator"]:   # finished meanwhile (another tab, a double submit): never show a live key
        st.session_state.update(user_id=None, locking=False, setup_secret=None, auth_stage="code", pending_uid=uid_,
                                pending_name=name, flash="The lock is already on for this account. "
                                                         "Enter the newest code from your authenticator app.")
        st.rerun()
    if not st.session_state.setup_secret:
        secret, msg = mfa.begin_setup(uid_)
        if not secret: st.error(msg); return
        st.session_state.setup_secret = secret
    secret = st.session_state.setup_secret
    st.markdown("**1. Get an authenticator app** on your phone: Google Authenticator, Microsoft Authenticator or similar.")
    st.markdown("**2. Add Second Story to the app.** In the app, tap **+** and **Scan a QR code**, then point "
                "your phone at this code:")
    st.image(totp.qr_svg(totp.setup_link(secret, name)), width=220)
    st.caption("Already on the phone that has the app? Tap the button instead.")
    st.link_button("Add to my authenticator app", totp.setup_link(secret, name))
    st.markdown("Can't scan? In the app, choose *enter a setup key*, pick *time based*, and type this key "
                "**into the app**, not below:")
    st.code(totp.group(secret), language=None)
    with st.form("confirm"):
        c = st.text_input("3. Type the 6-digit code the app now shows", max_chars=48, autocomplete="one-time-code",
                          placeholder="123456")
        go = st.form_submit_button("Turn on the lock", type="primary")
    if st.button("Not now" if st.session_state.user_id else "Back"):
        st.session_state.update(locking=False, auth_stage=None, pending_uid=None, setup_secret=None); st.rerun()
    if go:
        entered = c.replace(" ", "")
        if not entered:
            st.error("Enter the 6-digit code your authenticator app shows."); return
        if len(entered) > 6 or any(ch.isalpha() for ch in entered):
            st.error("That looks like the setup key. Type the key into your authenticator app, "
                     "then enter the 6-digit code the app shows."); return
        good, msg, codes = mfa.confirm_setup(uid_, entered)
        if not good and "already set up" in msg: st.rerun()   # the check at the top moves on to the code step
        if not good: st.error(msg); return
        signed_in(uid_, name, locked=True)
        st.session_state.show_codes = codes
        done("The second lock is on. You can add your statement now.", UPLOAD)

def show_codes():
    """Recovery codes, shown once: they are stored only as hashes and cannot be shown again."""
    codes = st.session_state.show_codes
    brand_header("Save your recovery codes.", "Each one signs you in once if you lose this device. "
                 "Write them down or keep them somewhere safe: they will not be shown again.", narrow=True)
    st.code("\n".join(codes), language=None)
    if st.button("I have saved them", type="primary"): st.session_state.show_codes = None; st.rerun()

def idle_step():
    """Away for over an hour but within the 24 hours: the password alone resumes, as NIST allows at AAL2."""
    name = st.session_state.username
    brand_header("Welcome back.", f"You were away for over an hour. Enter the password for {name} to continue.", narrow=True)
    with st.form("resume"):
        p = st.text_input("Password", type="password")
        go = st.form_submit_button("Continue", type="primary")
    if st.button("Sign out instead"): sign_out()
    if go and password_step(name, p) == st.session_state.user_id:
        reset_attempts(name); st.session_state.update(idle=False, last_seen=time.time()); st.rerun()

if st.session_state.flash and not st.session_state.user_id:
    st.toast(st.session_state.flash, icon=":material/info:"); st.session_state.flash = None

if st.session_state.user_id:   # session limits, checked on every interaction
    _now = time.time()
    if _now - st.session_state.signed_in_at > SESSION_MAX_S:
        sign_out("Your session ended after 24 hours. Please sign in again.")
    if not st.session_state.idle and _now - st.session_state.last_seen > SESSION_IDLE_S:
        st.session_state.idle = True
    if st.session_state.idle:
        idle_step(); st.stop()
    st.session_state.last_seen = _now

if not st.session_state.user_id:
    if not mfa.configured():
        brand_header("Sign-in is unavailable.", "", narrow=True)
        st.error(mfa.NOT_CONFIGURED); st.stop()
    if st.session_state.auth_stage == "code": code_step(); st.stop()
    if st.session_state.auth_stage == "lock": setup_step(); st.stop()
    brand_header('See where your money <em class="ss">actually goes.</em>', "Your statements, checked line by line, in one private place.", narrow=True)
    tab_l, tab_r = st.tabs(["Login", "Register"])
    with tab_l:
        with st.form("login"):
            u = st.text_input("Username"); p = st.text_input("Password", type="password")
            go_in = st.form_submit_button("Login", type="primary")
        if go_in:
            uid_ = password_step(u, p)
            if uid_ and mfa.enabled(uid_):
                st.session_state.update(auth_stage="code", pending_uid=uid_, pending_name=u); st.rerun()
            elif uid_ and has_bank_data(uid_):   # data saved before the lock existed: lock it first
                reset_attempts(u); st.session_state.update(auth_stage="lock", pending_uid=uid_, pending_name=u); st.rerun()
            elif uid_:
                reset_attempts(u); signed_in(uid_, u, locked=False); done(f"Welcome back, {u}.")
    with tab_r:
        with st.form("register"):
            nu = st.text_input("Choose username", key="reg_u", help="3 to 50 characters: letters, numbers, dot, dash or underscore.")
            np_ = st.text_input("Choose password", type="password", key="reg_p", help="At least 8 characters.")
            make = st.form_submit_button("Create account")
        if make:
            ok, msg = register_user(nu, np_)
            if ok:  # straight in: the lock is asked for before the first statement, not now
                signed_in(login_user(nu, np_), nu, locked=False); st.session_state.new_account = True
                done("Account ready. Start by uploading a statement.", UPLOAD)
            else: st.error(msg)
    st.stop()

if st.session_state.show_codes: show_codes(); st.stop()
if st.session_state.locking: setup_step(); st.stop()

uid = st.session_state.user_id
sidebar_logo(); st.sidebar.markdown(f"**User:** {st.session_state.username}")
if st.sidebar.button("Logout"): sign_out()
if st.session_state.locked and st.sidebar.button("New recovery codes", help="Lost them, or someone else saw them? "
                                                 "Every old code stops working at once."):
    new_codes = mfa.replace_recovery_codes(uid)
    if new_codes: st.session_state.show_codes = new_codes; st.rerun()
if not st.session_state.consent_loaded:  # once per session; decide_consent keeps it current afterwards
    st.session_state.update(consent=get_consent(uid, PURPOSE), consent_loaded=True)
rules = get_user_rules(uid)  # this user's personal rules only; never a shared file
df = load_ledger(uid, rules)
if st.session_state.goto: st.session_state["main_tab"] = st.session_state.goto; st.session_state.goto = None
if st.session_state.flash: st.toast(st.session_state.flash, icon=":material/check_circle:"); st.session_state.flash = None
brand_header('Every line, checked <em class="ss">before it counts.</em>', "Upload a statement, review what does not add up, and see what you really earn, spend and save.")
if st.session_state.err: st.error(st.session_state.err, icon=":material/error:"); st.session_state.err = None
if needs_consent_prompt(st.session_state.consent): consent_prompt()
# keyed so the open tab survives reruns; the app also moves you to the next step after each main action
t_up, t_check, t_ref, t_rec, t_vault = st.tabs(TABS, key="main_tab", on_change="rerun")
pend = st.session_state.pending

# ---------------- 1 UPLOAD
with t_up:
    section("Step 1", 'Bring a statement <em class="ss">and a receipt.</em>')
    if not st.session_state.locked:   # lock when it matters: before the first bank data
        st.subheader(LOCK_LINE, anchor=False)
        st.markdown("Before your first statement, add a code from an authenticator app on your phone. "
                    "It takes a minute, works offline and uses no data.")
        if st.button("Add the second lock", type="primary"): st.session_state.locking = True; st.rerun()
    else:
        col_pdf, col_rcpt = st.columns(2, gap="large")
        with col_pdf:
            st.markdown("#### Bank statement")
            pdf = st.file_uploader("Drop your ABSA PDF statement here", type="pdf", key=f"statement_{st.session_state.up_nonce}")
            if pdf:
                fb = pdf.getvalue(); fh = sha(fb); existing = get_document_by_hash(uid, fh)
                if pend and pend["hash"] == fh:
                    st.info("This statement is read and waiting for your check.")
                    if st.button("Continue to Check", type="primary", use_container_width=True): done("Your statement is ready to check.", CHECK)
                elif existing:
                    st.warning(f"You already saved this exact file as '{existing['display_name']}'.")
                    st.caption("A fresh read replaces the saved copy only when you save it in step 2. Discarding keeps what you have.")
                    if st.button("Read it again to replace it", use_container_width=True):
                        read_statement(pdf.name, fb, fh, replaces=existing["doc_id"])
                elif st.button("Read and check statement", type="primary", use_container_width=True):
                    read_statement(pdf.name, fb, fh)
            elif pend:
                st.info(f"'{pend['name']}' is read and waiting for your check.")
                if st.button("Continue to Check", type="primary", use_container_width=True, key="cont_check"): done("Your statement is ready to check.", CHECK)
        with col_rcpt:
            st.markdown("#### Receipt")
            st.caption("Match a paid receipt to the exact payment in your ledger.")
            use_cam = st.toggle("Take a photo instead", key="use_cam")
            rk = st.session_state.rc_nonce
            img = st.camera_input("Photograph the receipt", key=f"cam_{rk}") if use_cam else st.file_uploader("Upload a receipt photo", type=["jpg", "jpeg", "png"], key=f"receipt_{rk}")
            if img:
                ib = img.getvalue()
                try:
                    rec = parse_receipt_ocr(ib)
                except Exception:
                    rec = {"amount": 0.0}; st.warning("We could not read this photo automatically. Type the amount from the receipt below.")
                amount = st.number_input("Amount on the receipt (correct it if needed)", value=float(rec["amount"]), min_value=0.0, step=0.01, format="%.2f")
                cands = candidate_matches(df, amount) if not df.empty else pd.DataFrame()
                if amount <= 0: st.info("Enter the amount on the receipt to find the payment.")
                elif cands.empty: st.info("No unmatched payment of this exact amount in your ledger. Save the statement that covers this date first.")
                else:
                    label = {int(r["id"]): f"{r['date']:%d %b %Y} · {r['description'][:40]} · R {abs(r['amount']):,.2f}" for _, r in cands.iterrows()}
                    pick = st.selectbox("Which payment is this?", list(label), format_func=label.get)
                    if st.button("Match receipt to this payment", type="primary", use_container_width=True):
                        ok, msg = match_receipt(uid, int(pick), getattr(img, "name", None) or "receipt.jpg", f"Receipt R {amount:,.2f}", sha(ib))
                        if ok: track("receipt_matched"); st.session_state.rc_nonce += 1; done(f"Receipt matched: {label[int(pick)]}")
                        else: st.error(msg)

# ---------------- 2 CHECK
with t_check:
    section("Step 2", 'Nothing counts <em class="ss">until it adds up.</em>',
            "Each line must agree with the running balance. If it does not, we show you why and let you decide. Nothing is deleted silently.")
    if not pend:
        empty("Upload a statement in step 1 to watch each line being checked.")
        if st.button("Go to Upload", key="check_to_up"): done("Choose a statement to upload.", UPLOAD)
    else:
        rkey = pend["hash"][:12]
        def keep_review(k=f"ledger_review_{rkey}"):
            st.session_state.pending["review"] = st.session_state[k]["review"]
        res = review_ledger(pend["df"], pend["report"], rkey, keep_review, animate=not pend["seen"], epoch=st.session_state.epoch, rules=rules)
        pend["seen"] = True
        if res.get("save") is not None:
            rv = res["save"] or {}
            actions = {int(k): v for k, v in (rv.get("actions") or {}).items()}
            cats = {int(k): v for k, v in (rv.get("cats") or {}).items()}
            clean = apply_review(pend["df"], actions, cats, rules)
            if clean.empty: fail("Every line was left out, so there is nothing to save.")
            else:
                span = f"{clean['date'].min():%d %b %Y} to {clean['date'].max():%d %b %Y}"
                replaced = bool(pend.get("replaces"))
                if replaced:  # the old copy goes only now, once the user has checked the fresh read
                    ok, msg = delete_document_bundle(pend["replaces"], uid)
                    if not ok: fail(msg)
                    pend["replaces"] = None
                try:
                    out = save_statement(uid, pend["name"], f"Statement: {span}", pend["hash"], clean)
                except Exception as e:
                    logging.getLogger("ss.finance").error("statement save failed: %s", describe_failure(e))
                    fail("The statement could not be saved. " + ("The old copy was already removed: press Save again to store the fresh read."
                         if replaced else "Nothing was stored, so you can try again."))
                else:
                    track("statement_saved", lines_saved=int(out["inserted"]), duplicates_skipped=int(out["already_in_ledger"]),
                          months=int(clean["date"].dt.to_period("M").nunique()))
                    msg = f"Saved {out['inserted']} transactions."
                    if out["already_in_ledger"]: msg += f" {out['already_in_ledger']} were already in your ledger and were not added twice."
                    st.session_state.update(pending=None, up_nonce=st.session_state.up_nonce + 1); done(msg, REFLECT)
        if st.button("Discard this read", key="discard"):
            st.session_state.update(pending=None, up_nonce=st.session_state.up_nonce + 1); done("Discarded. Nothing was saved.", UPLOAD)

# ---------------- 3 REFLECT
with t_ref:
    section("Step 3", 'What it really <em class="ss">looks like.</em>')
    if df.empty:
        empty("Your months appear here once a statement has been checked and saved.")
        if st.button("Go to Upload", key="ref_to_up"): done("Choose a statement to upload.", UPLOAD)
    else:
        ask_income(df)
        reflect(df)

# ---------------- 4 RECONCILE
with t_rec:
    section("Step 4", 'Make every line <em class="ss">yours.</em>', "Change a category and it is saved straight away. Reflect updates with it.")
    if df.empty:
        empty("Your saved lines appear here.")
        if st.button("Go to Upload", key="rec_to_up"): done("Choose a statement to upload.", UPLOAD)
    else:
        ask_remember()
        res = saved_ledger(df, epoch=st.session_state.epoch)
        change = res.get("recat")
        if change:
            row = df[df["id"] == int(change["id"])]
            n, msg = update_mysql_records(pd.DataFrame([dict(id=int(change["id"]), category=change["cat"])]), uid)
            if n and not row.empty:
                track("line_relabelled")
                r = row.iloc[0]; pat = suggest_pattern(r["description"])
                # ask once whether to remember it, if a rule could ever label lines like this one
                if rule_can_apply(change["cat"], float(r["amount"])) and len(pat) >= 4 and pat not in st.session_state.asked:
                    st.session_state.teach = dict(id=int(r["id"]), desc=str(r["description"]), amount=float(r["amount"]), cat=change["cat"], pattern=pat)
                done(f"Saved: {r['description'][:40]} is now {change['cat']}.")
            else: fail(msg if not n else "That line is no longer in your ledger.")

# ---------------- 5 VAULT
with t_vault:
    section("Vault", 'Your financial <em class="ss">archive.</em>', "Every statement and receipt you saved. Rename them, or remove them with their lines.")
    docs = get_user_documents(uid)
    if not docs:
        empty("No documents yet.")
        if st.button("Go to Upload", key="vault_to_up"): done("Choose a statement to upload.", UPLOAD)
    for doc in docs:
        n_tx = int((df["doc_id"] == doc["doc_id"]).sum()) if not df.empty and "doc_id" in df else 0
        is_receipt = doc.get("file_type") == "receipt"
        with st.container(border=True):
            c1, c2, c3 = st.columns([4, 2, 2], vertical_alignment="bottom")
            name = c1.text_input("Name", value=doc["display_name"], key=f"rn_{doc['doc_id']}")
            c1.caption(f"Uploaded {doc['upload_date']:%d %b %Y %H:%M} · " + ("receipt" if is_receipt else f"{n_tx} transactions"))
            if c2.button("Save name", key=f"sv_{doc['doc_id']}", disabled=name.strip() == doc["display_name"], use_container_width=True):
                ok, msg = rename_document(doc["doc_id"], name, uid)
                if ok: done(f"Renamed to '{name.strip()}'.")
                else: c2.error(msg)
            sure = c3.checkbox("Also un-match its payment" if is_receipt else f"Also remove {n_tx} transactions", key=f"ok_{doc['doc_id']}")
            if c3.button("Delete", key=f"del_{doc['doc_id']}", disabled=not sure, use_container_width=True):
                ok, msg = delete_document_bundle(doc["doc_id"], uid)
                if ok: done(f"Removed '{doc['display_name']}'.")
                else: c3.error(msg)
    my_rules = list_user_rules(uid)
    if my_rules:
        with st.expander(f"Your labelling rules ({len(my_rules)})"):
            st.caption("Lines that contain these words get this label in every new statement. Only you see and use them. "
                       "Forgetting a rule leaves the lines it already labelled as they are; change those in Reconcile.")
            for r in my_rules:
                a, b = st.columns([5, 1], vertical_alignment="center")
                a.markdown(f"`{r['pattern']}` → **{r['category']}**")
                if b.button("Forget", key=f"forget_{r['rule_id']}", use_container_width=True):
                    ok, msg = delete_user_rule(uid, r["rule_id"])
                    if ok: done(f"Forgot the rule for '{r['pattern']}'.")
                    else: b.error(msg)
    if analytics_configured():
        with st.expander("Usage counts"):
            st.caption(CONSENT_TEXT["body"] + " " + CONSENT_TEXT["never"])
            c = st.session_state.consent
            on = consent_given(c)
            st.markdown("Currently **on**." if on else "Currently **off**.")
            if c and c.get("decided_at"): st.caption(f"Last changed {c['decided_at']:%d %b %Y}.")
            if st.button("Turn off" if on else "Turn on", key="consent_toggle"): decide_consent(not on)
            st.caption("Turning off stops sending from now on. Counts sent earlier stay under your code, never your username.")
