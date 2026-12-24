"""Passkeys over the API, against a DISPOSABLE database (skipped unless SS_TEST_DB=1; it empties tables).

The phone is a small software authenticator written here (a P-256 key, as phones use), so py_webauthn's real checks
run on every request: nothing in the verification is replaced. Synthetic accounts only."""
import base64
import hashlib
import json
import os
import struct
import sys

import pytest

if os.getenv("SS_TEST_DB") != "1":
    pytest.skip("set SS_TEST_DB=1 and point DB_* at a disposable database", allow_module_level=True)
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))

import cbor2
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

os.environ.setdefault("SS_TOTP_KEY", Fernet.generate_key().decode())   # a throwaway key for the test database only

from asgi_client import as_json, call
from api import app as api_app
from database import db_manager as db

api = api_app.api
RP_ID, ORIGIN = "localhost", "http://localhost:8599"


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class Phone:
    """A software passkey authenticator: user presence and verification flags set, no attestation, counter
    optional (synced passkeys usually keep it at 0)."""
    UP, UV, BE, BS, AT = 0x01, 0x04, 0x08, 0x10, 0x40

    def __init__(self, counts=False, rp_id=RP_ID, origin=ORIGIN):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.cred_id = os.urandom(32)
        self.counts, self.count = counts, 0
        self.rp_id, self.origin = rp_id, origin
        self.handle = None

    def _cose(self):
        n = self.key.public_key().public_numbers()
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})

    def _client(self, kind, challenge, origin=None):
        return json.dumps({"type": kind, "challenge": challenge, "origin": origin or self.origin,
                           "crossOrigin": False}).encode()

    def create(self, options, flags=None, origin=None):
        pk = options["publicKey"]
        self.handle = unb64u(pk["user"]["id"])
        flags = (self.UP | self.UV | self.BE | self.BS | self.AT) if flags is None else flags | self.AT
        auth = (hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags]) + struct.pack(">I", 0)
                + b"\x00" * 16 + struct.pack(">H", len(self.cred_id)) + self.cred_id + self._cose())
        client = self._client("webauthn.create", pk["challenge"], origin)
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(client),
                             "attestationObject": b64u(cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth}))}}

    def get(self, options, flags=None, origin=None, count=None):
        pk = options["publicKey"]
        if self.counts:
            self.count += 1
        flags = (self.UP | self.UV | self.BE | self.BS) if flags is None else flags
        auth = (hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags])
                + struct.pack(">I", self.count if count is None else count))
        client = self._client("webauthn.get", pk["challenge"], origin)
        sig = self.key.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {"id": b64u(self.cred_id), "rawId": b64u(self.cred_id), "type": "public-key",
                "response": {"clientDataJSON": b64u(client), "authenticatorData": b64u(auth), "signature": b64u(sig),
                             "userHandle": b64u(self.handle)}}


