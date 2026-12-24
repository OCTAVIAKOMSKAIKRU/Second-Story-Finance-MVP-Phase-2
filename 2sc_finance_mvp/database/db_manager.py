import hashlib
import logging
import os
import re

import bcrypt
import mysql.connector
import streamlit as st
from dotenv import load_dotenv
from sqlalchemy.exc import SQLAlchemyError

log = logging.getLogger(__name__)

# Connection settings come from environment variables (Docker / cloud set them directly) or from a .env file.
# The .env is looked for in the repository root, then in the app folder. Real environment variables always win,
# and a value found in the first file is not replaced by the second.
_APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_FILES = [os.path.join(os.path.dirname(_APP_DIR), ".env"), os.path.join(_APP_DIR, ".env")]

def _env_problem(path):
    """A reason this .env cannot be read, or None. Reads only the first bytes, never values."""
    with open(path, "rb") as f:
        head = f.read(4)
    if head[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return f"{path} is saved as UTF-16 ('Unicode'). Open it in Notepad, Save As with Encoding UTF-8."
    return None

for _p in ENV_FILES:
    if os.path.isfile(_p) and not _env_problem(_p):
        load_dotenv(_p, encoding="utf-8-sig")  # utf-8-sig also accepts the byte-order mark Notepad can add

USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,50}$")
MIN_PASSWORD, MAX_PASSWORD_BYTES = 8, 72  # bcrypt only uses the first 72 bytes and newer versions refuse longer input
MAX_DOC_NAME = 255

REQUIRED_SETTINGS = ("DB_HOST", "DB_USER", "DB_PASS", "DB_NAME")

def missing_settings():
    """Names of required connection settings that are not set. Never returns their values."""
    return [k for k in REQUIRED_SETTINGS if not (os.getenv(k) or "").strip()]

def settings_help(missing):
    """Explains what is missing and what was found. Names files and keys only, never values."""
    found = [p for p in ENV_FILES if os.path.isfile(p)]
    problems = [m for m in (_env_problem(p) for p in found) if m]
    if problems:
        where = " ".join(problems)
    elif found:
        where = f"Read {' and '.join(found)}, but these keys are not in it. Check the spelling (KEY=value, no quotes)."
    else:
        others = [os.path.join(d, n) for d in (os.path.dirname(_APP_DIR), _APP_DIR) for n in (".env.txt", "env", "env.txt")
                  if os.path.isfile(os.path.join(d, n))]
        where = (f"No .env found. Looked for {' and '.join(ENV_FILES)}."
                 + (f" Found {', '.join(others)} instead: rename it to .env." if others else ""))
    return f"Database settings missing: {', '.join(missing)}. {where}"

def get_db_connection():
    missing = missing_settings()
    if missing:  # fail clearly instead of letting the driver fall back to a local named pipe or socket
        log.error(settings_help(missing))
        st.error("The database is not configured on this computer. " + settings_help(missing))
        return None
    try:
        # Borrowed from the app's one connection pool (database/engine.py), which also serves ingest and receipts.
        # It is the driver's own connection, so cursors, commit and errors work as before; close() returns it to the
        # pool, which rolls back anything left uncommitted and checks it is still alive before lending it again.
        from database.engine import get_engine   # imported here: engine.py reads the settings loaded above
        return get_engine().raw_connection()
    except (SQLAlchemyError, mysql.connector.Error) as e:
        log.error("Database connection failed: %s", e)
        st.error("📡 Could not reach the database. Please try again shortly.")
        return None

# The schema is owned by Alembic (alembic.ini, migrations/). The app never changes it; it only checks the version.
# Must equal the newest migration's revision (tests/test_migrations.py checks it).
SCHEMA_REVISION = "0004_per_account_tx_unique"
UPGRADE_HELP = "From the 2sc_finance_mvp folder run: alembic upgrade head (back up the database first)."

