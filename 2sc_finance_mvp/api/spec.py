"""OpenAPI 3.1 description of API v1, served at /api/v1/openapi.json. tests/test_api.py checks that it lists exactly
the routes api/app.py serves, so the two cannot drift apart."""

_ERR = {"description": "Error", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}}
_JSON = lambda props, required=(): {"required": True, "content": {"application/json": {"schema": {  # noqa: E731
    "type": "object", "properties": props, "required": list(required)}}}}
_UPLOAD = lambda extra=None, file_desc="": {"required": True, "content": {"multipart/form-data": {"schema": {  # noqa: E731
    "type": "object", "required": ["file"],
    "properties": {"file": {"type": "string", "format": "binary", "description": file_desc}, **(extra or {})}}}}}
_TEXT = {"type": "string"}
_OK = lambda desc="OK": {"description": desc, "content": {"application/json": {"schema": {"type": "object"}}}}  # noqa: E731
_NONE = {"204": {"description": "Done"}}


def _op(summary, responses, body=None, auth=True, params=None, op_id=None):
    op = {"summary": summary, "operationId": op_id, "responses": {**responses, "default": _ERR}}
    if body: op["requestBody"] = body
    if params: op["parameters"] = params
    if not auth: op["security"] = []
    return op


def _path_id(name):
    return [{"name": name, "in": "path", "required": True, "schema": {"type": "integer"}}]


