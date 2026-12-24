"""Boots main.py with the database and PDF libraries stubbed, so the layout and logic path can be tested anywhere."""
import os, sys, types, datetime, time
ROOT = os.path.dirname(os.path.dirname(__file__)); sys.path.insert(0, ROOT); os.chdir(ROOT)
from streamlit.testing.v1 import AppTest

import pytest

@pytest.fixture(autouse=True)
def _restore_modules():
    """Stubs replace real modules only for the test that made them; later test files get the real ones back."""
    saved = dict(sys.modules)
    yield
    # Forget the app's own modules and the stubs a test imported, so none keeps a stub. Keep new library modules
    # (numpy, pandas, pyarrow ...): they never import the stubs, and compiled ones cannot be loaded twice in a process.
    def first_party(m): f = getattr(m, "__file__", None); return not f or os.path.abspath(f).startswith(ROOT + os.sep)
    for name in [n for n in sys.modules if n not in saved and first_party(sys.modules[n])]: del sys.modules[name]
    sys.modules.update(saved)
    for name in STUBBED:  # put back the real submodule on its package too
        parent, _, child = name.rpartition(".")
        if parent in sys.modules:
            if name in saved: setattr(sys.modules[parent], child, saved[name])
            elif hasattr(sys.modules[parent], child): delattr(sys.modules[parent], child)
    STUBBED.clear()

STUBBED = set()

def stub(name, **kw):
    """Replaces a module, also as an attribute of its package: 'from database import x' reads the attribute."""
    m = types.ModuleType(name); m.__dict__.update(kw); sys.modules[name] = m; STUBBED.add(name)
    parent, _, child = name.rpartition(".")
    if parent in sys.modules: setattr(sys.modules[parent], child, m)

ROWS = []
MFA = {"configured": True, "enabled": True, "data": False}   # what the stubbed second-factor and data checks report
CONSENT = [None]   # what get_consent returns in the stubbed app
def tx(i, d, desc, amt, bal, cat="Uncategorized"): ROWS.append(dict(id=i, user_id=1, doc_id=1, date=d, description=desc, amount=amt, balance=bal, category=cat, receipt_matched=0))
tx(1, "2026-01-01", "OPENING", 0.0, 9000); tx(2, "2026-01-02", "SALARY ACME PAYROLL", 10000.0, 19000); tx(3, "2026-01-03", "TRANSFER TO SAVINGS OWN ACCOUNT", -2000.0, 17000)
tx(4, "2026-01-04", "CHECKERS", -1000.0, 16000); tx(5, "2026-02-02", "SALARY ACME PAYROLL", 10000.0, 26000, "Internal Transfers"); tx(6, "2026-02-03", "RENT", -7000.0, 19000)

def boot():
    stub("logic.parsers", parse_absa_robust=lambda b: [], read_statement_pdf=lambda b: ([], "not_absa"),
         STATEMENT_PROBLEMS={"not_absa": "x"}, parse_receipt_ocr=lambda b: {"text": "", "amount": 0.0})
    stub("database.db_manager", init_db=lambda: True, login_user=lambda u, p: 1, register_user=lambda u, p: (True, "ok"), get_user_transactions=lambda uid: ROWS,
         get_user_documents=lambda uid: [dict(doc_id=1, display_name="Statement: Jan 26", upload_date=datetime.datetime(2026, 2, 1))], get_document_by_hash=lambda u, h: None,
         delete_document_bundle=lambda *a: (True, "ok"), rename_document=lambda *a: (True, "ok"), update_mysql_records=lambda df, uid: (len(df), "ok"), get_db_connection=lambda: None,
         get_user_rules=lambda uid: {}, list_user_rules=lambda uid: [], preview_rule=lambda *a: 0, remember_rule=lambda *a: (True, "ok", 0),
         delete_user_rule=lambda *a: (True, "ok"), get_consent=lambda uid, p: CONSENT[0], record_consent=lambda *a: (True, "ok"),
         failed_logins=lambda *a: 0, add_failed_login=lambda *a: None, clear_failed_logins=lambda *a: None,
         SESSION_MAX_S=24 * 3600, SESSION_IDLE_S=3600, has_bank_data=lambda uid: MFA["data"])
    stub("database.second_factor", configured=lambda: MFA["configured"], enabled=lambda uid: MFA["enabled"],
         status=lambda uid: {"enabled": MFA["enabled"], "authenticator": MFA["enabled"], "passkeys": 0, "recovery_left": 8},
         NOT_CONFIGURED="Sign-in codes are not configured on this server.",
         begin_setup=lambda uid: ("JBSWY3DPEHPK3PXP", "Started."),
         confirm_setup=lambda uid, c: (True, "on", ["AAAA-BBBB-CCCC-DDDD-EEEE"]) if c == "123456" else (False, "That code is not right.", []),
         verify=lambda uid, c: (c == "123456", None), why_refused=lambda uid, c: "wrong_code", REFUSED={"wrong_code": "That code is not right."})
    stub("database.ingest", save_statement=lambda *a: dict(doc_id=1, inserted=0, already_in_ledger=0), describe_failure=lambda e: type(e).__name__); stub("database.receipts", match_receipt=lambda *a: (True, "ok"))