def schema_revision():
    """The revision Alembic recorded in this database, or None if it has none. Raises if the database is unreachable."""
    conn = get_db_connection()
    if conn is None:
        raise ConnectionError("database unreachable")
    try:
        cursor = conn.cursor()
        try:
            cursor.execute("SELECT version_num FROM alembic_version")
        except mysql.connector.Error as err:
            if err.errno == 1146:  # no alembic_version table: never migrated
                return None
            raise
        rows = cursor.fetchall()
        return rows[0][0] if len(rows) == 1 else None
    finally:
        conn.close()

# 2. Database check
def init_db():
    """Returns True when the database is at the schema this code expects. Changes nothing."""
    try:
        found = schema_revision()
    except ConnectionError:
        return False
    except mysql.connector.Error as e:
        log.error("Schema check failed: %s", e)
        st.error("The database schema could not be checked. Check the server log.")
        return False
    if found != SCHEMA_REVISION:
        log.error("Database schema is at %s, the app needs %s. %s", found, SCHEMA_REVISION, UPGRADE_HELP)
        st.error("The database is not up to date for this version of the app. " + UPGRADE_HELP)
        return False
    return True

def _fetch(query, params, one=False):
    conn = get_db_connection()
    if conn is None:
        return None if one else []
    try:
        cursor = conn.cursor(dictionary=True)
        cursor.execute(query, params)
        return cursor.fetchone() if one else cursor.fetchall()
    finally:
        conn.close()

# --- DOCUMENT MANAGEMENT FUNCTIONS ---

def get_user_documents(user_id):
    """Fetches all uploaded document records for a specific user."""
    return _fetch("SELECT * FROM documents WHERE user_id = %s ORDER BY upload_date DESC, doc_id DESC", (user_id,))

def get_document_by_hash(user_id, file_hash):
    """Checks if this exact file content already exists for this user."""
    return _fetch("SELECT * FROM documents WHERE user_id = %s AND file_hash = %s LIMIT 1", (user_id, file_hash), one=True)

def delete_document_bundle(doc_id, user_id):
    """
    Removes one of the user's documents in a single transaction:
    payments matched to it (if it is a receipt) are un-matched, its transactions are removed, then the record itself.
    """
    conn = get_db_connection()
    if conn is None:
        return False, "Database offline."
    try:
        cursor = conn.cursor()
        cursor.execute("UPDATE transactions SET receipt_matched = FALSE, receipt_doc_id = NULL "
                       "WHERE receipt_doc_id = %s AND user_id = %s", (doc_id, user_id))
        cursor.execute("DELETE FROM transactions WHERE doc_id = %s AND user_id = %s", (doc_id, user_id))
        cursor.execute("DELETE FROM documents WHERE doc_id = %s AND user_id = %s", (doc_id, user_id))
        if cursor.rowcount != 1:
            conn.rollback()
            return False, "Document not found."
        conn.commit()
        return True, "Bundle deleted successfully."
    except mysql.connector.Error as e:
        conn.rollback()
        log.error("Delete of document %s failed: %s", doc_id, e)
        return False, "Deletion failed. Nothing was changed."
    finally:
        conn.close()

def rename_document(doc_id, new_name, user_id):
    name = str(new_name or "").strip()
    if not name or len(name) > MAX_DOC_NAME:
        return False, f"Name must be 1 to {MAX_DOC_NAME} characters."
    conn = get_db_connection()
    if conn is None:
        return False, "Database offline."
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT 1 FROM documents WHERE doc_id = %s AND user_id = %s", (doc_id, user_id))
        if cursor.fetchone() is None:
            return False, "Document not found."
        cursor.execute("UPDATE documents SET display_name = %s WHERE doc_id = %s AND user_id = %s", (name, doc_id, user_id))
        conn.commit()
        return True, "Renamed."
    finally:
        conn.close()

# 3. AUTHENTICATION FUNCTIONS
def validate_credentials(username, password):
    """Returns an error message, or None when the pair is acceptable for registration."""
    if not username or not USERNAME_RE.match(username):
        return "Username must be 3 to 50 characters: letters, numbers, dot, dash or underscore."
    if not password or len(password) < MIN_PASSWORD:
        return f"Password must be at least {MIN_PASSWORD} characters."
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        return f"Password must be at most {MAX_PASSWORD_BYTES} bytes."
    return None

