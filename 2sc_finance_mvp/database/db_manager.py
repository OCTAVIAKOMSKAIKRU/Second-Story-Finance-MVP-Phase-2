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

def _ignore(cursor, sql, *errnos):
    """Run an idempotent schema change, ignoring the 'already exists' error codes given."""
    try:
        cursor.execute(sql)
    except mysql.connector.Error as err:
        if err.errno not in errnos:
            raise

# 2. Database Initialization
def init_db():
    """Creates tables and applies additive migrations. Returns True when the schema is ready."""
    conn = get_db_connection()
    if conn is None:
        return False
    try:
        cursor = conn.cursor()

        # 1. Users Table
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INT AUTO_INCREMENT PRIMARY KEY,
            username VARCHAR(50) UNIQUE NOT NULL,
            password_hash VARCHAR(255) NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

        # 2. Sessions Table (reserved for server-side sessions; not used by the app yet)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_sessions (
            session_id VARCHAR(64) PRIMARY KEY,
            user_id INT NOT NULL,
            ip_address VARCHAR(45),
            user_agent TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            expires_at TIMESTAMP NOT NULL,
            is_active BOOLEAN DEFAULT TRUE,
            FOREIGN KEY (user_id) REFERENCES users(user_id)
        )
    """)

        # 3. Documents Table (The Vault)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS documents (
            doc_id INT AUTO_INCREMENT PRIMARY KEY,
            user_id INT NOT NULL,
            file_name VARCHAR(255),
            display_name VARCHAR(255),
            file_hash VARCHAR(64),
            upload_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            file_type ENUM('statement', 'receipt') DEFAULT 'statement',
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        )
    """)
        # Additive migration for databases created before file_hash existed (1060 = column exists)
        _ignore(cursor, "ALTER TABLE documents ADD COLUMN file_hash VARCHAR(64) AFTER display_name", 1060)

        # 4. Transactions (the ledger). tx_hash stops the same line being stored twice per user;
        #    receipt_doc_id records which receipt document matched the payment.
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            id INT AUTO_INCREMENT PRIMARY KEY,
            user_id INT NOT NULL,
            doc_id INT,
            date DATE NOT NULL,
            description TEXT,
            amount DECIMAL(10,2),
            balance DECIMAL(10,2),
            category VARCHAR(50) DEFAULT 'Uncategorized',
            receipt_matched BOOLEAN DEFAULT FALSE,
            tx_hash VARCHAR(64) NULL,
            receipt_doc_id INT NULL,
            UNIQUE KEY uq_user_tx (user_id, tx_hash),
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
            FOREIGN KEY (doc_id) REFERENCES documents(doc_id) ON DELETE CASCADE
        )
    """)
        # Additive migrations for Phase 2 databases (1060 = column exists, 1061 = index exists)
        _ignore(cursor, "ALTER TABLE transactions ADD COLUMN tx_hash VARCHAR(64) NULL", 1060)
        _ignore(cursor, "ALTER TABLE transactions ADD COLUMN receipt_doc_id INT NULL", 1060)
        try:
            _ignore(cursor, "ALTER TABLE transactions ADD UNIQUE KEY uq_user_tx (user_id, tx_hash)", 1061)
        except mysql.connector.Error as err:
            if err.errno != 1062:  # existing duplicate hashes: keep running, the migration script reports them
                raise
            log.warning("uq_user_tx not created: duplicate tx_hash values exist. Run migrate_phase2b.py.")

        # 5. Personal rules, one set per user: lines whose description contains `pattern` get `category`
        #    (direction rules in logic/categorize.rule_label). One category per pattern per user.
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_rules (
            rule_id INT AUTO_INCREMENT PRIMARY KEY,
            user_id INT NOT NULL,
            pattern VARCHAR(100) NOT NULL,
            category VARCHAR(50) NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE KEY uq_user_pattern (user_id, pattern),
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        )
    """)

        # 6. Consent decisions, append-only: one row per answer, the latest row per user and purpose wins. The version
        #    is the consent text the user saw (logic/analytics.CONSENT_VERSION); a new version asks again.
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS consent_log (
            consent_id INT AUTO_INCREMENT PRIMARY KEY,
            user_id INT NOT NULL,
            purpose VARCHAR(30) NOT NULL,
            version VARCHAR(30) NOT NULL,
            granted BOOLEAN NOT NULL,
            decided_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            KEY ix_user_purpose (user_id, purpose, consent_id),
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        )
    """)

        # 7. Failed sign-ins, for the lockout (security.py). Shared by every app instance and kept across restarts.
        #    key_hash is SHA-256 of the lower-cased username, so names typed by mistake are not stored readable.
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS login_attempts (
            attempt_id BIGINT AUTO_INCREMENT PRIMARY KEY,
            key_hash CHAR(64) NOT NULL,
            attempted_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            KEY ix_key_time (key_hash, attempted_at)
        )
    """)

        # 8. Receipts Table (reserved for itemised receipts; not used by the app yet)
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS receipts (
            receipt_id INT AUTO_INCREMENT PRIMARY KEY,
            user_id INT NOT NULL,
            merchant_name VARCHAR(100),
            total_amount DECIMAL(10,2),
            items_json JSON,
            image_path TEXT,
            FOREIGN KEY (user_id) REFERENCES users(user_id)
        )
    """)
        conn.commit()
        return True
    except mysql.connector.Error as e:
        log.error("Schema initialisation failed: %s", e)
        st.error("The database schema could not be prepared. Check the server log.")
        return False
    finally:
        conn.close()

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

def create_document_record(user_id, file_name, display_name, file_hash, file_type='statement'):
    conn = get_db_connection()
    if conn is None:
        return None
    try:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO documents (user_id, file_name, display_name, file_hash, file_type)
            VALUES (%s, %s, %s, %s, %s)
        """, (user_id, file_name, display_name[:MAX_DOC_NAME], file_hash, file_type))
        conn.commit()
        return cursor.lastrowid
    finally:
        conn.close()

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

def register_user(username, password):
    problem = validate_credentials(username, password)
    if problem:
        return False, problem

    conn = get_db_connection()
    if not conn: return False, "Database offline."

    hashed = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
    try:
        c = conn.cursor()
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

def login_user(username, password):
    if not username or not password or len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        return None
    row = _fetch("SELECT user_id, password_hash FROM users WHERE username = %s", (username,), one=True)
    if row and bcrypt.checkpw(password.encode('utf-8'), row["password_hash"].encode('utf-8')):
        return row["user_id"]
    return None

def get_user_transactions(user_id):
    """Fetches all transactions for the user to populate the UI automatically."""
    return _fetch("SELECT * FROM transactions WHERE user_id = %s ORDER BY date DESC, id DESC", (user_id,))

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