def signed_in(at, age_s=0, idle_s=0, locked=True):
    now = time.time()
    at.session_state["user_id"] = 1; at.session_state["username"] = "tester"; at.session_state["locked"] = locked
    at.session_state["signed_in_at"] = now - age_s; at.session_state["last_seen"] = now - idle_s

def test_logged_in_app_renders_without_errors():
    boot(); at = AppTest.from_file(os.path.join(ROOT, "main.py"), default_timeout=60)
    signed_in(at); at.run()
    assert not at.exception, at.exception
    assert [t.label for t in at.tabs][:5] == ["1 · Upload", "2 · Check", "3 · Reflect", "4 · Reconcile", "5 · Vault"]
    assert any("Upload a statement in step 1" in m.value for m in at.markdown)  # Check tab empty state

def test_login_screen_renders():
    boot(); at = AppTest.from_file(os.path.join(ROOT, "main.py"), default_timeout=60); at.run()
    assert not at.exception and [t.label for t in at.tabs] == ["Login", "Register"]

def _app(monkeypatch, configured, decision):
    for k in ("SS_ANALYTICS_TOPIC", "SS_ANALYTICS_PEPPER"): monkeypatch.delenv(k, raising=False)
    if configured:
        monkeypatch.setenv("SS_ANALYTICS_TOPIC", "projects/example/topics/events"); monkeypatch.setenv("SS_ANALYTICS_PEPPER", "synthetic-pepper")
    CONSENT[0] = decision; boot()
    at = AppTest.from_file(os.path.join(ROOT, "main.py"), default_timeout=60)
    signed_in(at); at.run()
    assert not at.exception, at.exception
    return at

def _keys(at): return {b.key for b in at.button}

def test_no_consent_prompt_while_analytics_is_off(monkeypatch):
    at = _app(monkeypatch, False, None)
    assert not {"consent_yes", "consent_no", "consent_toggle"} & _keys(at)

def test_consent_prompt_offers_yes_and_no_equally(monkeypatch):
    at = _app(monkeypatch, True, None)
    yes, no = at.button(key="consent_yes"), at.button(key="consent_no")
    assert yes.proto.type == no.proto.type     # neither is styled as the default choice

def test_saying_no_hides_the_prompt_and_vault_can_turn_it_on(monkeypatch):
    from logic.analytics import CONSENT_VERSION
    at = _app(monkeypatch, True, None)
    at.button(key="consent_no").click().run()
    assert not at.exception and "consent_yes" not in _keys(at)
    assert at.session_state["consent"] == {"version": CONSENT_VERSION, "granted": False}
    assert at.button(key="consent_toggle").label == "Turn on"

def test_an_answer_to_older_text_asks_again(monkeypatch):
    at = _app(monkeypatch, True, {"version": "2020-01-01.0", "granted": True})
    assert "consent_yes" in _keys(at)


# ---------- sign-in: NIST AAL2 (password, then a code), lock when it matters ----------

def _login(at, enabled=True, data=False):
    MFA.update(configured=True, enabled=enabled, data=data)
    at.run()
    at.text_input[0].input("tester"); at.text_input[1].input("tester-password"); at.button[0].click().run()
    assert not at.exception, at.exception