# Registration ceiling for the whole service, counted by the database clock so every instance agrees. It slows
# scripted mass sign-ups without keeping anything about who is signing up; limits per address belong at the edge
# (Cloud Armor in front of Cloud Run), not here.
REGISTRATION_LIMIT, REGISTRATION_WINDOW_S = 20, 600
REGISTRATION_BUSY = "Too many new accounts right now. Please try again in a few minutes."

def register_user(username, password):
    problem = validate_credentials(username, password)
    if problem:
        return False, problem

    conn = get_db_connection()
    if not conn: return False, "Database offline."
    try:
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM users WHERE created_at > NOW() - INTERVAL %s SECOND", (REGISTRATION_WINDOW_S,))
        if c.fetchone()[0] >= REGISTRATION_LIMIT:
            return False, REGISTRATION_BUSY
        hashed = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
        c.execute("INSERT INTO users (username, password_hash) VALUES (%s, %s)", (username, hashed))
        conn.commit()
        return True, "Success"
    except mysql.connector.Error as err:
        if err.errno == 1062: # Duplicate entry
            return False, "This username is already taken."
        log.error("Registration failed: %s", err)
        return False, "Registration failed. Please try again."
    finally:
        conn.close()

_DUMMY_HASH = []

def _dummy_hash():
    """A bcrypt hash at the default cost, made once, checked when a username does not exist."""
    if not _DUMMY_HASH:
        _DUMMY_HASH.append(bcrypt.hashpw(b"no-such-user", bcrypt.gensalt()))
    return _DUMMY_HASH[0]

def login_user(username, password):
    if not username or not password or len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        return None
    row = _fetch("SELECT user_id, password_hash FROM users WHERE username = %s", (username,), one=True)
    # The same bcrypt work happens whether or not the username exists, so the response time does not reveal it.
    stored = row["password_hash"].encode("utf-8") if row else _dummy_hash()
    good = bcrypt.checkpw(password.encode("utf-8"), stored)
    return row["user_id"] if row and good else None

def get_user_transactions(user_id):
    """Fetches all transactions for the user to populate the UI automatically."""
    return _fetch("SELECT * FROM transactions WHERE user_id = %s ORDER BY date DESC, id DESC", (user_id,))

def owns_transaction(user_id, tx_id):
    """True when this line is in the user's own ledger."""
    return _fetch("SELECT 1 AS x FROM transactions WHERE id = %s AND user_id = %s", (int(tx_id), user_id), one=True) is not None

def update_mysql_records(df, user_id):
    """
    Saves category edits from the Reconcile table. Only the category changes; only the user's own rows are touched.
    Returns (rows_updated, message).
    """
    from logic.categorize import ALL_CATEGORIES
    rows = [(row['category'], int(row['id']), user_id) for _, row in df.iterrows()]
    bad = sorted({c for c, _, _ in rows if c not in ALL_CATEGORIES}, key=str)
    if bad:
        return 0, f"Unknown category: {', '.join(map(str, bad))}"
    conn = get_db_connection()
    if not conn: return 0, "Database offline."
    try:
        cursor = conn.cursor()
        cursor.executemany("UPDATE transactions SET category = %s WHERE id = %s AND user_id = %s", rows)
        conn.commit()
        return len(rows), "Saved."
    except mysql.connector.Error as e:
        conn.rollback()
        log.error("Category update failed: %s", e)
        return 0, "Could not save the changes. Nothing was changed."
    finally:
        conn.close()

# --- PERSONAL RULES (one set per user; never shared between users) ---

MIN_PATTERN, MAX_PATTERN = 4, 100

def list_user_rules(user_id):
    return _fetch("SELECT rule_id, pattern, category, created_at FROM user_rules WHERE user_id = %s ORDER BY pattern", (user_id,))

def get_user_rules(user_id):
    """{category: [patterns]} for categorize_transaction. Always a dict, so the app never falls back to a shared file."""
    out = {}
    for r in list_user_rules(user_id) or []:
        out.setdefault(r["category"], []).append(r["pattern"])
    return out

