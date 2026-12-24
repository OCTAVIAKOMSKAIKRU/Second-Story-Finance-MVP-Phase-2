"""The second sign-in factor (NIST SP 800-63B-4 AAL2): an authenticator-app code, or a saved recovery code.

- The authenticator key is encrypted in the database with SS_TOTP_KEY (a Fernet key kept outside the database, in
  Secret Manager when deployed), so a copy of the database alone cannot generate codes.
- A code is accepted only once: the newest accepted time step is stored and an older or equal one is refused.
- Recovery codes are stored only as bcrypt hashes, shown once, and each works once. Using one issues a replacement,
  as NIST requires ("SHALL invalidate that recovery code and SHALL issue a new saved recovery code").
- Wrong codes count against the same sign-in lockout as wrong passwords (the caller records them).
"""
import logging
import os
import secrets

import bcrypt
from cryptography.fernet import Fernet, InvalidToken

from database.db_manager import get_db_connection
from logic import totp

log = logging.getLogger(__name__)

RECOVERY_CODES = 8
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O or 1/I, so codes are easy to copy by hand
_RECOVERY_LEN = 20                               # 20 chars x 5 bits = 100 bits; NIST asks for at least 64
NOT_CONFIGURED = "Sign-in codes are not configured on this server (SS_TOTP_KEY is missing). Contact support."


def configured():
    """True when SS_TOTP_KEY holds a usable key. Never returns or logs the key."""
    return _cipher() is not None


def _cipher():
    key = (os.getenv("SS_TOTP_KEY") or "").strip()
    if not key:
        return None
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError):
        log.error("SS_TOTP_KEY is set but is not a valid Fernet key.")
        return None


def new_key():
    """A new SS_TOTP_KEY value, for setup instructions and tests."""
    return Fernet.generate_key().decode()


def _conn():
    conn = get_db_connection()
    if conn is None:
        raise ConnectionError("database unreachable")
    return conn


def status(user_id):
    """{'enabled': any second lock, 'authenticator': bool, 'passkeys': int, 'recovery_left': int}."""
    conn = _conn()
    try:
        c = conn.cursor()
        c.execute("SELECT totp_enabled_at IS NOT NULL FROM users WHERE user_id = %s", (user_id,))
        row = c.fetchone()
        totp_on = bool(row and row[0])
        c.execute("SELECT COUNT(*) FROM passkeys WHERE user_id = %s", (user_id,))
        keys = int(c.fetchone()[0])
        c.execute("SELECT COUNT(*) FROM recovery_codes WHERE user_id = %s AND used_at IS NULL", (user_id,))
        left = c.fetchone()[0]
        return {"enabled": totp_on or keys > 0, "authenticator": totp_on, "passkeys": keys, "recovery_left": int(left)}
    finally:
        conn.close()


def begin_setup(user_id):
    """The authenticator key to add to the phone, not yet confirmed. Refused when the user already has a confirmed one.
    While setup is unfinished the same key is returned again (a page refresh or a second visit must not replace the
    key already scanned into the app, or none of its codes would match); a new key is made only when there is none
    or the stored one cannot be decrypted. Returns (key or None, message)."""
    cipher = _cipher()
    if cipher is None:
        return None, NOT_CONFIGURED
    conn = _conn()
    try:
        c = conn.cursor()
        pending, enabled, _ = _secret(c, user_id, cipher)
        if enabled:
            return None, "Sign-in codes are already set up for this account."
        if pending:
            return pending, "Started."
        secret = totp.new_secret()
        c.execute("UPDATE users SET totp_secret_enc = %s, totp_last_step = NULL "
                  "WHERE user_id = %s AND totp_enabled_at IS NULL", (cipher.encrypt(secret.encode()).decode(), user_id))
        conn.commit()
        if c.rowcount != 1:
            return None, "Sign-in codes are already set up for this account."
        return secret, "Started."
    finally:
        conn.close()


def _new_recovery_code():
    return "".join(secrets.choice(_ALPHABET) for _ in range(_RECOVERY_LEN))


