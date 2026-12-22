"""Baseline: the schema as init_db() created it up to 2026-12-22 (Phase 3b).

Safe on a new database and on an existing one: every table is CREATE TABLE IF NOT EXISTS, and the column and index
additions for older Phase 2 databases skip what is already there. On a current database it changes no table; Alembic
only records that the database is at this revision.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-22
"""
import logging

from alembic import context, op
from sqlalchemy.exc import DBAPIError

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None

log = logging.getLogger("alembic")

# Frozen copy. Never edit to change the schema: add a new revision instead.
TABLES = [
    """CREATE TABLE IF NOT EXISTS users (
        user_id INT AUTO_INCREMENT PRIMARY KEY,
        username VARCHAR(50) UNIQUE NOT NULL,
        password_hash VARCHAR(255) NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )""",
    # reserved for server-side sessions; not used by the app yet
    """CREATE TABLE IF NOT EXISTS user_sessions (
        session_id VARCHAR(64) PRIMARY KEY,
        user_id INT NOT NULL,
        ip_address VARCHAR(45),
        user_agent TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        expires_at TIMESTAMP NOT NULL,
        is_active BOOLEAN DEFAULT TRUE,
        FOREIGN KEY (user_id) REFERENCES users(user_id)
    )""",
    """CREATE TABLE IF NOT EXISTS documents (
        doc_id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        file_name VARCHAR(255),
        display_name VARCHAR(255),
        file_hash VARCHAR(64),
        upload_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        file_type ENUM('statement', 'receipt') DEFAULT 'statement',
        FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS transactions (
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
    )""",
    """CREATE TABLE IF NOT EXISTS user_rules (
        rule_id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        pattern VARCHAR(100) NOT NULL,
        category VARCHAR(50) NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE KEY uq_user_pattern (user_id, pattern),
        FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS consent_log (
        consent_id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        purpose VARCHAR(30) NOT NULL,
        version VARCHAR(30) NOT NULL,
        granted BOOLEAN NOT NULL,
        decided_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        KEY ix_user_purpose (user_id, purpose, consent_id),
        FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
    )""",
    """CREATE TABLE IF NOT EXISTS login_attempts (
        attempt_id BIGINT AUTO_INCREMENT PRIMARY KEY,
        key_hash CHAR(64) NOT NULL,
        attempted_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
        KEY ix_key_time (key_hash, attempted_at)
    )""",
    # reserved for itemised receipts; not used by the app yet
    """CREATE TABLE IF NOT EXISTS receipts (
        receipt_id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        merchant_name VARCHAR(100),
        total_amount DECIMAL(10,2),
        items_json JSON,
        image_path TEXT,
        FOREIGN KEY (user_id) REFERENCES users(user_id)
    )""",
]

# Additions for databases made before these existed, run right after their table, in init_db()'s order.
# MySQL errors skipped: 1060 column exists, 1061 index exists.
ADDITIONS = {
    "documents": [("ALTER TABLE documents ADD COLUMN file_hash VARCHAR(64) AFTER display_name", (1060,))],
    "transactions": [("ALTER TABLE transactions ADD COLUMN tx_hash VARCHAR(64) NULL", (1060,)),
                     ("ALTER TABLE transactions ADD COLUMN receipt_doc_id INT NULL", (1060,)),
                     ("ALTER TABLE transactions ADD UNIQUE KEY uq_user_tx (user_id, tx_hash)", (1061,))],
}


def _errno(err):
    return getattr(getattr(err, "orig", None), "errno", None)


def upgrade():
    if context.is_offline_mode():   # `alembic upgrade head --sql`: show the statements; additions need a live check
        for create in TABLES:
            op.execute(create)
        op.execute("-- Older databases also get the column and index additions in ADDITIONS, each skipped if present")
        return
    bind = op.get_bind()
    for create in TABLES:
        bind.exec_driver_sql(create)
        table = create.split("EXISTS", 1)[1].split("(", 1)[0].strip()
        for sql, already in ADDITIONS.get(table, []):
            try:
                bind.exec_driver_sql(sql)
            except DBAPIError as err:
                if _errno(err) in already:
                    continue
                if _errno(err) == 1062 and "uq_user_tx" in sql:   # duplicate hashes in an old ledger
                    log.warning("uq_user_tx not created: duplicate tx_hash values exist. Run migrate_phase2b.py.")
                    continue
                raise


def downgrade():
    raise NotImplementedError("The baseline is not reversible: undoing it would drop every table and its data.")