def test_password_alone_does_not_sign_in():
    boot(); at = AppTest.from_file(os.path.join(ROOT, "main.py"), default_timeout=60)
    _login(at)
    assert at.session_state["user_id"] is None and at.session_state["auth_stage"] == "code"
    at.text_input[0].input("000000"); at.button[0].click().run()
    assert at.session_state["user_id"] is None and any("not right" in e.value for e in at.error)
    at.text_input[0].input("123456"); at.button[0].click().run()
    assert at.session_state["user_id"] == 1 and not at.exception

def _labels(at): return [b.label for b in at.button]

def test_no_lock_yet_signs_straight_in_and_asks_before_the_first_statement():
    boot(); at = AppTest.from_file(os.path.join(ROOT, "main.py"), default_timeout=60)
    _login(at, enabled=False)
    assert at.session_state["user_id"] == 1 and at.session_state["locked"] is False
    assert [t.label for t in at.tabs][:5] == ["1 · Upload", "2 · Check", "3 · Reflect", "4 · Reconcile", "5 · Vault"]
    assert "Add the second lock" in _labels(at) and not at.get("file_uploader")   # no upload without the lock
    assert any("Upload a statement in step 1" in m.value for m in at.markdown)          # the other tabs still render
    next(b for b in at.button if b.label == "Add the second lock").click().run()
    assert any("JBSW Y3DP EHPK 3PXP" in c.value for c in at.code) and not at.tabs
    at.text_input[0].input("JBSW Y3DP EHPK 3PXP"); next(b for b in at.button if b.label == "Turn on the lock").click().run()
    assert any("setup key" in e.value for e in at.error) and at.session_state["locked"] is False   # key typed in the wrong box
    at.text_input[0].input("123456"); next(b for b in at.button if b.label == "Turn on the lock").click().run()
    assert at.session_state["locked"] is True
    assert any("AAAA-BBBB-CCCC-DDDD-EEEE" in c.value for c in at.code)   # recovery codes, shown once
    next(b for b in at.button if b.label == "I have saved them").click().run()
    assert at.get("file_uploader") and "Add the second lock" not in _labels(at)

def test_not_now_returns_to_the_app_without_the_lock():
    boot(); at = AppTest.from_file(os.path.join(ROOT, "main.py"), default_timeout=60)
    _login(at, enabled=False)
    next(b for b in at.button if b.label == "Add the second lock").click().run()
    next(b for b in at.button if b.label == "Not now").click().run()
    assert at.session_state["locked"] is False and at.tabs and "Add the second lock" in _labels(at)

def test_an_account_with_data_but_no_lock_locks_at_sign_in():
    boot(); at = AppTest.from_file(os.path.join(ROOT, "main.py"), default_timeout=60)
    _login(at, enabled=False, data=True)
    MFA["data"] = False
    assert at.session_state["user_id"] is None and at.session_state["auth_stage"] == "lock" and not at.tabs
    at.text_input[0].input("123456"); next(b for b in at.button if b.label == "Turn on the lock").click().run()
    assert at.session_state["user_id"] == 1 and at.session_state["locked"] is True

def test_sign_in_is_refused_without_the_code_key():
    MFA["configured"] = False; boot()
    at = AppTest.from_file(os.path.join(ROOT, "main.py"), default_timeout=60); at.run()
    MFA["configured"] = True
    assert not at.tabs and any("not configured" in e.value for e in at.error)

def test_an_idle_hour_asks_for_the_password_again():
    boot(); at = AppTest.from_file(os.path.join(ROOT, "main.py"), default_timeout=60)
    signed_in(at, age_s=7200, idle_s=3601); at.run()
    assert at.session_state["idle"] and not at.tabs
    at.text_input[0].input("tester-password"); at.button[0].click().run()
    assert not at.session_state["idle"] and [t.label for t in at.tabs][:1] == ["1 · Upload"]

def test_sessions_end_after_24_hours():
    boot(); at = AppTest.from_file(os.path.join(ROOT, "main.py"), default_timeout=60)
    signed_in(at, age_s=24 * 3600 + 1); at.run()
    assert at.session_state["user_id"] is None and [t.label for t in at.tabs] == ["Login", "Register"]
