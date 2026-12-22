"""Alembic runs this. It connects with the app's own DB_* settings (environment first, then .env), never a URL in a file."""
import os
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from database.db_manager import missing_settings, settings_help  # noqa: E402  (importing it loads .env like the app)
from database.engine import db_url  # noqa: E402

if context.config.config_file_name:
    fileConfig(context.config.config_file_name, disable_existing_loggers=False)

if context.is_offline_mode():
    # `--sql`: write the SQL out for review. Needs only the dialect, so no address or password is used.
    context.configure(dialect_name="mysql", literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    missing = missing_settings()
    if missing:
        raise SystemExit(settings_help(missing))
    engine = create_engine(db_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, transaction_per_migration=True)
        with context.begin_transaction():
            context.run_migrations()
