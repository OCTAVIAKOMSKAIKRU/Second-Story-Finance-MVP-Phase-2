"""The Second Story Finance API (version 1): the app's own logic and database functions over HTTP, for the coming
offline web app and for agents. It is mounted at /api/v1 by serve.py, beside the Streamlit app.

Rules every route follows:
- The user is always the one the session belongs to; no request can name another user.
- Statements are re-read on the server when saved: the client sends the file and its review decisions, never lines.
- Errors are JSON {"error": {"code", "message"}} with no internal detail; details go to the server log only.
- Database work runs in a worker thread, so a slow query never holds up Streamlit's event loop.
"""
import datetime
import decimal
import hashlib
import json
import logging
import secrets

import pandas as pd
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

import security
from api.spec import SPEC
from database import db_manager as db
from database import passkeys
from database import second_factor as mfa
from database.ingest import save_statement
from database.receipts import match_receipt
from logic.analytics import CONSENT_VERSION, PURPOSE, CONSENT_TEXT
from logic import totp
from logic.categorize import ALL_CATEGORIES
from logic.parsers import parse_absa_robust, read_statement_pdf, STATEMENT_PROBLEMS
from logic.validation import ACTIONS, apply_review, income_candidate, ledger_frame, period_summary, prepare_statement

log = logging.getLogger(__name__)

SESSION_COOKIE = "ssf_session"
SESSION_TTL_S = db.SESSION_MAX_S       # NIST SP 800-63B-4 AAL2: 24 hours at most, and 1 hour idle (in db_manager)
CSRF_HEADER = "x-requested-with"       # cookie-signed changes must carry it; a cross-site form cannot set headers
MAX_JSON = 64 * 1024
MAX_PDF = 10 * 1024 * 1024
MAX_IMAGE = 10 * 1024 * 1024
OFFLINE = "Database offline."


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _json_default(v):
    if isinstance(v, (datetime.date, datetime.datetime)):  # pd.Timestamp is a datetime
        return v.isoformat()
    if isinstance(v, decimal.Decimal):
        return float(v)
    if hasattr(v, "item"):  # numpy numbers
        return v.item()
    raise TypeError(type(v).__name__)


def ok(body, status=200):
    return Response(json.dumps(body, default=_json_default), status_code=status, media_type="application/json")


def fail_from(message, default_status=400):
    """Maps a database-layer (False, message) result to an HTTP error."""
    if message == OFFLINE:
        raise ApiError(503, "unavailable", "The service cannot reach its database. Try again shortly.")
    if message.endswith("not found.") or message.endswith("not in your ledger."):
        raise ApiError(404, "not_found", message)
    raise ApiError(default_status, "rejected", message)


# ---------- reading requests, with limits ----------

async def _body(request, cap):
    length = request.headers.get("content-length")
    if length is None:
        raise ApiError(411, "length_required", "Send the request with a Content-Length.")
    if not length.isdigit() or int(length) > cap:
        raise ApiError(413, "too_large", f"The request must be at most {cap // 1024} KB.")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > cap:
            raise ApiError(413, "too_large", f"The request must be at most {cap // 1024} KB.")
    return bytes(body)


async def read_json(request):
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise ApiError(415, "unsupported_media_type", "Send JSON (Content-Type: application/json).")
    try:
        data = json.loads(await _body(request, MAX_JSON) or b"{}")
    except ValueError:
        raise ApiError(400, "bad_json", "The body is not valid JSON.")
    if not isinstance(data, dict):
        raise ApiError(400, "bad_json", "The body must be a JSON object.")
    return data


async def read_upload(request, cap, field="file"):
    """(file name, bytes, other fields) from a multipart upload of one file, size-checked before parsing."""
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise ApiError(415, "unsupported_media_type", "Send the file as multipart/form-data.")
    body = await _body(request, cap + 64 * 1024)
    sent = False

    async def replay():
        nonlocal sent
        if sent:
            return {"type": "http.request", "body": b"", "more_body": False}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    try:
        form = await Request(request.scope, replay).form(max_files=1, max_fields=5, max_part_size=64 * 1024)
    except Exception:
        raise ApiError(400, "bad_form", "The upload could not be read.")
    up = form.get(field)
    if up is None or isinstance(up, str):
        raise ApiError(400, "missing_file", f"Attach the file in the '{field}' field.")
    data = await up.read()
    if not data:
        raise ApiError(400, "missing_file", "The file is empty.")
    if len(data) > cap:
        raise ApiError(413, "too_large", f"The file must be at most {cap // (1024 * 1024)} MB.")
    fields = {k: v for k, v in form.items() if isinstance(v, str)}
    return (up.filename or "upload")[:255], data, fields