def _rule_targets(cursor, user_id, pattern, category):
    """The user's saved lines this rule would relabel: [(id, new_category)], only where the label changes.
    The rule is weighed against the user's other rules exactly as categorize_transaction does."""
    from logic.categorize import winning_rule
    cursor.execute("SELECT pattern, category FROM user_rules WHERE user_id = %s", (user_id,))
    rules = {}
    for pat, cat in cursor.fetchall():
        rules.setdefault(cat, []).append(pat)
    rules.setdefault(category, [])
    if pattern not in rules[category]:  # preview: the rule is not stored yet
        rules = {c: [w for w in ws if w != pattern] for c, ws in rules.items()}; rules[category].append(pattern)
    like = "%" + pattern.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    cursor.execute("SELECT id, description, amount, category FROM transactions WHERE user_id = %s AND UPPER(description) LIKE %s",
                   (user_id, like))
    out = []
    for tx_id, desc, amount, current in cursor.fetchall():
        hit = winning_rule(desc, float(amount), rules)  # a longer rule that also matches keeps its line
        if hit and hit[0] == pattern and hit[1] != current:
            out.append((int(tx_id), hit[1]))
    return out

def check_rule(pattern, category):
    """Returns (normalised pattern, error message or None)."""
    from logic.categorize import ALL_CATEGORIES, normalise_pattern
    p = normalise_pattern(pattern)
    if category not in ALL_CATEGORIES:
        return p, "Unknown category."
    if not MIN_PATTERN <= len(p) <= MAX_PATTERN:
        return p, f"The words to remember must be {MIN_PATTERN} to {MAX_PATTERN} characters."
    return p, None

def preview_rule(user_id, pattern, category):
    """How many saved lines remembering this rule would relabel. Changes nothing."""
    p, problem = check_rule(pattern, category)
    if problem: return 0
    conn = get_db_connection()
    if conn is None: return 0
    try:
        return len(_rule_targets(conn.cursor(), user_id, p, category))
    finally:
        conn.close()

def remember_rule(user_id, pattern, category, relabel=True):
    """Stores (or re-points) one personal rule and, in the same transaction, relabels the user's saved lines it covers.
    Only this user's rows are read or changed. Returns (ok, message, lines_relabelled)."""
    p, problem = check_rule(pattern, category)
    if problem: return False, problem, 0
    conn = get_db_connection()
    if conn is None: return False, "Database offline.", 0
    try:
        cursor = conn.cursor()
        cursor.execute("INSERT INTO user_rules (user_id, pattern, category) VALUES (%s, %s, %s) "
                       "ON DUPLICATE KEY UPDATE category = VALUES(category)", (user_id, p, category))
        targets = _rule_targets(cursor, user_id, p, category) if relabel else []
        if targets:
            cursor.executemany("UPDATE transactions SET category = %s WHERE id = %s AND user_id = %s",
                               [(new, tx_id, user_id) for tx_id, new in targets])
        conn.commit()
        return True, "Remembered.", len(targets)
    except mysql.connector.Error as e:
        conn.rollback()
        log.error("Saving a personal rule failed: %s", e)
        return False, "Could not remember that. Nothing was changed.", 0
    finally:
        conn.close()

def delete_user_rule(user_id, rule_id):
    """Forgets one rule. Lines it already labelled keep their category."""
    conn = get_db_connection()
    if conn is None: return False, "Database offline."
    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM user_rules WHERE rule_id = %s AND user_id = %s", (rule_id, user_id))
        conn.commit()
        return (True, "Forgotten.") if cursor.rowcount == 1 else (False, "Rule not found.")
    finally:
        conn.close()

# --- CONSENT ---

def get_consent(user_id, purpose):
    """This user's latest decision for a purpose, as {version, granted, decided_at}, or None if never asked."""
    row = _fetch("SELECT version, granted, decided_at FROM consent_log WHERE user_id = %s AND purpose = %s "
                 "ORDER BY consent_id DESC LIMIT 1", (user_id, purpose), one=True)
    return dict(row, granted=bool(row["granted"])) if row else None

