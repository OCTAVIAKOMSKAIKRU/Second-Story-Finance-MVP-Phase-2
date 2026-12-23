"""Alembic setup checks that need no database. The upgrade itself is tested in test_db_integration.py."""
import io, os, sys
from contextlib import redirect_stdout
ROOT = os.path.dirname(os.path.dirname(__file__)); sys.path.insert(0, ROOT)
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

def cfg():
    return Config(os.path.join(ROOT, "alembic.ini"))

def test_app_expects_the_newest_migration():
    from database.db_manager import SCHEMA_REVISION
    heads = ScriptDirectory.from_config(cfg()).get_heads()
    assert heads == [SCHEMA_REVISION], f"set SCHEMA_REVISION in database/db_manager.py to {heads}"

def test_offline_sql_creates_every_table_and_drops_nothing():
    out = io.StringIO()
    with redirect_stdout(out):
        command.upgrade(cfg(), "head", sql=True)
    sql = out.getvalue()
    for t in ("users", "user_sessions", "documents", "transactions", "user_rules", "consent_log", "login_attempts", "receipts",
              "recovery_codes"):
        assert f"CREATE TABLE IF NOT EXISTS {t} (" in sql
    for col in ("totp_secret_enc", "totp_enabled_at", "totp_last_step", "stage"):
        assert f"ADD COLUMN {col} " in sql
    import re
    destructive = re.findall(r"^\s*(DROP|TRUNCATE|DELETE|ALTER TABLE \w+ DROP)\b", sql, re.I | re.M)
    assert not destructive, destructive

def test_no_database_address_in_the_config():
    text = open(os.path.join(ROOT, "alembic.ini")).read()
    assert "sqlalchemy.url" not in text and "mysql" not in text.lower().replace("mysql cannot", "")