def _str(data, key, max_len=255, required=True):
    v = data.get(key)
    if v is None and not required:
        return None
    if not isinstance(v, str) or not v.strip() or len(v) > max_len:
        raise ApiError(400, "invalid", f"'{key}' must be text of 1 to {max_len} characters.")
    return v


def _int_path(request, key):
    v = request.path_params[key]
    if not v.isdigit() or len(v) > 10:
        raise ApiError(404, "not_found", "Not found.")
    return int(v)


# ---------- sessions ----------

def _token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _request_token(request):
    """(token, came_from_cookie) or (None, False)."""
    auth = request.headers.get("authorization", "")
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip(), False
    cookie = request.cookies.get(SESSION_COOKIE)
    return (cookie, True) if cookie else (None, False)


UNAVAILABLE = ApiError(503, "unavailable", "The service cannot reach its database. Try again shortly.")


LOCK_REQUIRED = "Your bank statements deserve a second lock. Set it up to continue."


def _current_user(request, need="aal2"):
    """The signed-in user. need 'aal2' (every route that reads or adds bank data) accepts only a session signed in
    with the second lock; need 'basic' (consent, the lock's own setup, sign-out) also accepts a password-only one."""
    token, from_cookie = _request_token(request)
    if not token or len(token) > 128:
        raise ApiError(401, "unauthenticated", "Sign in first.")
    if from_cookie and request.method not in ("GET", "HEAD") and not request.headers.get(CSRF_HEADER):
        raise ApiError(403, "csrf", f"Changes signed by cookie must send the {CSRF_HEADER} header.")
    try:
        found = db.session_state(_token_hash(token))
    except ConnectionError:
        raise UNAVAILABLE
    if found is None:
        raise ApiError(401, "unauthenticated", "Your session has ended. Sign in again.")
    uid, have, state = found
    if state == "idle":
        raise ApiError(401, "idle", "You were away for over an hour. Enter your password to continue.")
    if need == "aal2" and have != "aal2":
        raise ApiError(403, "lock_required", LOCK_REQUIRED)
    return uid


def endpoint(work, auth=True, reader=None):
    """Builds a route handler: authenticate, read the body (async), run the work in a thread, answer JSON."""
    async def handler(request):
        try:
            if auth:
                uid = await run_in_threadpool(_current_user, request, "basic" if auth == "basic" else "aal2")
            else:
                uid = None
            payload = await reader(request) if reader else None
            args = [request] + ([uid] if auth else []) + ([payload] if reader else [])
            return await run_in_threadpool(work, *args)
        except ApiError as e:
            return JSONResponse({"error": {"code": e.code, "message": e.message}}, status_code=e.status)
        except Exception:
            log.exception("API %s %s failed", request.method, request.url.path)
            return JSONResponse({"error": {"code": "internal", "message": "Something went wrong. Nothing more was changed."}},
                                status_code=500)
    return handler


# ---------- handlers ----------

def health(request):
    return ok({"status": "ok", "api": "v1"})


def openapi(request):
    return ok(SPEC)


def register(request, data):
    good, msg = db.register_user(_str(data, "username", 50), _str(data, "password", 200))
    if msg == db.REGISTRATION_BUSY:
        raise ApiError(429, "busy", msg)
    if not good:
        fail_from(msg, 409 if "taken" in msg else 400)
    return ok({"registered": True}, 201)


def _session_response(uid, stage, status=201, extra=None):
    """Creates a session and answers with its token, also set as an HttpOnly cookie."""
    token = secrets.token_urlsafe(32)
    try:
        expires = db.create_session(uid, _token_hash(token), stage)
    except ConnectionError:
        raise UNAVAILABLE
    return _token_response(token, expires, stage, status, extra)


