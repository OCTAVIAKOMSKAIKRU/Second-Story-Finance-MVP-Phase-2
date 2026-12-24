"""API v1 against a DISPOSABLE database (skipped unless SS_TEST_DB=1; it empties tables). Synthetic data only: the
statement reader is replaced by fixed synthetic lines, so no PDF or real statement is involved."""
import json
import os
import sys

import pytest

if os.getenv("SS_TEST_DB") != "1":
    pytest.skip("set SS_TEST_DB=1 and point DB_* at a disposable database", allow_module_level=True)
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))

from cryptography.fernet import Fernet

os.environ.setdefault("SS_TOTP_KEY", Fernet.generate_key().decode())   # a throwaway key for the test database only

from asgi_client import as_json, call, multipart
from api import app as api_app
from database import db_manager as db
from logic import totp

api = api_app.api
FAKE_PDF = b"%PDF-1.4 synthetic test bytes"
SYNTHETIC = [  # a running balance that ties out, except line 3, which is misread
    dict(date="2026-01-01", description="BALANCE BROUGHT FORWARD", amount=0.0, balance=1000.0),
    dict(date="2026-01-02", description="ACB CREDIT SYNTHETIC EMPLOYER", amount=5000.0, balance=6000.0),
    dict(date="2026-01-03", description="POS PURCHASE SYNTHETIC GROCER 120.50", amount=-120.50, balance=5879.50),
    dict(date="2026-01-04", description="DEBIT ORDER SYNTHETIC GYM", amount=-999.0, balance=5579.50),
    dict(date="2026-02-02", description="ACB CREDIT SYNTHETIC EMPLOYER", amount=5000.0, balance=10579.50),
]


