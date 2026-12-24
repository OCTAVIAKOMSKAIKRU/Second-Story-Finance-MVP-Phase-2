"""Passkeys: the main second lock ("use your fingerprint or screen lock"), NIST SP 800-63B-4 AAL2.

- A passkey is a key pair made on the user's phone. The private key never leaves the phone (or its own synced
  keychain); the server keeps only the public key and checks a signature over a one-use challenge.
- User verification (fingerprint, face or screen lock) is required on every use, so one passkey is two factors:
  the phone, and the person unlocking it. NIST 800-63B-4 allows synced passkeys up to AAL2.
- No attestation is requested: the server never learns the phone's make or model, and does not need to.
- Challenges are random, stored only as SHA-256 hashes, valid for five minutes and used once (deleted on use).
- Each passkey is tied to the site (SS_PASSKEY_RP_ID) and accepted only from SS_PASSKEY_ORIGIN, so a look-alike
  site cannot use it: passkeys resist phishing, which codes typed by hand do not.
"""
import base64
import hashlib
import json
import logging
import os
import secrets

from webauthn import (generate_authentication_options, generate_registration_options, options_to_json,
                      verify_authentication_response, verify_registration_response)
from webauthn.helpers import base64url_to_bytes
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (AttestationConveyancePreference, AuthenticatorSelectionCriteria,
                                      PublicKeyCredentialDescriptor, ResidentKeyRequirement,
                                      UserVerificationRequirement)

from database.db_manager import get_db_connection
from database.second_factor import issue_first_recovery_codes

log = logging.getLogger(__name__)

RP_NAME = "Second Story Finance"
CHALLENGE_TTL_S = 300
MAX_OPEN_SIGNIN_CHALLENGES = 5000     # unauthenticated requests cannot fill the table
MAX_PASSKEYS = 10
NOT_CONFIGURED = "Passkeys are not configured on this server. Use your authenticator app instead."
FAILED = "That passkey was not accepted. Try again, or use your authenticator app or a recovery code."


def config():
    """(rp_id, [origins]) or None. SS_PASSKEY_RP_ID is the site's domain (no scheme or port); SS_PASSKEY_ORIGIN is
    the full origin the app is served from, comma-separated if more than one."""
    rp_id = (os.getenv("SS_PASSKEY_RP_ID") or "").strip()
    origins = [o.strip().rstrip("/") for o in (os.getenv("SS_PASSKEY_ORIGIN") or "").split(",") if o.strip()]
    return (rp_id, origins) if rp_id and origins else None


def configured():
    return config() is not None


def _conn():
    conn = get_db_connection()
    if conn is None:
        raise ConnectionError("database unreachable")
    return conn


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _store_challenge(cursor, challenge, purpose, user_id):
    cursor.execute("DELETE FROM auth_challenges WHERE expires_at < NOW()")
    cursor.execute("INSERT INTO auth_challenges (challenge_hash, purpose, user_id, expires_at) "
                   "VALUES (%s, %s, %s, NOW() + INTERVAL %s SECOND)",
                   (_sha(challenge), purpose, user_id, CHALLENGE_TTL_S))