def _token_response(token, expires, stage, status=201, extra=None):
    body = {"token": token, "expires_at": expires, "stage": stage, **(extra or {})}
    resp = ok(body, status)
    max_age = SESSION_TTL_S
    resp.set_cookie(SESSION_COOKIE, token, max_age=max_age, path="/api/", httponly=True, secure=True, samesite="strict")
    return resp


def _idle_session_of(request, uid):
    """The hash of the caller's own idle session, if they sent one and it belongs to this user."""
    token, _ = _request_token(request)
    if not token or len(token) > 128:
        return None
    try:
        found = db.session_state(_token_hash(token))
    except ConnectionError:
        raise UNAVAILABLE
    return _token_hash(token) if found and found[0] == uid and found[2] == "idle" else None


def sign_in(request, data):
    """Password, then the second lock if the account has one (NIST AAL2). Answers:
    - stage 'aal2': signed in with the lock. A user who used a recovery code also gets its replacement, shown once.
    - stage 'basic': the account has no lock yet. The session can explore, record consent and set up the lock, and
      reaches no bank data ("lock when it matters"). lock_required_now is true when the account already holds bank
      data, so the client asks for the lock straight away.
    An idle session (over an hour unused, within its 24 hours) is resumed with the password alone when the request
    also carries that session's token, as NIST allows at AAL2."""
    username, password = _str(data, "username", 50), _str(data, "password", 200)
    code = _str(data, "code", 40, required=False)
    if not mfa.configured():
        raise ApiError(503, "not_configured", mfa.NOT_CONFIGURED)
    if security.is_locked(username):
        raise ApiError(429, "locked", "Too many attempts. Please wait five minutes.")
    uid = db.login_user(username, password)
    if uid is None:
        try:
            db.schema_revision()  # a refused sign-in must mean a wrong password, not an unreachable database
        except ConnectionError:
            raise UNAVAILABLE
        security.record_failure(username)
        raise ApiError(401, "bad_credentials", "Username or password is incorrect.")
    try:
        idle = _idle_session_of(request, uid)
        if idle:
            new = secrets.token_urlsafe(32)
            expires = db.resume_session(idle, _token_hash(new))
            if expires is not None:
                security.reset_attempts(username)
                return _token_response(new, expires, "aal2")
        if not mfa.enabled(uid):
            security.reset_attempts(username)
            return _session_response(uid, "basic", extra={"lock_required_now": db.has_bank_data(uid)})
        if not code:
            raise ApiError(401, "code_required", "Use your passkey, or enter the 6-digit code from your authenticator app, "
                                                 "or a recovery code.")
        good, replacement = mfa.verify(uid, code)
    except ConnectionError:
        raise UNAVAILABLE
    if not good:
        security.record_failure(username)
        try:
            why = mfa.why_refused(uid, code)
        except ConnectionError:
            why = "wrong_code"
        log.warning("sign-in code refused: reason=%s", why)
        raise ApiError(401, "bad_code", mfa.REFUSED.get(why, mfa.REFUSED["wrong_code"]))
    security.reset_attempts(username)
    extra = {"recovery_code_replacement": replacement} if replacement else None
    return _session_response(uid, "aal2", extra=extra)


def replace_recovery_codes(request, uid):
    """New recovery codes; every unused old one stops working. Needs a session with the second lock (AAL2), so a
    password alone cannot take over recovery."""
    try:
        codes = mfa.replace_recovery_codes(uid)
    except ConnectionError:
        raise UNAVAILABLE
    if not codes:
        raise ApiError(409, "conflict", "Add the second lock first.")
    log.info("recovery codes replaced", extra={"user_id": uid})
    return ok({"recovery_codes": codes}, 201)


def begin_second_factor(request, uid):
    """Starts setting up the second lock: returns the authenticator key, once. For an account with no lock yet."""
    try:
        secret, msg = mfa.begin_setup(uid)
        name = db.username_of(uid)
    except ConnectionError:
        raise UNAVAILABLE
    if secret is None:
        raise ApiError(503 if msg == mfa.NOT_CONFIGURED else 409, "not_configured" if msg == mfa.NOT_CONFIGURED else "conflict", msg)
    return ok({"secret": secret, "secret_grouped": totp.group(secret), "otpauth_url": totp.setup_link(secret, name),
               "qr_svg": totp.qr_svg(totp.setup_link(secret, name)),
               "digits": totp.DIGITS, "period_s": totp.STEP_S}, 201)