@pytest.fixture(scope="module", autouse=True)
def clean_db():
    from alembic import command
    from alembic.config import Config
    command.upgrade(Config(os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic.ini")), "head")
    conn = db.get_db_connection(); c = conn.cursor()
    for t in ("auth_challenges", "passkeys", "transactions", "documents", "user_sessions", "user_rules", "consent_log",
              "login_attempts", "receipts", "recovery_codes", "users"):
        c.execute(f"DELETE FROM {t}")
    conn.commit(); conn.close()


@pytest.fixture(autouse=True)
def site(monkeypatch):
    monkeypatch.setenv("SS_PASSKEY_RP_ID", RP_ID)
    monkeypatch.setenv("SS_PASSKEY_ORIGIN", ORIGIN)


def _sql(q, *p):
    conn = db.get_db_connection(); c = conn.cursor(); c.execute(q, p); rows = c.fetchall(); conn.close()
    return rows


def _basic(name):
    """A new account signed in with its password alone. Returns its headers."""
    call(api, "POST", "/users", **as_json({"username": name, "password": f"{name}-password"}))
    r = call(api, "POST", "/sessions", **as_json({"username": name, "password": f"{name}-password"}))
    assert r.status == 201 and r.json()["stage"] == "basic", r.body
    return {"authorization": f"Bearer {r.json()['token']}"}


def _post(path, data, headers=None):
    r = as_json(data)
    return call(api, "POST", path, body=r["body"], headers={**r["headers"], **(headers or {})})


def _add(phone, headers, name="My phone"):
    r = call(api, "POST", "/passkeys/options", headers=headers)
    assert r.status == 200, r.body
    return _post("/passkeys", {"credential": phone.create(r.json()), "name": name}, headers)


def _sign_in(phone, **kw):
    r = call(api, "POST", "/sessions/passkey/options")
    assert r.status == 200, r.body
    return _post("/sessions/passkey", {"credential": phone.get(r.json(), **kw)})


def test_a_first_passkey_is_the_lock_and_signs_in_alone():
    h = _basic("pk_first")
    cur = call(api, "GET", "/sessions/current", headers=h).json()
    assert cur == {"username": "pk_first", "stage": "basic", "lock_required_now": False,
                   "lock": {"enabled": False, "authenticator": False, "passkeys": 0, "recovery_left": 0}}
    phone = Phone()
    r = call(api, "POST", "/passkeys/options", headers=h)
    pk = r.json()["publicKey"]
    assert pk["rp"]["id"] == RP_ID and pk["attestation"] == "none"
    assert pk["authenticatorSelection"]["residentKey"] == "required"
    assert pk["authenticatorSelection"]["userVerification"] == "required"
    assert unb64u(pk["user"]["id"]) != b"" and "pk_first" not in pk["user"]["id"]   # a random handle, not our ids
    r = _post("/passkeys", {"credential": phone.create(r.json()), "name": "Pixel"}, h)
    assert r.status == 201 and r.json()["stage"] == "aal2", r.body
    assert len(r.json()["recovery_codes"]) == 8                       # the first lock issues recovery codes
    assert call(api, "GET", "/transactions", headers=h).status == 401   # the password-only session ended
    new = {"authorization": f"Bearer {r.json()['token']}"}
    assert call(api, "GET", "/transactions", headers=new).status == 200
    cur = call(api, "GET", "/sessions/current", headers=new).json()
    assert cur["username"] == "pk_first" and cur["stage"] == "aal2" and cur["lock"]["passkeys"] == 1
    st = call(api, "GET", "/second-factor", headers=new).json()
    assert st == {"enabled": True, "authenticator": False, "passkeys": 1, "recovery_left": 8}

    # Only the public key is stored, and the challenge is gone after use.
    assert _sql("SELECT COUNT(*) FROM auth_challenges WHERE purpose = 'register'")[0][0] == 0
    assert _sql("SELECT LENGTH(public_key) > 64 FROM passkeys")[0][0] == 1

    r = _sign_in(phone)
    assert r.status == 201 and r.json()["stage"] == "aal2", r.body
    t = {"authorization": f"Bearer {r.json()['token']}"}
    assert call(api, "GET", "/summary", headers=t).status == 200
    lst = call(api, "GET", "/passkeys", headers=t).json()["passkeys"]
    assert len(lst) == 1 and lst[0]["name"] == "Pixel" and lst[0]["synced"] is True and lst[0]["last_used_at"]

    # The password alone no longer signs in: the account has a lock.
    r = call(api, "POST", "/sessions", **as_json({"username": "pk_first", "password": "pk_first-password"}))
    assert r.status == 401 and r.json()["error"]["code"] == "code_required" and "passkey" in r.json()["error"]["message"]


def test_a_challenge_works_once_and_only_for_its_purpose():
    h = _basic("pk_once")
    phone = Phone()
    opts = call(api, "POST", "/passkeys/options", headers=h).json()
    cred = phone.create(opts)
    assert _post("/passkeys", {"credential": cred}, h).status == 201
    h2 = _basic("pk_once_other")
    r = _post("/passkeys", {"credential": cred}, h2)                 # someone else's challenge
    assert r.status == 400 and "expired" in r.json()["error"]["message"]

    signin = call(api, "POST", "/sessions/passkey/options").json()
    cred = phone.get(signin)
    assert _post("/sessions/passkey", {"credential": cred}).status == 201
    assert _post("/sessions/passkey", {"credential": cred}).status == 401   # replay refused

    # A registration challenge cannot be used to sign in.
    opts = call(api, "POST", "/passkeys/options", headers=h2).json()
    assert _post("/sessions/passkey", {"credential": phone.get(opts)}).status == 401


def test_wrong_site_missing_verification_and_bad_signatures_are_refused():
    h = _basic("pk_refuse")
    phone = Phone()
    assert _add(phone, h).status == 201
    assert _sign_in(phone, origin="https://second-story-finance.example").status == 401   # a look-alike site
    assert _sign_in(phone, flags=Phone.UP).status == 401                                  # no fingerprint/screen lock
    other = Phone(); other.cred_id, other.handle = phone.cred_id, phone.handle             # same id, wrong key
    assert _sign_in(other).status == 401
    unknown = Phone(); unknown.handle = phone.handle
    assert _sign_in(unknown).status == 401                                                 # never registered
    assert _sign_in(phone).status == 201

    h2 = _basic("pk_refuse_uv")
    r = call(api, "POST", "/passkeys/options", headers=h2)
    r = _post("/passkeys", {"credential": Phone().create(r.json(), flags=Phone.UP)}, h2)
    assert r.status == 400 and r.json()["error"]["code"] == "passkey_refused"
    r = call(api, "POST", "/passkeys/options", headers=h2)
    r = _post("/passkeys", {"credential": Phone().create(r.json(), origin="https://evil.example")}, h2)
    assert r.status == 400
    assert _post("/passkeys", {"credential": "not an object"}, h2).status == 400
    assert _sql("SELECT COUNT(*) FROM passkeys p JOIN users u USING (user_id) WHERE u.username = 'pk_refuse_uv'")[0][0] == 0


def test_a_counter_that_goes_backwards_is_refused():
    h = _basic("pk_count")
    phone = Phone(counts=True)
    assert _add(phone, h).status == 201
    assert _sign_in(phone).status == 201 and _sign_in(phone).status == 201
    assert _sign_in(phone, count=1).status == 401                     # a copy of the key, behind the real one


def test_the_same_passkey_cannot_be_added_twice_and_the_last_lock_stays():
    h = _basic("pk_two")
    phone = Phone()
    r = _add(phone, h)
    t = {"authorization": f"Bearer {r.json()['token']}"}
    opts = call(api, "POST", "/passkeys/options", headers=t).json()
    assert [unb64u(c["id"]) for c in opts["publicKey"]["excludeCredentials"]] == [phone.cred_id]
    assert _post("/passkeys", {"credential": phone.create(opts)}, t).status == 400   # already registered

    laptop = Phone()
    r = _add(laptop, t, name="Laptop")
    assert r.status == 201 and r.json()["recovery_codes"] == [] and "token" not in r.json()   # not the first lock
    ids = [p["passkey_id"] for p in call(api, "GET", "/passkeys", headers=t).json()["passkeys"]]
    assert call(api, "DELETE", f"/passkeys/{ids[0]}", headers=t).status == 204
    r = call(api, "DELETE", f"/passkeys/{ids[1]}", headers=t)
    assert r.status == 409 and r.json()["error"]["code"] == "last_lock"
    assert _sign_in(phone).status == 401 and _sign_in(laptop).status == 201


def test_users_cannot_touch_each_others_passkeys():
    a = _basic("pk_alice"); b = _basic("pk_bob")
    ra = _add(Phone(), a); rb = _add(Phone(), b)
    ta = {"authorization": f"Bearer {ra.json()['token']}"}; tb = {"authorization": f"Bearer {rb.json()['token']}"}
    a_id = call(api, "GET", "/passkeys", headers=ta).json()["passkeys"][0]["passkey_id"]
    assert call(api, "DELETE", f"/passkeys/{a_id}", headers=tb).status == 404
    assert [p["passkey_id"] for p in call(api, "GET", "/passkeys", headers=tb).json()["passkeys"]] != [a_id]


def test_passkey_lists_need_the_lock_and_setup_needs_a_session():
    h = _basic("pk_gate")
    assert call(api, "GET", "/passkeys", headers=h).status == 403          # password-only: no lock yet
    assert call(api, "POST", "/passkeys/options").status == 401            # no session at all
    assert _post("/sessions/passkey", {"credential": {}}).status == 401
    assert _post("/sessions/passkey", {}).status == 401


def test_without_configuration_passkeys_say_so(monkeypatch):
    monkeypatch.delenv("SS_PASSKEY_RP_ID")
    r = call(api, "POST", "/sessions/passkey/options")
    assert r.status == 503 and r.json()["error"]["code"] == "not_configured"
    h = _basic("pk_unset")
    assert call(api, "POST", "/passkeys/options", headers=h).status == 503



def _uid(name):
    return _sql("SELECT user_id FROM users WHERE username = %s", name)[0][0]


def test_replacing_recovery_codes_needs_the_lock_and_cancels_every_old_code():
    from database import second_factor as mfa
    h = _basic("pk_codes")
    assert call(api, "POST", "/second-factor/recovery-codes", headers=h).status == 403      # password alone: no
    r = _add(Phone(), h)
    assert r.status == 201, r.body
    old = r.json()["recovery_codes"]
    full = {"authorization": f"Bearer {r.json()['token']}"}
    r = call(api, "POST", "/second-factor/recovery-codes", headers=full)
    assert r.status == 201, r.body
    new = r.json()["recovery_codes"]
    assert len(set(new)) == 8 and not set(new) & set(old)
    assert call(api, "GET", "/second-factor", headers=full).json()["recovery_left"] == 8
    uid = _uid("pk_codes")
    assert all(mfa.verify(uid, c) == (False, None) for c in old)                           # every old code: dead
    ok_, replacement = mfa.verify(uid, new[0])
    assert ok_ and replacement
    assert mfa.verify(uid, new[0]) == (False, None)                                        # each new one: once


def test_replacing_codes_touches_only_the_callers_account():
    from database import second_factor as mfa
    a, b = _basic("pk_iso_a"), _basic("pk_iso_b")
    ra, rb = _add(Phone(), a), _add(Phone(), b)
    b_codes = rb.json()["recovery_codes"]
    r = call(api, "POST", "/second-factor/recovery-codes", headers={"authorization": f"Bearer {ra.json()['token']}"})
    assert r.status == 201
    assert not set(r.json()["recovery_codes"]) & set(b_codes)
    assert mfa.verify(_uid("pk_iso_b"), b_codes[0])[0]          # B's codes still work after A replaced theirs
    assert mfa.replace_recovery_codes(_uid("pk_iso_a") + 10**6) == []   # no such account: nothing issued
    _basic("pk_nolock")
    assert mfa.replace_recovery_codes(_uid("pk_nolock")) == []         # no lock: no codes