def _take_challenge(cursor, credential, purpose, user_id):
    """Reads the challenge the phone signed from clientDataJSON and deletes it, if it is ours, unexpired, for this
    purpose and user. Returns the challenge bytes, or None. Deleting first means it works once, even in a race."""
    try:
        client = json.loads(base64url_to_bytes(credential["response"]["clientDataJSON"]))
        challenge = base64url_to_bytes(client["challenge"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError, base64.binascii.Error):
        return None
    cursor.execute("DELETE FROM auth_challenges WHERE challenge_hash = %s AND purpose = %s AND user_id <=> %s "
                   "AND expires_at >= NOW()", (_sha(challenge), purpose, user_id))
    return challenge if cursor.rowcount == 1 else None


def _handle(cursor, user_id):
    """The random handle the phone stores instead of our user_id; made on first use."""
    cursor.execute("SELECT webauthn_handle FROM users WHERE user_id = %s", (user_id,))
    row = cursor.fetchone()
    if row and row[0]:
        return bytes(row[0])
    handle = secrets.token_bytes(32)
    cursor.execute("UPDATE users SET webauthn_handle = %s WHERE user_id = %s AND webauthn_handle IS NULL", (handle, user_id))
    cursor.execute("SELECT webauthn_handle FROM users WHERE user_id = %s", (user_id,))
    return bytes(cursor.fetchone()[0])


def registration_options(user_id):
    """Options for navigator.credentials.create(), as a JSON-ready dict. Returns (options or None, message)."""
    cfg = config()
    if cfg is None:
        return None, NOT_CONFIGURED
    conn = _conn()
    try:
        c = conn.cursor()
        c.execute("SELECT username FROM users WHERE user_id = %s", (user_id,))
        name = c.fetchone()[0]
        c.execute("SELECT credential_id FROM passkeys WHERE user_id = %s", (user_id,))
        existing = [PublicKeyCredentialDescriptor(id=bytes(r[0])) for r in c.fetchall()]
        if len(existing) >= MAX_PASSKEYS:
            return None, f"An account can have at most {MAX_PASSKEYS} passkeys. Remove one first."
        options = generate_registration_options(
            rp_id=cfg[0], rp_name=RP_NAME, user_name=name, user_display_name=name, user_id=_handle(c, user_id),
            attestation=AttestationConveyancePreference.NONE, exclude_credentials=existing, timeout=CHALLENGE_TTL_S * 1000,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED, user_verification=UserVerificationRequirement.REQUIRED))
        _store_challenge(c, options.challenge, "register", user_id)
        conn.commit()
        return json.loads(options_to_json(options)), "Started."
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def register(user_id, credential, name=None):
    """Checks the new passkey and stores it. Returns (ok, message, recovery codes to show once). Codes are issued
    only when this is the account's first lock."""
    cfg = config()
    if cfg is None:
        return False, NOT_CONFIGURED, []
    if not isinstance(credential, dict):
        return False, FAILED, []
    label = (name or "").strip()[:60] or "Passkey"
    conn = _conn()
    try:
        c = conn.cursor()
        challenge = _take_challenge(c, credential, "register", user_id)
        if challenge is None:
            conn.commit()
            return False, "That request has expired. Start again.", []
        try:
            v = verify_registration_response(credential=credential, expected_challenge=challenge, expected_rp_id=cfg[0],
                                             expected_origin=cfg[1], require_user_verification=True)
        except WebAuthnException as e:
            conn.commit()                                       # the challenge stays used
            log.info("Passkey registration refused for user %s: %s", user_id, type(e).__name__)
            return False, FAILED, []
        cred_hash = _sha(v.credential_id)
        c.execute("SELECT 1 FROM passkeys WHERE credential_hash = %s", (cred_hash,))
        if c.fetchone():
            conn.commit()
            return False, "This passkey is already registered.", []
        c.execute("INSERT INTO passkeys (user_id, credential_id, credential_hash, public_key, sign_count, backed_up, name) "
                  "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                  (user_id, v.credential_id, cred_hash, v.credential_public_key, v.sign_count, v.credential_backed_up, label))
        codes = issue_first_recovery_codes(c, user_id)
        conn.commit()
        return True, "Your passkey is on.", codes
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def sign_in_options():
    """Options for navigator.credentials.get() with no username: the phone offers this site's passkeys.
    Returns (options or None, message)."""
    cfg = config()
    if cfg is None:
        return None, NOT_CONFIGURED
    conn = _conn()
    try:
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM auth_challenges WHERE purpose = 'signin' AND expires_at >= NOW()")
        if c.fetchone()[0] >= MAX_OPEN_SIGNIN_CHALLENGES:
            return None, "busy"
        options = generate_authentication_options(rp_id=cfg[0], timeout=CHALLENGE_TTL_S * 1000,
                                                  user_verification=UserVerificationRequirement.REQUIRED)
        _store_challenge(c, options.challenge, "signin", None)
        conn.commit()
        return json.loads(options_to_json(options)), "Started."
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def sign_in(credential):
    """Checks a passkey sign-in. Returns the user_id, or None. A signature counter that goes backwards (a sign of a
    copied key, for keys that count) is refused."""
    cfg = config()
    if cfg is None or not isinstance(credential, dict):
        return None
    conn = _conn()
    try:
        c = conn.cursor()
        challenge = _take_challenge(c, credential, "signin", None)
        conn.commit()
        if challenge is None:
            return None
        try:
            raw_id = base64url_to_bytes(credential.get("rawId") or credential.get("id") or "")
        except (TypeError, ValueError, base64.binascii.Error):
            return None
        c.execute("SELECT p.passkey_id, p.user_id, p.public_key, p.sign_count, u.webauthn_handle FROM passkeys p "
                  "JOIN users u USING (user_id) WHERE p.credential_hash = %s", (_sha(raw_id),))
        row = c.fetchone()
        if row is None:
            return None
        passkey_id, user_id, public_key, count, handle = row
        returned = (credential.get("response") or {}).get("userHandle")
        if returned:
            try:
                if base64url_to_bytes(returned) != bytes(handle or b""):
                    return None
            except (TypeError, ValueError, base64.binascii.Error):
                return None
        try:
            v = verify_authentication_response(credential=credential, expected_challenge=challenge, expected_rp_id=cfg[0],
                                               expected_origin=cfg[1], credential_public_key=bytes(public_key),
                                               credential_current_sign_count=int(count), require_user_verification=True)
        except WebAuthnException as e:
            log.info("Passkey sign-in refused for passkey %s: %s", passkey_id, type(e).__name__)
            return None
        c.execute("UPDATE passkeys SET sign_count = %s, backed_up = %s, last_used_at = NOW() "
                  "WHERE passkey_id = %s AND sign_count = %s", (v.new_sign_count, v.credential_backed_up, passkey_id, count))
        if c.rowcount != 1:
            conn.rollback()
            return None
        conn.commit()
        return int(user_id)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_for(user_id):
    conn = _conn()
    try:
        c = conn.cursor()
        c.execute("SELECT passkey_id, name, backed_up, created_at, last_used_at FROM passkeys WHERE user_id = %s "
                  "ORDER BY passkey_id", (user_id,))
        return [{"passkey_id": r[0], "name": r[1], "synced": bool(r[2]), "created_at": r[3], "last_used_at": r[4]}
                for r in c.fetchall()]
    finally:
        conn.close()


def remove(user_id, passkey_id):
    """Removes one of the user's passkeys, unless it is the account's only lock. Returns (ok, message)."""
    conn = _conn()
    try:
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM passkeys WHERE user_id = %s FOR UPDATE", (user_id,))
        keys = c.fetchone()[0]
        c.execute("SELECT totp_enabled_at IS NOT NULL FROM users WHERE user_id = %s", (user_id,))
        totp_on = bool(c.fetchone()[0])
        c.execute("SELECT 1 FROM passkeys WHERE passkey_id = %s AND user_id = %s", (passkey_id, user_id))
        if not c.fetchone():
            conn.rollback()
            return False, "not_found"
        if keys <= 1 and not totp_on:
            conn.rollback()
            return False, "This is your only second lock. Add another passkey or the authenticator app first."
        c.execute("DELETE FROM passkeys WHERE passkey_id = %s AND user_id = %s", (passkey_id, user_id))
        conn.commit()
        return True, "Passkey removed."
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