def confirm_second_factor(request, uid, data):
    """Confirms the lock with a first code. Ends the password-only session and signs in with a new AAL2 token; the
    recovery codes in the answer are shown this once and stored only as hashes."""
    code = _str(data, "code", 10)
    try:
        good, msg, codes = mfa.confirm_setup(uid, code)
    except ConnectionError:
        raise UNAVAILABLE
    if not good:
        raise ApiError(400, "bad_code", msg)
    token, _ = _request_token(request)
    try:
        db.end_session(_token_hash(token))
    except ConnectionError:
        raise UNAVAILABLE
    return _session_response(uid, "aal2", extra={"recovery_codes": codes})


def _passkey_unavailable(msg):
    if msg == passkeys.NOT_CONFIGURED:
        raise ApiError(503, "not_configured", msg)
    if msg == "busy":
        raise ApiError(429, "busy", "Too many sign-ins are starting at once. Try again in a minute.")
    raise ApiError(409, "conflict", msg)


def passkey_options(request, uid):
    """Options for adding a passkey (navigator.credentials.create). Valid for five minutes, once."""
    try:
        options, msg = passkeys.registration_options(uid)
    except ConnectionError:
        raise UNAVAILABLE
    if options is None:
        _passkey_unavailable(msg)
    return ok({"publicKey": options})


def add_passkey(request, uid, data):
    """Stores the new passkey. As the account's first lock, it also ends the password-only session and signs in with a
    new AAL2 token, and returns 8 recovery codes, shown once."""
    credential = data.get("credential")
    name = _str(data, "name", 60, required=False)
    try:
        good, msg, codes = passkeys.register(uid, credential, name)
    except ConnectionError:
        raise UNAVAILABLE
    if not good:
        if msg == passkeys.NOT_CONFIGURED:
            _passkey_unavailable(msg)
        raise ApiError(400, "passkey_refused", msg)
    try:
        if _session_stage(request) == "aal2":
            return ok({"added": True, "recovery_codes": codes}, 201)
        db.end_session(_token_hash(_request_token(request)[0]))
    except ConnectionError:
        raise UNAVAILABLE
    return _session_response(uid, "aal2", extra={"added": True, "recovery_codes": codes})


def _session_stage(request):
    """The stage of the caller's own session ('basic' or 'aal2'). Call only after _current_user accepted it."""
    found = db.session_state(_token_hash(_request_token(request)[0]))
    return found[1] if found else None


def current_session(request, uid):
    """Who is signed in, the session's stage, and the account's locks; no bank data. Lets a client pick its screen."""
    try:
        return ok({"username": db.username_of(uid), "stage": _session_stage(request), "lock": mfa.status(uid),
                   "lock_required_now": db.has_bank_data(uid)})
    except ConnectionError:
        raise UNAVAILABLE


def list_passkeys(request, uid):
    try:
        return ok({"passkeys": passkeys.list_for(uid)})
    except ConnectionError:
        raise UNAVAILABLE


def remove_passkey(request, uid):
    try:
        good, msg = passkeys.remove(uid, _int_path(request, "passkey_id"))
    except ConnectionError:
        raise UNAVAILABLE
    if not good:
        raise ApiError(404, "not_found", "No such passkey.") if msg == "not_found" else ApiError(409, "last_lock", msg)
    return Response(status_code=204)


def passkey_sign_in_options(request):
    """Options for signing in with a passkey, with no username: the phone offers this site's passkeys."""
    try:
        options, msg = passkeys.sign_in_options()
    except ConnectionError:
        raise UNAVAILABLE
    if options is None:
        _passkey_unavailable(msg)
    return ok({"publicKey": options})


def passkey_sign_in(request, data):
    """Signs in with a passkey alone: the phone, and the fingerprint, face or screen lock that unlocks it (NIST AAL2)."""
    try:
        uid = passkeys.sign_in(data.get("credential"))
    except ConnectionError:
        raise UNAVAILABLE
    if uid is None:
        raise ApiError(401, "passkey_refused", passkeys.FAILED)
    return _session_response(uid, "aal2")


