"""Second sign-in factor (NIST SP 800-63B-4 AAL2): authenticator-app codes and saved recovery codes.

Additive only: three nullable columns on users, one column on user_sessions, one new table. No existing row is
rewritten. Sessions created before this revision get stage 'password' from the column default, and the app accepts
only stage 'aal2' for signed-in use, so those older password-only sessions stop working by themselves.

Revision ID: 0002_second_factor
Revises: 0001_baseline
Create Date: 2026-12-23
"""
from alembic import context, op
from sqlalchemy.exc import DBAPIError

revision = "0002_second_factor"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None

# Each (statement, errnos meaning "already done"): 1060 duplicate column. Safe to run twice.
STEPS = [
    ("ALTER TABLE users ADD COLUMN totp_secret_enc VARCHAR(255) NULL", (1060,)),   # encrypted with SS_TOTP_KEY
    ("ALTER TABLE users ADD COLUMN totp_enabled_at TIMESTAMP NULL", (1060,)),     # NULL until a first code is confirmed
    ("ALTER TABLE users ADD COLUMN totp_last_step BIGINT NULL", (1060,)),         # newest accepted step: codes work once
    ("ALTER TABLE user_sessions ADD COLUMN stage VARCHAR(10) NOT NULL DEFAULT 'password'", (1060,)),
    ("""CREATE TABLE IF NOT EXISTS recovery_codes (
        code_id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        code_prefix CHAR(4) NOT NULL,
        code_hash VARCHAR(100) NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        used_at TIMESTAMP NULL,
        KEY idx_user_prefix (user_id, code_prefix),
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
    raise NotImplementedError("Not reversible here: dropping these columns would delete every user's second factor. "
                              "Restore the backup taken before the upgrade instead.")