SPEC = {
    "openapi": "3.1.0",
    "info": {
        "title": "Second Story Finance API", "version": "1",
        "description": (
            "The app's own logic over HTTP. Every route acts only on the signed-in user's data. Sign in with POST "
            "/sessions. An account without a second lock gets a 'basic' session: it can record consent and set up "
            "the lock, but every route with bank data answers 403 'lock_required' until it has one. With the lock, "
            "sign-in is the password then a 6-digit authenticator code or a recovery code (NIST SP 800-63B-4 AAL2). A "
            "session ends 24 hours after sign-in, or after 1 hour unused; an idle session is resumed by signing in "
            "with the password while sending the old token. Send the token as 'Authorization: Bearer <token>', or rely on the HttpOnly cookie it sets, in "
            "which case changes must also send the header 'X-Requested-With'. Statements are re-read on the server "
            "when saved, and saving the same file twice stores it once, so a queued save is safe to retry."),
    },
    "servers": [{"url": "/api/v1"}],
    "components": {
        "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"},
                            "cookie": {"type": "apiKey", "in": "cookie", "name": "ssf_session"}},
        "schemas": {"Error": {"type": "object", "properties": {"error": {"type": "object", "properties": {
            "code": _TEXT, "message": _TEXT}}}}},
    },
    "security": [{"bearer": []}, {"cookie": []}],
    "paths": {
        "/health": {"get": _op("Service is up (no database check)", {"200": _OK()}, auth=False, op_id="health")},
        "/openapi.json": {"get": _op("This description", {"200": _OK()}, auth=False, op_id="openapi")},
        "/users": {"post": _op("Register", {"201": _OK("Registered")}, auth=False, op_id="register",
                               body=_JSON({"username": _TEXT, "password": _TEXT}, ["username", "password"]))},
        "/sessions": {"post": _op(
            "Sign in. stage 'aal2': signed in with the lock. stage 'basic': no lock yet; no bank data until it is set "
            "up, and lock_required_now says the account already holds data. Error 'code_required' asks for the code. "
            "5 failures (password or code) lock the username for 5 minutes",
            {"201": _OK("Signed in")}, auth=False, op_id="signIn",
            body=_JSON({"username": _TEXT, "password": _TEXT,
                        "code": {"type": "string", "description": "6-digit authenticator code, or a recovery code"}},
                       ["username", "password"]))},
        "/second-factor": {
            "get": _op("Whether sign-in codes are on, and how many recovery codes are left", {"200": _OK()},
                       op_id="secondFactorStatus"),
            "post": _op("Start setting up the lock (account without one): returns the authenticator key and an "
                        "otpauth:// link, once",
                        {"201": _OK("Key issued")}, op_id="beginSecondFactor")},
        "/second-factor/confirm": {"post": _op(
            "Confirm the lock with a first code: signs in with a new AAL2 token and returns 8 recovery "
            "codes, shown once", {"201": _OK("Signed in")}, op_id="confirmSecondFactor",
            body=_JSON({"code": _TEXT}, ["code"]))},
        "/second-factor/recovery-codes": {"post": _op(
            "Replace the recovery codes (signed in with the lock): every unused code stops working and 8 new ones "
            "are returned, shown once", {"201": _OK("New codes")}, op_id="replaceRecoveryCodes")},
        "/sessions/passkey/options": {"post": _op(
            "Start a passkey sign-in, with no username: returns publicKey options for navigator.credentials.get(), "
            "valid five minutes, once", {"200": _OK()}, auth=False, op_id="passkeySignInOptions")},
        "/sessions/passkey": {"post": _op(
            "Sign in with a passkey (NIST AAL2: the phone and its fingerprint, face or screen lock). Send the "
            "credential as JSON (base64url fields)", {"201": _OK("Signed in")}, auth=False, op_id="passkeySignIn",
            body=_JSON({"credential": {"type": "object"}}, ["credential"]))},
        "/passkeys/options": {"post": _op(
            "Start adding a passkey: returns publicKey options for navigator.credentials.create(), valid five "
            "minutes, once. Accepts a password-only session", {"200": _OK()}, op_id="passkeyOptions")},
        "/passkeys": {
            "post": _op("Add a passkey. As the account's first lock, it signs in with a new AAL2 token and returns 8 "
                        "recovery codes, shown once", {"201": _OK("Added")}, op_id="addPasskey",
                        body=_JSON({"credential": {"type": "object"}, "name": _TEXT}, ["credential"])),
            "get": _op("The account's passkeys: name, whether synced, created and last used", {"200": _OK()},
                       op_id="listPasskeys")},
        "/passkeys/{passkey_id}": {"delete": _op("Remove a passkey (refused with 409 last_lock if it is the only lock)",
                                                 _NONE, params=_path_id("passkey_id"), op_id="removePasskey")},
        "/sessions/current": {
            "get": _op("Who is signed in: username, session stage (basic or aal2), the account's locks, and whether "
                       "the lock is needed now. No bank data", {"200": _OK()}, op_id="currentSession"),
            "delete": _op("Sign out this session", _NONE, op_id="signOut")},
        "/transactions": {"get": _op("The ledger, newest first", {"200": _OK()}, op_id="listTransactions")},
        "/transactions/{tx_id}": {"patch": _op("Relabel one line", {"200": _OK()}, params=_path_id("tx_id"), op_id="relabelTransaction",
                                               body=_JSON({"category": _TEXT}, ["category"]))},
        "/summary": {"get": _op("Reflect figures for all months and each month, and the income question if one is due",
                                {"200": _OK()}, op_id="summary",
                                params=[{"name": "month", "in": "query", "required": False,
                                         "schema": {"type": "string", "pattern": "^\\d{4}-\\d{2}$"}}])},
        "/statements/check": {"post": _op("Read and check a statement against its running balance. Saves nothing.",
                                          {"200": _OK()}, op_id="checkStatement", body=_UPLOAD(file_desc="ABSA PDF statement, at most 10 MB"))},
        "/statements": {"post": _op("Save a statement with the review decisions. Safe to retry: the same file is stored once. "
                                    "replace=1 replaces the saved copy of the same file with this read, in one transaction "
                                    "(its lines, category changes and receipt links go)",
                                    {"201": _OK("Saved"), "200": _OK("Already saved")}, op_id="saveStatement",
                                    body=_UPLOAD({"review": {"type": "string", "description":
                                                 'JSON: {"actions": {line index: action}, "categories": {line index: category}}'},
                                                 "replace": {"type": "string", "enum": ["1"],
                                                             "description": "Replace the saved copy of this same file"}},
                                                 "ABSA PDF statement, at most 10 MB"))},
        "/documents": {"get": _op("Saved statements and receipts", {"200": _OK()}, op_id="listDocuments")},
        "/documents/{doc_id}": {
            "patch": _op("Rename", {"200": _OK()}, params=_path_id("doc_id"), op_id="renameDocument",
                         body=_JSON({"name": _TEXT}, ["name"])),
            "delete": _op("Delete a document and its lines", _NONE, params=_path_id("doc_id"), op_id="deleteDocument")},
        "/receipts": {"post": _op("Match a receipt photo to one unmatched payment", {"201": _OK("Matched")}, op_id="matchReceipt",
                                  body=_UPLOAD({"transaction_id": _TEXT, "amount": _TEXT}, "JPEG or PNG, at most 10 MB"))},
        "/rules": {
            "get": _op("Personal rules", {"200": _OK()}, op_id="listRules"),
            "post": _op("Remember a rule and relabel the saved lines it covers", {"201": _OK("Remembered")}, op_id="rememberRule",
                        body=_JSON({"pattern": _TEXT, "category": _TEXT, "relabel": {"type": "boolean"}}, ["pattern", "category"]))},
        "/rules/preview": {"post": _op("How many saved lines a rule would relabel. Changes nothing.", {"200": _OK()},
                                       op_id="previewRule", body=_JSON({"pattern": _TEXT, "category": _TEXT}, ["pattern", "category"]))},
        "/rules/{rule_id}": {"delete": _op("Forget a rule (labelled lines keep their category)", _NONE,
                                           params=_path_id("rule_id"), op_id="forgetRule")},
        "/consent": {
            "get": _op("The usage-counts decision", {"200": _OK()}, op_id="getConsent"),
            "put": _op("Record a usage-counts decision", {"200": _OK()}, op_id="decideConsent",
                       body=_JSON({"granted": {"type": "boolean"}}, ["granted"]))},
    },
}