def second_factor_status(request, uid):
    try:
        return ok(mfa.status(uid))
    except ConnectionError:
        raise UNAVAILABLE


def sign_out(request, uid):
    token, _ = _request_token(request)
    db.end_session(_token_hash(token))
    resp = Response(status_code=204)
    resp.delete_cookie(SESSION_COOKIE, path="/api/", httponly=True, secure=True, samesite="strict")
    return resp


def _ledger(uid):
    rules = db.get_user_rules(uid)
    return ledger_frame(db.get_user_transactions(uid), rules), rules


def transactions(request, uid):
    df, _ = _ledger(uid)
    rows = [] if df.empty else [
        dict(id=int(r["id"]), date=r["date"].date(), description=str(r["description"]), amount=float(r["amount"]),
             balance=float(r["balance"]), category=r["category"], receipt_matched=bool(r.get("receipt_matched", 0)),
             doc_id=int(r["doc_id"]) if pd.notna(r.get("doc_id")) else None)
        for _, r in df.sort_values(["date", "id"], ascending=[False, False]).iterrows()]
    return ok({"transactions": rows, "categories": ALL_CATEGORIES})


def relabel(request, uid, data):
    tx_id, category = _int_path(request, "tx_id"), _str(data, "category", 60)
    if category not in ALL_CATEGORIES:
        raise ApiError(400, "invalid", "Unknown category.")
    if not db.owns_transaction(uid, tx_id):
        raise ApiError(404, "not_found", "That line is not in your ledger.")
    n, msg = db.update_mysql_records(pd.DataFrame([dict(id=tx_id, category=category)]), uid)
    if n != 1:
        fail_from(msg)
    return ok({"id": tx_id, "category": category})


def summary(request, uid):
    df, rules = _ledger(uid)
    month = request.query_params.get("month")
    if df.empty:
        return ok({"months": [], "periods": {}, "income_question": None})
    month_of = df["date"].dt.strftime("%Y-%m")
    months = sorted(month_of.unique())
    if month is not None and month not in months:
        raise ApiError(404, "not_found", "No lines in that month.")
    keys = [month] if month else ["all"] + months
    periods = {k: period_summary(df if k == "all" else df[month_of == k]) for k in keys}
    return ok({"months": months, "periods": periods, "income_question": income_candidate(df, rules)})


def _lines(d):
    out = []
    for i, r in d.iterrows():
        exp = r.get("expected_amount")
        out.append(dict(index=int(i), date=r["date"].date(), description=str(r["description"]), amount=float(r["amount"]),
                        balance=float(r["balance"]), expected_amount=None if pd.isna(exp) else float(exp), check=r["check"],
                        issue=r["issue"], flagged=bool(r["flagged"]), action=r["action"], category=r["category"]))
    return out


def _read_statement(uid, data):
    if not data.startswith(b"%PDF"):
        raise ApiError(415, "not_pdf", STATEMENT_PROBLEMS["not_pdf"])
    try:
        rows = parse_absa_robust(data)
    except Exception:          # a locked or damaged PDF: explained below, never a 500
        rows = []
    if not rows:
        _, problem = read_statement_pdf(data)
        problem = problem or "not_absa"
        log.warning("statement unreadable: reason=%s", problem)
        raise ApiError(422, "unreadable", STATEMENT_PROBLEMS[problem])
    rules = db.get_user_rules(uid)
    d, rep = prepare_statement(pd.DataFrame(rows), rules)
    return d, rep, rules


def check_statement(request, uid, upload):
    name, data, _ = upload
    d, rep, _ = _read_statement(uid, data)
    fh = hashlib.sha256(data).hexdigest()
    existing = db.get_document_by_hash(uid, fh)
    saved = None
    if existing:
        when = existing.get("upload_date")
        saved = {"doc_id": existing["doc_id"], "name": existing.get("display_name"),
                 "saved_on": when.date().isoformat() if hasattr(when, "date") else None}
    return ok({"file_hash": fh, "already_saved_as": existing["doc_id"] if existing else None, "already_saved": saved,
               "report": rep, "lines": _lines(d), "actions": ACTIONS})