def _store_recovery(cursor, user_id, code):
    cursor.execute("INSERT INTO recovery_codes (user_id, code_prefix, code_hash) VALUES (%s, %s, %s)",
                   (user_id, code[:4], bcrypt.hashpw(code.encode(), bcrypt.gensalt(rounds=10)).decode()))


def issue_first_recovery_codes(cursor, user_id):
    """Recovery codes for the account's first lock, passkey or authenticator. Returns the codes to show once, or []
    when the account already has unused ones (a second lock does not replace them). Runs in the caller's transaction."""
    cursor.execute("SELECT COUNT(*) FROM recovery_codes WHERE user_id = %s AND used_at IS NULL", (user_id,))
    if cursor.fetchone()[0]:
        return []
    codes = [_new_recovery_code() for _ in range(RECOVERY_CODES)]
    for rc in codes:
        _store_recovery(cursor, user_id, rc)
    return [format_recovery(rc) for rc in codes]


def replace_recovery_codes(user_id):
    """New recovery codes, for codes lost or seen by someone else: every unused code stops working and eight new
    ones are returned, to show once. In one transaction, so a failure leaves the old codes as they were. Returns []
    for an account with no lock (its codes would let nobody in). Old codes are marked used, not deleted."""
    conn = _conn()
    try:
        c = conn.cursor()
        c.execute("SELECT totp_enabled_at IS NOT NULL OR EXISTS (SELECT 1 FROM passkeys p WHERE p.user_id = u.user_id) "
                  "FROM users u WHERE u.user_id = %s FOR UPDATE", (user_id,))
        row = c.fetchone()
        if not row or not row[0]:
            conn.rollback()
            return []
        c.execute("UPDATE recovery_codes SET used_at = NOW() WHERE user_id = %s AND used_at IS NULL", (user_id,))
        codes = [_new_recovery_code() for _ in range(RECOVERY_CODES)]
        for rc in codes:
            _store_recovery(c, user_id, rc)
        conn.commit()
        return [format_recovery(rc) for rc in codes]
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def format_recovery(code):
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4))


def _secret(cursor, user_id, cipher):
    cursor.execute("SELECT totp_secret_enc, totp_enabled_at IS NOT NULL, totp_last_step FROM users WHERE user_id = %s",
                   (user_id,))
    row = cursor.fetchone()
    if not row or not row[0]:
        return None, False, None
    try:
        return cipher.decrypt(row[0].encode()).decode(), bool(row[1]), row[2]
    except InvalidToken:
        log.error("A stored sign-in key could not be decrypted: SS_TOTP_KEY does not match the one it was stored with.")
        return None, bool(row[1]), row[2]