def record_consent(user_id, purpose, version, granted):
    """Appends one decision; earlier ones are kept as the record of what was agreed and when. Returns (ok, message)."""
    if not (isinstance(purpose, str) and 0 < len(purpose) <= 30 and isinstance(version, str) and 0 < len(version) <= 30):
        return False, "Invalid consent record."
    conn = get_db_connection()
    if conn is None: return False, "Database offline."
    try:
        cursor = conn.cursor()
        cursor.execute("INSERT INTO consent_log (user_id, purpose, version, granted) VALUES (%s, %s, %s, %s)",
                       (user_id, purpose, version, bool(granted)))
        conn.commit()
        return True, "Saved."
    except mysql.connector.Error as e:
        conn.rollback()
        log.error("Saving a consent decision failed: %s", e)
        return False, "Could not save your choice. Nothing was changed."
    finally:
        conn.close()

# --- SIGN-IN LOCKOUT ---
# Times come from the database clock, so every app instance agrees. If the database is unreachable, sign-in
# fails anyway, so these quietly do nothing then.

def _attempt_key(username):
    return hashlib.sha256((username or "").strip().lower().encode("utf-8")).hexdigest()

def failed_logins(username, window_s):
    """Failed sign-ins for this username in the last window_s seconds."""
    row = _fetch("SELECT COUNT(*) AS n FROM login_attempts WHERE key_hash = %s "
                 "AND attempted_at > NOW() - INTERVAL %s SECOND", (_attempt_key(username), int(window_s)), one=True)
    return int(row["n"]) if row else 0

def _attempts_write(sql, params):
    conn = get_db_connection()
    if conn is None: return
    try:
        conn.cursor().execute(sql, params); conn.commit()
    except mysql.connector.Error as e:
        log.error("Updating sign-in attempts failed: %s", e)
    finally:
        conn.close()

def add_failed_login(username):
    _attempts_write("INSERT INTO login_attempts (key_hash) VALUES (%s)", (_attempt_key(username),))
    # keep the table small: nothing older than a day is ever needed
    _attempts_write("DELETE FROM login_attempts WHERE attempted_at < NOW() - INTERVAL 1 DAY LIMIT 1000", ())

def clear_failed_logins(username):
    _attempts_write("DELETE FROM login_attempts WHERE key_hash = %s", (_attempt_key(username),))

def has_bank_data(user_id):
    """True if the user has saved any statement, receipt or ledger line. An account with bank data needs its second
    lock before anything else, even if it was saved before the lock existed. Raises ConnectionError if offline."""
    conn = get_db_connection()
    if conn is None:
        raise ConnectionError("database unreachable")
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT EXISTS(SELECT 1 FROM documents WHERE user_id = %s) "
                       "OR EXISTS(SELECT 1 FROM transactions WHERE user_id = %s)", (int(user_id), int(user_id)))
        return bool(cursor.fetchone()[0])
    finally:
        conn.close()

def username_of(user_id):
    """The username for a user_id (for the authenticator app's account label). Raises ConnectionError if offline."""
    conn = get_db_connection()
    if conn is None:
        raise ConnectionError("database unreachable")
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT username FROM users WHERE user_id = %s", (int(user_id),))
        row = cursor.fetchone()
        return row[0] if row else ""
    finally:
        conn.close()

# --- API SESSIONS (user_sessions) ---
# The API's sign-in tokens. Only a SHA-256 of each token is stored, so a copy of the table cannot sign anyone in.
# Times use the database clock. IP address and user agent are left empty: personal data the app does not need.
# These raise ConnectionError when the database is unreachable, so the API can answer 503, not 401.
#
# Limits follow NIST SP 800-63B-4 at AAL2 (password plus a second factor): a session ends 24 hours after sign-in
# whatever happens, and after 1 hour without use. Within the 24 hours, an idle AAL2 session may be resumed with the
# password alone (NIST allows this at AAL2), which issues a new token.
# Stages ("lock when it matters", owner decision 2026-12-24):
#   'basic': password only. It can explore, record consent and set up the second lock, but it reaches no bank data.
#   'aal2':  password and second factor. Required for every route that reads or adds bank data.
#   'password' is the column default, so sessions from before the second factor existed are never accepted.
STAGES = ("basic", "aal2")
SESSION_MAX_S, SESSION_IDLE_S = 24 * 3600, 3600