def _review(fields, n_lines):
    try:
        rv = json.loads(fields.get("review") or "{}")
        actions = {int(k): v for k, v in (rv.get("actions") or {}).items()}
        cats = {int(k): v for k, v in (rv.get("categories") or {}).items()}
    except (ValueError, AttributeError, TypeError):
        raise ApiError(400, "invalid", "'review' must be JSON: {\"actions\": {index: action}, \"categories\": {index: category}}.")
    bad = [i for i in [*actions, *cats] if not 0 <= i < n_lines]
    if bad or any(a not in ACTIONS for a in actions.values()) or any(c not in ALL_CATEGORIES for c in cats.values()):
        raise ApiError(400, "invalid", "The review names a line, action or category that does not exist.")
    return actions, cats


def save_statement_route(request, uid, upload):
    name, data, fields = upload
    d, _, rules = _read_statement(uid, data)
    actions, cats = _review(fields, len(d))
    fh = hashlib.sha256(data).hexdigest()
    existing = db.get_document_by_hash(uid, fh)
    replace = fields.get("replace") == "1"
    if existing and not replace:  # retrying a save that already went through is safe: nothing is stored twice
        return ok({"doc_id": existing["doc_id"], "inserted": 0, "already_in_ledger": None, "already_saved": True, "replaced": False})
    clean = apply_review(d, actions, cats, rules)
    if clean.empty:
        raise ApiError(422, "nothing_to_save", "Every line was left out, so there is nothing to save.")
    span = f"{clean['date'].min():%d %b %Y} to {clean['date'].max():%d %b %Y}"
    # replace=1 replaces only the saved copy of this same file, in one transaction with the new read
    out = save_statement(uid, name, f"Statement: {span}", fh, clean, replaces=existing["doc_id"] if (existing and replace) else None)
    return ok(dict(out, already_saved=False, replaced=bool(existing and replace)), 201)


def documents(request, uid):
    keep = ("doc_id", "display_name", "file_name", "file_type", "upload_date")
    return ok({"documents": [{k: r.get(k) for k in keep} for r in db.get_user_documents(uid)]})


def rename(request, uid, data):
    good, msg = db.rename_document(_int_path(request, "doc_id"), _str(data, "name", db.MAX_DOC_NAME), uid)
    if not good:
        fail_from(msg)
    return ok({"renamed": True})


def delete_document(request, uid):
    good, msg = db.delete_document_bundle(_int_path(request, "doc_id"), uid)
    if not good:
        fail_from(msg, 500)
    return Response(status_code=204)


def receipt(request, uid, upload):
    name, data, fields = upload
    if not (data.startswith(b"\xff\xd8") or data.startswith(b"\x89PNG")):
        raise ApiError(415, "not_image", "The receipt must be a JPEG or PNG photo.")
    tx = fields.get("transaction_id", "")
    if not tx.isdigit() or len(tx) > 10:
        raise ApiError(400, "invalid", "'transaction_id' must be the id of a payment in your ledger.")
    try:
        amount = float(fields.get("amount", ""))
    except ValueError:
        amount = 0.0
    label = f"Receipt R {amount:,.2f}" if 0 < amount < 1e9 else "Receipt"  # also refuses inf and nan
    good, msg = match_receipt(uid, int(tx), name, label, hashlib.sha256(data).hexdigest())
    if not good:
        fail_from(msg, 409)
    return ok({"matched": True}, 201)


def rules(request, uid):
    return ok({"rules": db.list_user_rules(uid)})


def preview_rule(request, uid, data):
    pattern, category = _str(data, "pattern", 200), _str(data, "category", 60)
    p, problem = db.check_rule(pattern, category)
    if problem:
        raise ApiError(400, "invalid", problem)
    return ok({"pattern": p, "lines_relabelled": db.preview_rule(uid, pattern, category)})


def remember_rule(request, uid, data):
    relabel_lines = data.get("relabel", True)
    if not isinstance(relabel_lines, bool):
        raise ApiError(400, "invalid", "'relabel' must be true or false.")
    good, msg, n = db.remember_rule(uid, _str(data, "pattern", 200), _str(data, "category", 60), relabel_lines)
    if not good:
        fail_from(msg)
    return ok({"remembered": True, "lines_relabelled": n}, 201)


