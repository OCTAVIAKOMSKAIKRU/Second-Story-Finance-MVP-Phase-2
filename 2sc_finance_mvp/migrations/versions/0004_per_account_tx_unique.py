"""Statement lines are unique per account, not across accounts.

Some databases made before the baseline carry a unique index on transactions.tx_hash alone. Then the same statement
line cannot exist in two accounts: the second account's save fails ("Duplicate entry ... for key 'tx_hash'"), and
that failure tells it another account holds the same line. The baseline's own key, uq_user_tx (user_id, tx_hash),
is the intended rule.

This drops any UNIQUE index on transactions whose only column is tx_hash, and makes sure uq_user_tx exists.
No row is changed or deleted: an index is removed, the data stays. On a database without the old index it does
nothing. Downgrade does not put the old index back, because that would bring the bug back.

Revision ID: 0004_per_account_tx_unique
Revises: 0003_passkeys
Create Date: 2026-12-24
"""
from alembic import context, op
from sqlalchemy.exc import DBAPIError

revision = "0004_per_account_tx_unique"
down_revision = "0003_passkeys"
branch_labels = None
depends_on = None

FIND = """SELECT index_name FROM information_schema.statistics
          WHERE table_schema = DATABASE() AND table_name = 'transactions' AND non_unique = 0
          GROUP BY index_name HAVING COUNT(*) = 1 AND MAX(column_name) = 'tx_hash'"""


def upgrade():
    if context.is_offline_mode():
        op.execute("-- Drops any UNIQUE index on transactions(tx_hash) alone (found at run time), keeps uq_user_tx")
        return
    bind = op.get_bind()
    for (name,) in bind.exec_driver_sql(FIND).fetchall():
        bind.exec_driver_sql(f"ALTER TABLE transactions DROP INDEX `{name.replace('`', '')}`")
    try:
        bind.exec_driver_sql("ALTER TABLE transactions ADD UNIQUE KEY uq_user_tx (user_id, tx_hash)")
    except DBAPIError as e:
        if getattr(getattr(e, "orig", None), "errno", None) != 1061:   # 1061: it already exists
            raise


def downgrade():
    pass   # the old cross-account index is a bug; it is not restored