def _session_conn():
    conn = get_db_connection()
    if conn is None:
        raise ConnectionError("database unreachable")
    return conn

def create_session(user_id, token_hash, stage="aal2"):
    """Stores a new session; returns its expiry (database time)."""
    if stage not in STAGES:
        raise ValueError("unknown session stage")
    ttl = SESSION_IDLE_S
    conn = _session_conn()
    try:
        cursor = conn.cursor()
        cursor.execute("INSERT INTO user_sessions (session_id, user_id, stage, expires_at) "
                       "VALUES (%s, %s, %s, NOW() + INTERVAL %s SECOND)", (token_hash, int(user_id), stage, int(ttl)))
        # keep the table small: nothing older than the 24-hour cap, and nothing signed out, is ever needed again
        cursor.execute("DELETE FROM user_sessions WHERE (created_at < NOW() - INTERVAL %s SECOND OR is_active = FALSE) "
                       "LIMIT 1000", (SESSION_MAX_S,))
        conn.commit()
        cursor.execute("SELECT expires_at FROM user_sessions WHERE session_id = %s", (token_hash,))
        return cursor.fetchone()[0]
    finally:
        conn.close()

def session_state(token_hash):
    """(user_id, stage, state) for an active session, or None. state is 'active', or 'idle' for a session past its
    hour of inactivity but within its 24 hours (an AAL2 one can be resumed with the password alone). Using an active
    session moves its inactivity limit forward, never past the 24-hour cap."""
    conn = _session_conn()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT user_id, stage, expires_at > NOW(), created_at > NOW() - INTERVAL %s SECOND "
                       "FROM user_sessions WHERE session_id = %s AND is_active = TRUE", (SESSION_MAX_S, token_hash))
        row = cursor.fetchone()
        if not row:
            return None
        uid, stage, live, within_max = int(row[0]), row[1], bool(row[2]), bool(row[3])
        if stage not in STAGES or not within_max:
            return None
        if not live:
            return uid, stage, "idle"
        # slide the inactivity limit, writing at most once every five minutes per session
        cursor.execute("UPDATE user_sessions SET expires_at = LEAST(created_at + INTERVAL %s SECOND, NOW() + INTERVAL %s SECOND) "
                       "WHERE session_id = %s AND expires_at < NOW() + INTERVAL %s SECOND",
                       (SESSION_MAX_S, SESSION_IDLE_S, token_hash, SESSION_IDLE_S - 300))
        conn.commit()
        return uid, stage, "active"
    finally:
        conn.close()

def resume_session(old_hash, new_hash):
    """Replaces an idle signed-in session (after the password was checked again) with a new token that keeps the
    original 24-hour cap. Returns the new expiry, or None if the old session cannot be resumed."""
    conn = _session_conn()
    try:
        cursor = conn.cursor()
        cursor.execute("INSERT INTO user_sessions (session_id, user_id, stage, created_at, expires_at) "
                       "SELECT %s, user_id, 'aal2', created_at, LEAST(created_at + INTERVAL %s SECOND, NOW() + INTERVAL %s SECOND) "
                       "FROM user_sessions WHERE session_id = %s AND is_active = TRUE AND stage = 'aal2' "
                       "AND created_at > NOW() - INTERVAL %s SECOND",
                       (new_hash, SESSION_MAX_S, SESSION_IDLE_S, old_hash, SESSION_MAX_S))
        if cursor.rowcount != 1:
            conn.rollback()
            return None
        cursor.execute("UPDATE user_sessions SET is_active = FALSE WHERE session_id = %s", (old_hash,))
        conn.commit()
        cursor.execute("SELECT expires_at FROM user_sessions WHERE session_id = %s", (new_hash,))
        return cursor.fetchone()[0]
    finally:
        conn.close()

def end_session(token_hash):
    """Signs one session out. Returns True if it was active."""
    conn = _session_conn()
    try:
        cursor = conn.cursor()
        cursor.execute("UPDATE user_sessions SET is_active = FALSE WHERE session_id = %s AND is_active = TRUE", (token_hash,))
        conn.commit()
        return cursor.rowcount == 1
    finally:
        conn.close()