def confirm_setup(user_id, code):
    """Confirms the key with a first code. Returns (ok, message, recovery codes to show once)."""
    cipher = _cipher()
    if cipher is None:
        return False, NOT_CONFIGURED, []
    conn = _conn()
    try:
        c = conn.cursor()
        secret, enabled, _ = _secret(c, user_id, cipher)
        if enabled:
            return False, "Sign-in codes are already set up for this account.", []
        if secret is None:
            return False, "Start the setup first.", []
        step = totp.matching_step(secret, code)
        if step is None:
            return False, "That code is not right. Check the time on your phone and try the newest code.", []
        c.execute("UPDATE users SET totp_enabled_at = NOW(), totp_last_step = %s WHERE user_id = %s AND totp_enabled_at IS NULL",
                  (step, user_id))
        if c.rowcount != 1:
            conn.rollback()
            return False, "Sign-in codes are already set up for this account.", []
        codes = issue_first_recovery_codes(c, user_id)
        conn.commit()
        return True, "Sign-in codes are on.", codes
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def verify(user_id, code):
    """Checks an authenticator code, or a recovery code (which works for any account with a lock).
    Returns (ok, replacement recovery code or None). A replacement is issued only when a recovery code was used."""
    cipher = _cipher()
    if cipher is None:
        return False, None
    entered = (code or "").strip().upper().replace("-", "").replace(" ", "")
    conn = _conn()
    try:
        c = conn.cursor()
        if entered.isdigit():
            secret, enabled, _ = _secret(c, user_id, cipher)
            step = totp.matching_step(secret, entered) if (secret and enabled) else None
            if step is None:
                return False, None
            # Accept only a step newer than the last accepted one, in one statement, so a code works once even when
            # two requests race.
            c.execute("UPDATE users SET totp_last_step = %s WHERE user_id = %s AND totp_enabled_at IS NOT NULL "
                      "AND (totp_last_step IS NULL OR totp_last_step < %s)", (step, user_id, step))
            conn.commit()
            return c.rowcount == 1, None
        if len(entered) != _RECOVERY_LEN or any(ch not in _ALPHABET for ch in entered):
            return False, None
        c.execute("SELECT code_id, code_hash FROM recovery_codes WHERE user_id = %s AND code_prefix = %s AND used_at IS NULL",
                  (user_id, entered[:4]))
        for code_id, code_hash in c.fetchall():
            if bcrypt.checkpw(entered.encode(), code_hash.encode()):
                c.execute("UPDATE recovery_codes SET used_at = NOW() WHERE code_id = %s AND used_at IS NULL", (code_id,))
                if c.rowcount != 1:
                    conn.rollback()
                    return False, None
                replacement = _new_recovery_code()
                _store_recovery(c, user_id, replacement)
                conn.commit()
                return True, format_recovery(replacement)
        return False, None
    finally:
        conn.close()


# What the person is told for each reason why_refused gives. Shared by the Streamlit app and the API.
REFUSED = {
    "already_used": "That code was just used. Wait for the next one in your authenticator app, then enter it once.",
    "wrong_code": "That code is not right. Use the newest code from the entry for this account in your authenticator "
                  "app (it shows the username), or one of your recovery codes.",
    "clock_off": "That code belongs to a different time. Turn on automatic date and time on your phone and on this "
                 "computer, then try the newest code.",
    "passkey_only": "This account uses fingerprint or screen-lock sign-in, not an authenticator app. Use that, or one "
                    "of your recovery codes.",
    "no_lock": "This account has no code lock yet. Go back and sign in again to add one.",
    "key_unreadable": "Sign-in codes cannot be checked on this server right now (its key has changed). Use a "
                      "recovery code, or contact support.",
    "not_configured": "Sign-in codes are not configured on this server. Contact support.",
    "recovery_not_found": "That recovery code is not right, or was already used.",
}


def why_refused(user_id, code):
    """Read-only, after verify() refused a code: the reason, for a precise message and one log line (no code, key or
    username). One of: 'already_used', 'wrong_code', 'clock_off', 'passkey_only', 'no_lock', 'key_unreadable',
    'not_configured', 'recovery_not_found'."""
    cipher = _cipher()
    if cipher is None:
        return "not_configured"
    entered = (code or "").strip().upper().replace("-", "").replace(" ", "")
    if not entered.isdigit():
        return "recovery_not_found"
    conn = _conn()
    try:
        c = conn.cursor()
        c.execute("SELECT totp_secret_enc IS NOT NULL, totp_enabled_at IS NOT NULL FROM users WHERE user_id = %s", (user_id,))
        row = c.fetchone()
        if not row or not row[1]:
            c.execute("SELECT EXISTS(SELECT 1 FROM passkeys WHERE user_id = %s)", (user_id,))
            return "passkey_only" if c.fetchone()[0] else "no_lock"
        secret, _, last = _secret(c, user_id, cipher)
        if secret is None:
            return "key_unreadable"
        step = totp.matching_step(secret, entered)
        if step is not None:
            return "already_used" if last is not None and step <= last else "wrong_code"
        now = totp.current_step()
        near = any(totp.code_at(secret, s) == entered for s in range(now - 120, now + 121))   # within an hour
        return "clock_off" if near else "wrong_code"
    finally:
        conn.close()


def code_already_used(user_id, code):
    return why_refused(user_id, code) == "already_used"


def enabled(user_id):
    return status(user_id)["enabled"]