def forget_rule(request, uid):
    good, msg = db.delete_user_rule(uid, _int_path(request, "rule_id"))
    if not good:
        fail_from(msg)
    return Response(status_code=204)


def consent(request, uid):
    d = db.get_consent(uid, PURPOSE)
    return ok({"purpose": PURPOSE, "current_version": CONSENT_VERSION, "decision": d, "text": CONSENT_TEXT})


def decide_consent(request, uid, data):
    granted = data.get("granted")
    if not isinstance(granted, bool):
        raise ApiError(400, "invalid", "'granted' must be true or false.")
    good, msg = db.record_consent(uid, PURPOSE, CONSENT_VERSION, granted)
    if not good:
        fail_from(msg, 500)
    return ok({"purpose": PURPOSE, "version": CONSENT_VERSION, "granted": granted})


def _pdf(request):
    return read_upload(request, MAX_PDF)


def _image(request):
    return read_upload(request, MAX_IMAGE)


ROUTES = [
    Route("/health", endpoint(health, auth=False), methods=["GET"]),
    Route("/openapi.json", endpoint(openapi, auth=False), methods=["GET"]),
    Route("/users", endpoint(register, auth=False, reader=read_json), methods=["POST"]),
    Route("/sessions", endpoint(sign_in, auth=False, reader=read_json), methods=["POST"]),
    Route("/sessions/current", endpoint(current_session, auth="basic"), methods=["GET"]),
    Route("/sessions/current", endpoint(sign_out, auth="basic"), methods=["DELETE"]),
    Route("/second-factor", endpoint(second_factor_status, auth="basic"), methods=["GET"]),
    Route("/second-factor", endpoint(begin_second_factor, auth="basic"), methods=["POST"]),
    Route("/second-factor/confirm", endpoint(confirm_second_factor, auth="basic", reader=read_json), methods=["POST"]),
    Route("/second-factor/recovery-codes", endpoint(replace_recovery_codes), methods=["POST"]),
    Route("/sessions/passkey/options", endpoint(passkey_sign_in_options, auth=False), methods=["POST"]),
    Route("/sessions/passkey", endpoint(passkey_sign_in, auth=False, reader=read_json), methods=["POST"]),
    Route("/passkeys/options", endpoint(passkey_options, auth="basic"), methods=["POST"]),
    Route("/passkeys", endpoint(add_passkey, auth="basic", reader=read_json), methods=["POST"]),
    Route("/passkeys", endpoint(list_passkeys), methods=["GET"]),
    Route("/passkeys/{passkey_id}", endpoint(remove_passkey), methods=["DELETE"]),
    Route("/transactions", endpoint(transactions), methods=["GET"]),
    Route("/transactions/{tx_id}", endpoint(relabel, reader=read_json), methods=["PATCH"]),
    Route("/summary", endpoint(summary), methods=["GET"]),
    Route("/statements/check", endpoint(check_statement, reader=_pdf), methods=["POST"]),
    Route("/statements", endpoint(save_statement_route, reader=_pdf), methods=["POST"]),
    Route("/documents", endpoint(documents), methods=["GET"]),
    Route("/documents/{doc_id}", endpoint(rename, reader=read_json), methods=["PATCH"]),
    Route("/documents/{doc_id}", endpoint(delete_document), methods=["DELETE"]),
    Route("/receipts", endpoint(receipt, reader=_image), methods=["POST"]),
    Route("/rules", endpoint(rules), methods=["GET"]),
    Route("/rules", endpoint(remember_rule, reader=read_json), methods=["POST"]),
    Route("/rules/preview", endpoint(preview_rule, reader=read_json), methods=["POST"]),
    Route("/rules/{rule_id}", endpoint(forget_rule), methods=["DELETE"]),
    Route("/consent", endpoint(consent, auth="basic"), methods=["GET"]),
    Route("/consent", endpoint(decide_consent, auth="basic", reader=read_json), methods=["PUT"]),
]

api = Starlette(routes=ROUTES)
