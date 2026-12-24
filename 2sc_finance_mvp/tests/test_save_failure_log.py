"""A failed save is logged with its cause but without the user's statement lines. No database needed."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from mysql.connector import errors as myerr
from sqlalchemy import exc

from database.ingest import describe_failure


def test_the_log_names_the_cause_and_masks_values():
    orig = myerr.DataError(msg="Incorrect decimal value: 'SYNTHETIC-SHOP 123' for column 'amount' at row 2", errno=1366,
                           sqlstate="22007")
    e = exc.DataError("INSERT INTO transactions ...", {"desc": "SYNTHETIC-SHOP 123", "amt": "x"}, orig)
    assert "SYNTHETIC-SHOP" in str(e)                       # what must never be logged
    line = describe_failure(e)
    assert "SYNTHETIC-SHOP" not in line and "123" not in line.split("row")[0]
    assert "errno=1366" in line and "sqlstate=22007" in line and "column 'amount'" in line


def test_a_plain_error_logs_its_type_only():
    assert describe_failure(ValueError("SYNTHETIC-SHOP")) == "ValueError"
