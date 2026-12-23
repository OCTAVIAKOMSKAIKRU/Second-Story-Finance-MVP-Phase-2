"""API v1 without a database: the published contract, request limits, and the sign-in and CSRF rules that apply
before any query runs."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
import pytest

from asgi_client import as_json, call

api_app = pytest.importorskip("api.app")
api = api_app.api


def test_openapi_lists_exactly_the_routes_served():
    served = {(r.path, m.lower()) for r in api.routes for m in r.methods if m != "HEAD"}
    spec = api_app.SPEC
    described = {(p, m) for p, ops in spec["paths"].items() for m in ops}
    assert served == described
    ids = [op["operationId"] for ops in spec["paths"].values() for op in ops.values()]
    assert len(ids) == len(set(ids)) and all(ids)


def test_health_and_contract_need_no_sign_in():
    assert call(api, "GET", "/health").json() == {"status": "ok", "api": "v1"}
    assert call(api, "GET", "/openapi.json").json()["openapi"] == "3.1.0"


@pytest.mark.parametrize("method,path", [("GET", "/transactions"), ("GET", "/summary"), ("GET", "/documents"),
                                         ("GET", "/rules"), ("GET", "/consent"), ("DELETE", "/sessions/current"),
                                         ("GET", "/second-factor"), ("POST", "/second-factor")])
def test_user_routes_refuse_requests_without_a_session(method, path):
    r = call(api, method, path)
    assert r.status == 401 and r.json()["error"]["code"] == "unauthenticated"


def test_cookie_signed_changes_need_the_csrf_header():
    r = call(api, "DELETE", "/sessions/current", headers={"cookie": "ssf_session=anything"})
    assert r.status == 403 and r.json()["error"]["code"] == "csrf"


def test_json_bodies_are_checked_before_use():
    assert call(api, "POST", "/users", body=b"{}", headers={"content-type": "text/plain"}).status == 415
    assert call(api, "POST", "/users", body=b"{not json", headers={"content-type": "application/json"}).status == 400
    assert call(api, "POST", "/users", **as_json(["a", "list"])).status == 400
    assert call(api, "POST", "/users", **as_json({"username": "", "password": "x"})).status == 400
    big = as_json({"username": "x" * (api_app.MAX_JSON + 1)})
    assert call(api, "POST", "/users", **big).status == 413
    assert call(api, "POST", "/users", length=False, **as_json({})).status == 411


def test_errors_never_carry_internal_detail(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("secret internal detail")
    monkeypatch.setattr(api_app.db, "register_user", boom)
    r = call(api, "POST", "/users", **as_json({"username": "someone", "password": "long-enough-1"}))
    assert r.status == 500 and b"secret" not in r.body and r.json()["error"]["code"] == "internal"


def test_sign_in_fails_closed_without_the_code_key(monkeypatch):
    """No SS_TOTP_KEY means no second factor can be checked, so nobody is signed in on a password alone."""
    monkeypatch.delenv("SS_TOTP_KEY", raising=False)
    r = call(api, "POST", "/sessions", **as_json({"username": "someone", "password": "long-enough-1"}))
    assert r.status == 503 and r.json()["error"]["code"] == "not_configured"
