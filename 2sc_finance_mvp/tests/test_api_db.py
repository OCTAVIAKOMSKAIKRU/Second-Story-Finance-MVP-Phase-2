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

from asgi_client import as_json, call, multipart
from api import app as api_app
from database import db_manager as db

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
    for t in ("transactions", "documents", "user_sessions", "user_rules", "consent_log", "login_attempts", "receipts", "users"):
        c.execute(f"DELETE FROM {t}")
    conn.commit(); conn.close()


@pytest.fixture(autouse=True)
def synthetic_reader(monkeypatch):
    monkeypatch.setattr(api_app, "parse_absa_robust", lambda data: [dict(r) for r in SYNTHETIC])


def _user(name):
    call(api, "POST", "/users", **as_json({"username": name, "password": f"{name}-password"}))
    r = call(api, "POST", "/sessions", **as_json({"username": name, "password": f"{name}-password"}))
    assert r.status == 201, r.body
    return {"authorization": f"Bearer {r.json()['token']}"}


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


def test_expired_sessions_are_refused():
    h = _user("expiry_t")
    _sql("UPDATE user_sessions SET expires_at = NOW() - INTERVAL 1 SECOND WHERE session_id = %s",
         api_app._token_hash(h["authorization"].split()[1]))
    assert call(api, "GET", "/transactions", headers=h).status == 401


def test_sign_in_lockout_and_cookie():
    call(api, "POST", "/users", **as_json({"username": "lock_t", "password": "lock_t-password"}))
    for _ in range(5):
        assert call(api, "POST", "/sessions", **as_json({"username": "lock_t", "password": "wrong-password"})).status == 401
    r = call(api, "POST", "/sessions", **as_json({"username": "lock_t", "password": "lock_t-password"}))
    assert r.status == 429
    _sql("DELETE FROM login_attempts")
    r = call(api, "POST", "/sessions", **as_json({"username": "lock_t", "password": "lock_t-password"}))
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
    assert _sql("SELECT COUNT(*) FROM transactions")[0][0] == 0  # check saves nothing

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
