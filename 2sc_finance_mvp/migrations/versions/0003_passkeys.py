"""Passkeys: the main second lock ("use your fingerprint or screen lock"), NIST SP 800-63B-4 AAL2.

Additive only: one nullable column on users, two new tables. No existing row is rewritten.

- users.webauthn_handle: a random 32-byte handle given to the phone instead of the user_id, so the passkey carries no
  database number or name.
- passkeys: one row per registered passkey: its id, public key and signature counter. Never a private key: those never
  leave the phone (or the phone's own synced keychain).
- auth_challenges: one-use random challenges, stored only as SHA-256 hashes, valid for five minutes.

Revision ID: 0003_passkeys
Revises: 0002_second_factor
Create Date: 2026-12-24
"""
from alembic import context, op
from sqlalchemy.exc import DBAPIError

revision = "0003_passkeys"
down_revision = "0002_second_factor"
branch_labels = None
depends_on = None

# Each (statement, errnos meaning "already done"): 1060 duplicate column, 1061 duplicate key. Safe to run twice.
STEPS = [
    ("ALTER TABLE users ADD COLUMN webauthn_handle VARBINARY(64) NULL", (1060,)),
    ("ALTER TABLE users ADD UNIQUE KEY uq_webauthn_handle (webauthn_handle)", (1061,)),
    ("""CREATE TABLE IF NOT EXISTS passkeys (
        passkey_id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        credential_id VARBINARY(1023) NOT NULL,
        credential_hash CHAR(64) NOT NULL,
        public_key BLOB NOT NULL,
        sign_count BIGINT NOT NULL DEFAULT 0,
        backed_up BOOLEAN NOT NULL DEFAULT FALSE,
        name VARCHAR(60) NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        last_used_at TIMESTAMP NULL,
        UNIQUE KEY uq_credential (credential_hash),
        KEY idx_user (user_id),
        FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
    )""", ()),
    ("""CREATE TABLE IF NOT EXISTS auth_challenges (
        challenge_hash CHAR(64) PRIMARY KEY,
        purpose VARCHAR(12) NOT NULL,
        user_id INT NULL,
        expires_at TIMESTAMP NOT NULL,
        KEY idx_expires (expires_at),
        FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
    )""", ()),
]


def _errno(err):
    return getattr(getattr(err, "orig", None), "errno", None)


def upgrade():
    if context.is_offline_mode():
        for sql, _ in STEPS:
            op.execute(sql)
        return
    bind = op.get_bind()
    for sql, already in STEPS:
        try:
            bind.exec_driver_sql(sql)
        except DBAPIError as err:
            if _errno(err) not in already:
                raise


def downgrade():
    raise NotImplementedError("Not reversible here: dropping these tables would delete every user's passkeys. "
                              "Restore the backup taken before the upgrade instead.")