def _upgrade():
    from alembic import command
    from alembic.config import Config
    command.upgrade(Config(os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic.ini")), "head")


@pytest.fixture(scope="module", autouse=True)
def clean_db():
    _upgrade()
    conn = db.get_db_connection(); c = conn.cursor()
    for t in ("transactions", "documents", "user_sessions", "user_rules", "consent_log", "login_attempts", "receipts",
              "recovery_codes", "users"):
        c.execute(f"DELETE FROM {t}")
    conn.commit(); conn.close()


@pytest.fixture(autouse=True)
def synthetic_reader(monkeypatch):
    monkeypatch.setattr(api_app, "parse_absa_robust", lambda data: [dict(r) for r in SYNTHETIC])


class Clock:
    """Moves the authenticator's 30-second step by hand, so each test code is fresh and replays can be tested."""
    step = 60_000_000

    @classmethod
    def next(cls):
        cls.step += 5
        return cls.step


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    monkeypatch.setattr(totp, "current_step", lambda now=None: Clock.step)


SECRETS = {}


def _enrol(name):
    """Register, sign in (password-only 'basic' session), add the lock. Returns (headers, recovery codes)."""
    call(api, "POST", "/users", **as_json({"username": name, "password": f"{name}-password"}))
    r = call(api, "POST", "/sessions", **as_json({"username": name, "password": f"{name}-password"}))
    assert r.status == 201 and r.json()["stage"] == "basic" and r.json()["lock_required_now"] is False, r.body
    setup = {"authorization": f"Bearer {r.json()['token']}"}
    r = call(api, "POST", "/second-factor", headers=setup)
    assert r.status == 201, r.body
    SECRETS[name] = r.json()["secret"]
    Clock.next()
    r = call(api, "POST", "/second-factor/confirm", **_with(setup, {"code": totp.code_at(SECRETS[name], Clock.step)}))
    assert r.status == 201 and r.json()["stage"] == "aal2", r.body
    assert call(api, "GET", "/consent", headers=setup).status == 401   # the password-only token is ended
    return {"authorization": f"Bearer {r.json()['token']}"}, r.json()["recovery_codes"]


def _with(headers, data):
    body = as_json(data)
    return {"body": body["body"], "headers": {**body["headers"], **headers}}


def _user(name):
    return _enrol(name)[0]


def _sign_in(name, code=None, headers=None, password=None):
    data = {"username": name, "password": password or f"{name}-password"}
    if code is not None:
        data["code"] = code
    return call(api, "POST", "/sessions", **_with(headers or {}, data))


def _sql(q, *p):
    conn = db.get_db_connection(); c = conn.cursor(); c.execute(q, p)
    rows = c.fetchall() if c.with_rows else None
    conn.commit(); conn.close(); return rows


def test_registration_ceiling_is_a_429():
    n = _sql("SELECT COUNT(*) FROM users WHERE created_at > NOW() - INTERVAL %s SECOND", db.REGISTRATION_WINDOW_S)[0][0]
    try:
        for i in range(db.REGISTRATION_LIMIT - n):
            assert call(api, "POST", "/users", **as_json({"username": f"cap_{i}_t", "password": "ceiling-password"})).status == 201
        r = call(api, "POST", "/users", **as_json({"username": "one_more_t", "password": "ceiling-password"}))
        assert r.status == 429 and r.json()["error"]["code"] == "busy"
    finally:
        _sql("UPDATE users SET created_at = NOW() - INTERVAL 1 DAY")


def test_register_rules():
    assert call(api, "POST", "/users", **as_json({"username": "x", "password": "long-enough-1"})).status == 400
    assert call(api, "POST", "/users", **as_json({"username": "reg_t", "password": "long-enough-1"})).status == 201
    r = call(api, "POST", "/users", **as_json({"username": "reg_t", "password": "long-enough-1"}))
    assert r.status == 409 and "taken" in r.json()["error"]["message"]


def test_sessions_store_only_a_hash_and_end_on_sign_out():
    h = _user("sess_t")
    token = h["authorization"].split()[1]
    stored = [s for (s,) in _sql("SELECT session_id FROM user_sessions")]
    assert token not in stored and api_app._token_hash(token) in stored
    assert _sql("SELECT ip_address, user_agent FROM user_sessions WHERE session_id = %s", api_app._token_hash(token)) == [(None, None)]
    assert call(api, "GET", "/transactions", headers=h).status == 200
    assert call(api, "DELETE", "/sessions/current", headers=h).status == 204
    assert call(api, "GET", "/transactions", headers=h).status == 401


def test_password_only_sessions_reach_no_bank_data():
    """Lock when it matters: without the lock, a session can record consent and set up the lock, nothing else."""
    call(api, "POST", "/users", **as_json({"username": "basic_t", "password": "basic_t-password"}))
    r = _sign_in("basic_t")
    basic = {"authorization": f"Bearer {r.json()['token']}"}
    assert r.json()["stage"] == "basic" and r.json()["lock_required_now"] is False
    for method, path in [("GET", "/transactions"), ("GET", "/summary"), ("GET", "/documents"), ("GET", "/rules")]:
        r = call(api, method, path, headers=basic)
        assert r.status == 403 and r.json()["error"]["code"] == "lock_required", path
    up = multipart({"file": ("synthetic.pdf", FAKE_PDF)}, headers=basic)
    assert call(api, "POST", "/statements/check", **up).json()["error"]["code"] == "lock_required"
    assert call(api, "POST", "/statements", **up).json()["error"]["code"] == "lock_required"
    assert call(api, "GET", "/consent", headers=basic).status == 200
    assert call(api, "PUT", "/consent", **_with(basic, {"granted": False})).status == 200
    assert call(api, "GET", "/second-factor", headers=basic).json()["enabled"] is False
    assert call(api, "POST", "/second-factor", headers=basic).status == 201
    assert call(api, "POST", "/second-factor/confirm", **_with(basic, {"code": "000000"})).status == 400
    stored = _sql("SELECT totp_secret_enc FROM users WHERE username = 'basic_t'")[0][0]
    assert stored and not stored.isupper()   # stored encrypted, not as the base32 key
    assert call(api, "DELETE", "/sessions/current", headers=basic).status == 204


def test_an_account_with_data_but_no_lock_is_told_to_lock_now():
    h, _ = _enrol("legacy_data_t")
    up = multipart({"file": ("synthetic.pdf", FAKE_PDF)}, {"review": json.dumps({"actions": {}, "categories": {}})}, headers=h)
    assert call(api, "POST", "/statements", **up).status == 201
    # as if the data was saved before the lock existed
    _sql("UPDATE users SET totp_enabled_at = NULL WHERE username = 'legacy_data_t'")
    r = _sign_in("legacy_data_t")
    assert r.json()["stage"] == "basic" and r.json()["lock_required_now"] is True
    r = call(api, "GET", "/transactions", headers={"authorization": f"Bearer {r.json()['token']}"})
    assert r.status == 403 and r.json()["error"]["code"] == "lock_required"


def test_sign_in_needs_a_fresh_code_once_set_up():
    h, _ = _enrol("aal2_t")
    r = _sign_in("aal2_t")
    assert r.status == 401 and r.json()["error"]["code"] == "code_required"
    r = _sign_in("aal2_t", "123456")
    assert r.status == 401 and r.json()["error"]["code"] == "bad_code"
    code = totp.code_at(SECRETS["aal2_t"], Clock.step)        # the code used at setup: already spent
    assert _sign_in("aal2_t", code).json()["error"]["code"] == "bad_code"
    code = totp.code_at(SECRETS["aal2_t"], Clock.next())
    r = _sign_in("aal2_t", code)
    assert r.status == 201 and r.json()["stage"] == "aal2"
    again = _sign_in("aal2_t", code).json()["error"]
    assert again["code"] == "bad_code" and "just used" in again["message"]   # a code works once, and it says so
    assert call(api, "GET", "/second-factor", headers=h).json() == {"enabled": True, "authenticator": True, "passkeys": 0, "recovery_left": 8}


def test_wrong_codes_count_toward_the_lockout():
    _enrol("codelock_t")
    for _ in range(5):
        _sign_in("codelock_t", "000000")
    assert _sign_in("codelock_t", totp.code_at(SECRETS["codelock_t"], Clock.next())).status == 429


def test_recovery_codes_work_once_and_are_replaced():
    _, codes = _enrol("recover_t")
    assert len(codes) == 8 and len(set(codes)) == 8
    assert all(c not in str(_sql("SELECT code_hash FROM recovery_codes")) for c in codes)
    r = _sign_in("recover_t", codes[0].lower())
    assert r.status == 201, r.body
    new = r.json()["recovery_code_replacement"]
    assert new and new not in codes
    assert _sign_in("recover_t", codes[0]).status == 401
    assert _sign_in("recover_t", new).status == 201


def test_sessions_slide_for_an_hour_and_end_after_24_hours():
    h, _ = _enrol("idle_t")
    th = api_app._token_hash(h["authorization"].split()[1])
    left = _sql("SELECT TIMESTAMPDIFF(SECOND, NOW(), expires_at) FROM user_sessions WHERE session_id = %s", th)[0][0]
    assert 3500 < left <= 3600
    _sql("UPDATE user_sessions SET expires_at = NOW() + INTERVAL 60 SECOND WHERE session_id = %s", th)
    assert call(api, "GET", "/rules", headers=h).status == 200       # use moves the hour forward
    left = _sql("SELECT TIMESTAMPDIFF(SECOND, NOW(), expires_at) FROM user_sessions WHERE session_id = %s", th)[0][0]
    assert left > 3500
    # idle: refused, then resumed with the password alone (no code) because the old token comes with it
    _sql("UPDATE user_sessions SET expires_at = NOW() - INTERVAL 1 SECOND WHERE session_id = %s", th)
    r = call(api, "GET", "/rules", headers=h)
    assert r.status == 401 and r.json()["error"]["code"] == "idle"
    assert _sign_in("idle_t", password="wrong-password", headers=h).status == 401
    r = _sign_in("idle_t", headers=h)
    assert r.status == 201 and r.json()["stage"] == "aal2", r.body
    h2 = {"authorization": f"Bearer {r.json()['token']}"}
    assert call(api, "GET", "/rules", headers=h2).status == 200
    assert call(api, "GET", "/rules", headers=h).status == 401        # the old token is ended
    # past 24 hours from the first sign-in, nothing resumes: password and code again
    _sql("UPDATE user_sessions SET created_at = NOW() - INTERVAL 25 HOUR WHERE user_id = "
         "(SELECT user_id FROM users WHERE username = 'idle_t')")
    assert call(api, "GET", "/rules", headers=h2).status == 401
    r = _sign_in("idle_t", headers=h2)
    assert r.status == 401 and r.json()["error"]["code"] == "code_required"


def test_older_password_only_sessions_are_refused():
    h = _user("legacy_t")
    _sql("UPDATE user_sessions SET stage = 'password' WHERE session_id = %s", api_app._token_hash(h["authorization"].split()[1]))
    assert call(api, "GET", "/rules", headers=h).status == 401


def test_expired_sessions_are_refused():
    h = _user("expiry_t")
    _sql("UPDATE user_sessions SET expires_at = NOW() - INTERVAL 1 SECOND WHERE session_id = %s",
         api_app._token_hash(h["authorization"].split()[1]))
    assert call(api, "GET", "/transactions", headers=h).status == 401


def test_sign_in_lockout_and_cookie():
    _enrol("lock_t")
    for _ in range(5):
        assert call(api, "POST", "/sessions", **as_json({"username": "lock_t", "password": "wrong-password"})).status == 401
    r = call(api, "POST", "/sessions", **as_json({"username": "lock_t", "password": "lock_t-password"}))
    assert r.status == 429
    _sql("DELETE FROM login_attempts")
    r = _sign_in("lock_t", totp.code_at(SECRETS["lock_t"], Clock.next()))
    cookie = r.headers["set-cookie"][0]
    assert r.status == 201 and all(f in cookie for f in ("HttpOnly", "Secure", "SameSite=strict", "Path=/api/"))
    token = r.json()["token"]
    c = {"cookie": f"ssf_session={token}"}
    assert call(api, "GET", "/rules", headers=c).status == 200
    body = as_json({"pattern": "SYNTHETIC GYM", "category": "Health & Insurance"})
    assert call(api, "POST", "/rules", body=body["body"], headers={**body["headers"], **c}).status == 403
    assert call(api, "POST", "/rules", body=body["body"], headers={**body["headers"], **c, "x-requested-with": "ssf"}).status == 201


def test_statement_check_save_retry_and_summary():
    h = _user("flow_t")
    up = multipart({"file": ("synthetic.pdf", FAKE_PDF)}, headers=h)
    r = call(api, "POST", "/statements/check", **up)
    assert r.status == 200, r.body
    d = r.json()
    flagged = [l for l in d["lines"] if l["flagged"]]
    assert d["already_saved_as"] is None and d["report"]["needs_review"] == len(flagged) >= 1
    assert _sql("SELECT COUNT(*) FROM transactions t JOIN users u USING (user_id) WHERE u.username = 'flow_t'")[0][0] == 0  # check saves nothing

    review = json.dumps({"actions": {str(flagged[0]["index"]): "Keep as read"}, "categories": {}})
    save = multipart({"file": ("synthetic.pdf", FAKE_PDF)}, {"review": review}, headers=h)
    r = call(api, "POST", "/statements", **save)
    assert r.status == 201 and r.json()["inserted"] == 4 and r.json()["already_saved"] is False
    again = call(api, "POST", "/statements", **save)  # a queued retry stores nothing twice
    assert again.status == 200 and again.json()["already_saved"] is True
    assert len(call(api, "GET", "/transactions", headers=h).json()["transactions"]) == 4

    s = call(api, "GET", "/summary", headers=h).json()
    assert s["months"] == ["2026-01", "2026-02"] and set(s["periods"]) == {"all", "2026-01", "2026-02"}
    assert s["periods"]["all"]["income"] == 0  # a credit is not counted as income until the user says so
    assert s["income_question"]["pattern"]
    one = call(api, "GET", "/summary", headers=h, query="month=2026-02").json()
    assert set(one["periods"]) == {"2026-02"}
    assert call(api, "GET", "/summary", headers=h, query="month=2030-01").status == 404


def test_the_same_statement_again_is_kept_or_replaced_never_an_error():
    h = _user("dup_t")
    first = json.dumps({"actions": {}, "categories": {}})
    assert call(api, "POST", "/statements", **multipart({"file": ("s.pdf", FAKE_PDF)}, {"review": first}, headers=h)).status == 201
    chk = call(api, "POST", "/statements/check", **multipart({"file": ("s.pdf", FAKE_PDF)}, headers=h)).json()
    saved = chk["already_saved"]
    assert saved["doc_id"] == chk["already_saved_as"] and saved["name"].startswith("Statement:") and len(saved["saved_on"]) == 10
    tx = call(api, "GET", "/transactions", headers=h).json()["transactions"]
    flagged = [l for l in chk["lines"] if l["flagged"]]
    # replace with a fresh read that leaves one line out: one transaction, old lines gone, new doc
    review = json.dumps({"actions": {str(flagged[0]["index"]): "Leave out"}, "categories": {}})
    r = call(api, "POST", "/statements", **multipart({"file": ("s.pdf", FAKE_PDF)}, {"review": review, "replace": "1"}, headers=h))
    assert r.status == 201 and r.json()["replaced"] is True and r.json()["doc_id"] != saved["doc_id"]
    after = call(api, "GET", "/transactions", headers=h).json()["transactions"]
    assert len(after) == len(tx) - 1 and not {t["id"] for t in after} & {t["id"] for t in tx}
    assert len(call(api, "GET", "/documents", headers=h).json()["documents"]) == 1
    # someone else's same file is theirs: replace=1 never touches another account
    o = _user("dup_other")
    r = call(api, "POST", "/statements", **multipart({"file": ("s.pdf", FAKE_PDF)}, {"review": first, "replace": "1"}, headers=o))
    assert r.status == 201 and r.json()["replaced"] is False
    assert len(call(api, "GET", "/transactions", headers=h).json()["transactions"]) == len(after)


def test_review_decisions_are_validated():
    h = _user("review_t")
    for bad in ('{"actions": {"99": "Leave out"}}', '{"actions": {"1": "Delete everything"}}',
                '{"categories": {"1": "Not a category"}}', "not json"):
        r = call(api, "POST", "/statements", **multipart({"file": ("s.pdf", FAKE_PDF)}, {"review": bad}, headers=h))
        assert r.status == 400, bad
    assert call(api, "POST", "/statements", **multipart({"file": ("s.txt", b"plain text")}, headers=h)).status == 415


def test_uploads_are_capped_before_parsing(monkeypatch):
    h = _user("cap_t")
    monkeypatch.setattr(api_app, "MAX_PDF", 1024)
    r = call(api, "POST", "/statements/check", **multipart({"file": ("big.pdf", b"%PDF" + b"x" * 200_000)}, headers=h))
    assert r.status == 413
    assert call(api, "POST", "/statements/check", body=b"{}", headers={**h, "content-type": "application/json"}).status == 415


def test_users_cannot_reach_each_others_data():
    a, b = _user("iso_a"), _user("iso_b")
    call(api, "POST", "/statements", **multipart({"file": ("a.pdf", FAKE_PDF)}, headers=a))
    tx = call(api, "GET", "/transactions", headers=a).json()["transactions"][0]
    doc = call(api, "GET", "/documents", headers=a).json()["documents"][0]
    assert call(api, "GET", "/transactions", headers=b).json()["transactions"] == []
    assert call(api, "GET", "/documents", headers=b).json()["documents"] == []
    assert call(api, "PATCH", f"/transactions/{tx['id']}", **as_json({"category": "Groceries & Essentials"}, b)).status == 404
    assert call(api, "PATCH", f"/documents/{doc['doc_id']}", **as_json({"name": "mine now"}, b)).status == 404
    assert call(api, "DELETE", f"/documents/{doc['doc_id']}", headers=b).status == 404
    png = multipart({"file": ("r.png", b"\x89PNG synthetic")}, {"transaction_id": str(tx["id"])}, headers=b)
    assert call(api, "POST", "/receipts", **png).status == 404
    # b's identical file is b's own statement: it does not reveal or touch a's copy
    assert call(api, "POST", "/statements", **multipart({"file": ("b.pdf", FAKE_PDF)}, headers=b)).json()["already_saved"] is False
    assert len(call(api, "GET", "/transactions", headers=a).json()["transactions"]) == 4


def test_relabel_rules_documents_receipts_and_consent():
    h = _user("crud_t")
    call(api, "POST", "/statements", **multipart({"file": ("s.pdf", FAKE_PDF)}, headers=h))
    txs = call(api, "GET", "/transactions", headers=h).json()["transactions"]
    gym = next(t for t in txs if "GYM" in t["description"])
    assert call(api, "PATCH", f"/transactions/{gym['id']}", **as_json({"category": "Nope"}, h)).status == 400
    assert call(api, "PATCH", f"/transactions/{gym['id']}", **as_json({"category": "Health & Insurance"}, h)).json()["category"] == "Health & Insurance"

    p = call(api, "POST", "/rules/preview", **as_json({"pattern": "synthetic employer", "category": "Monthly Income"}, h)).json()
    assert p == {"pattern": "SYNTHETIC EMPLOYER", "lines_relabelled": 2}
    assert call(api, "POST", "/rules", **as_json({"pattern": "synthetic employer", "category": "Monthly Income"}, h)).json()["lines_relabelled"] == 2
    assert call(api, "GET", "/summary", headers=h).json()["periods"]["all"]["income"] == 10000.0
    rule = call(api, "GET", "/rules", headers=h).json()["rules"][0]
    assert call(api, "DELETE", f"/rules/{rule['rule_id']}", headers=h).status == 204
    assert call(api, "DELETE", f"/rules/{rule['rule_id']}", headers=h).status == 404

    doc = call(api, "GET", "/documents", headers=h).json()["documents"][0]
    assert call(api, "PATCH", f"/documents/{doc['doc_id']}", **as_json({"name": "January"}, h)).status == 200
    rec = multipart({"file": ("r.png", b"\x89PNG synthetic receipt")}, {"transaction_id": str(gym["id"]), "amount": "999"}, headers=h)
    assert call(api, "POST", "/receipts", **rec).status == 201
    assert call(api, "POST", "/receipts", **rec).status == 409  # already matched
    assert "Receipt R 999.00" in [d["display_name"] for d in call(api, "GET", "/documents", headers=h).json()["documents"]]
    assert call(api, "POST", "/receipts", **multipart({"file": ("r.gif", b"GIF89a")}, {"transaction_id": "1"}, headers=h)).status == 415

    assert call(api, "GET", "/consent", headers=h).json()["decision"] is None
    assert call(api, "PUT", "/consent", **as_json({"granted": "yes"}, h)).status == 400
    assert call(api, "PUT", "/consent", **as_json({"granted": False}, h)).json()["granted"] is False
    assert call(api, "GET", "/consent", headers=h).json()["decision"]["granted"] is False

    assert call(api, "DELETE", f"/documents/{doc['doc_id']}", headers=h).status == 204
    assert call(api, "GET", "/transactions", headers=h).json()["transactions"] == []


def test_an_unreachable_database_is_a_503_not_a_wrong_password(monkeypatch):
    monkeypatch.setattr(db, "get_db_connection", lambda: None)
    r = call(api, "POST", "/sessions", **as_json({"username": "anyone", "password": "anything-1"}))
    assert r.status == 503
    r = call(api, "GET", "/transactions", headers={"authorization": "Bearer some-token"})
    assert r.status == 503


@pytest.mark.parametrize("sample,words", [("locked_pdf", "password-protected"), ("blank_pdf", "scan or a photo"),
                                          ("text_pdf", "No ABSA statement lines"), (None, "could not be opened")])
def test_unreadable_statements_say_why_and_what_next(monkeypatch, sample, words):
    """The real reader, not the synthetic one: a locked, scanned, damaged or foreign PDF is a 422 with a next step,
    never a 500."""
    import pdf_samples
    from logic import parsers
    monkeypatch.setattr(api_app, "parse_absa_robust", parsers.parse_absa_robust)
    h = SECRETS.get("_why_headers") or SECRETS.setdefault("_why_headers", _user("why_unreadable"))   # one account: the
    # hourly registration ceiling is shared by this whole file
    data = getattr(pdf_samples, sample)() if sample else b"%PDF-1.4 damaged synthetic bytes"
    for path in ("/statements/check", "/statements"):
        r = call(api, "POST", path, **multipart({"file": ("s.pdf", data)}, headers=h))
        assert r.status == 422 and r.json()["error"]["code"] == "unreadable", (path, r.status)
        assert words in r.json()["error"]["message"]
    r = call(api, "POST", "/statements/check", **multipart({"file": ("s.txt", b"plain text")}, headers=h))
    assert r.status == 415 and "not a PDF" in r.json()["error"]["message"]
