"""Boots main.py with the database and PDF libraries stubbed, so the layout and logic path can be tested anywhere."""
import os, sys, types, datetime
ROOT = os.path.dirname(os.path.dirname(__file__)); sys.path.insert(0, ROOT); os.chdir(ROOT)
from streamlit.testing.v1 import AppTest

import pytest

@pytest.fixture(autouse=True)
def _restore_modules():
    """Stubs replace real modules only for the test that made them; later test files get the real ones back."""
    saved = dict(sys.modules)
    yield
    for name in [n for n in sys.modules if n not in saved]: del sys.modules[name]
    sys.modules.update(saved)

def stub(name, **kw):
    m = types.ModuleType(name); m.__dict__.update(kw); sys.modules[name] = m

ROWS = []
CONSENT = [None]   # what get_consent returns in the stubbed app
def tx(i, d, desc, amt, bal, cat="Uncategorized"): ROWS.append(dict(id=i, user_id=1, doc_id=1, date=d, description=desc, amount=amt, balance=bal, category=cat, receipt_matched=0))
tx(1, "2026-01-01", "OPENING", 0.0, 9000); tx(2, "2026-01-02", "SALARY ACME PAYROLL", 10000.0, 19000); tx(3, "2026-01-03", "TRANSFER TO SAVINGS OWN ACCOUNT", -2000.0, 17000)
tx(4, "2026-01-04", "CHECKERS", -1000.0, 16000); tx(5, "2026-02-02", "SALARY ACME PAYROLL", 10000.0, 26000, "Internal Transfers"); tx(6, "2026-02-03", "RENT", -7000.0, 19000)

def boot():
    stub("logic.parsers", parse_absa_robust=lambda b: [], parse_receipt_ocr=lambda b: {"text": "", "amount": 0.0})
    stub("database.db_manager", init_db=lambda: True, login_user=lambda u, p: 1, register_user=lambda u, p: (True, "ok"), get_user_transactions=lambda uid: ROWS,
         get_user_documents=lambda uid: [dict(doc_id=1, display_name="Statement: Jan 26", upload_date=datetime.datetime(2026, 2, 1))], get_document_by_hash=lambda u, h: None,
         delete_document_bundle=lambda *a: (True, "ok"), rename_document=lambda *a: (True, "ok"), update_mysql_records=lambda df, uid: (len(df), "ok"), get_db_connection=lambda: None,
         get_user_rules=lambda uid: {}, list_user_rules=lambda uid: [], preview_rule=lambda *a: 0, remember_rule=lambda *a: (True, "ok", 0),
         delete_user_rule=lambda *a: (True, "ok"), get_consent=lambda uid, p: CONSENT[0], record_consent=lambda *a: (True, "ok"),
         failed_logins=lambda *a: 0, add_failed_login=lambda *a: None, clear_failed_logins=lambda *a: None)
    stub("database.ingest", save_statement=lambda *a: dict(doc_id=1, inserted=0, already_in_ledger=0)); stub("database.receipts", match_receipt=lambda *a: (True, "ok"))

def test_logged_in_app_renders_without_errors():
    boot(); at = AppTest.from_file(os.path.join(ROOT, "main.py"), default_timeout=60)
    at.session_state["user_id"] = 1; at.session_state["username"] = "tester"; at.run()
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
    at.session_state["user_id"] = 1; at.session_state["username"] = "tester"; at.run()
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
