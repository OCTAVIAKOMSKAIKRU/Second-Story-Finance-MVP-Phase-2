"""Diagnostics for internal testing: off by default, never on Cloud Run, redacts before it stores, and names a fix."""
import logging
import pytest
from logic import diagnostics as dg


@pytest.fixture
def on(monkeypatch, tmp_path):
    monkeypatch.setenv("SS_DIAGNOSTICS", "1")
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.setattr(dg, "LOG_DIR", str(tmp_path))
    monkeypatch.setattr(dg, "LOG_FILE", str(tmp_path / "diagnostics.log"))
    dg._recent.clear()
    root = logging.getLogger()
    before = list(root.handlers)
    yield tmp_path
    for h in root.handlers[:]:
        if h not in before:
            root.removeHandler(h); h.close()


def test_off_by_default_and_never_on_cloud_run(monkeypatch):
    monkeypatch.delenv("SS_DIAGNOSTICS", raising=False)
    assert not dg.enabled() and dg.install() is False
    monkeypatch.setenv("SS_DIAGNOSTICS", "1"); monkeypatch.setenv("K_SERVICE", "ss-finance")
    assert not dg.enabled()


@pytest.mark.parametrize("raw,leaked", [
    ("code 734247 refused", "734247"),
    ("key SJEH4TTVCTY5DNENFYGVQRBIPAKIGEDG stored", "SJEH4TTVCTY5DNENFYGVQRBIPAKIGEDG"),
    ("Duplicate entry 'SYNTHETIC CAFE 98.50' for key 'tx_hash'", "SYNTHETIC CAFE"),
    ("mail synthetic.person@example.com", "synthetic.person@example.com"),
])
def test_redaction_removes_codes_keys_values_and_emails(raw, leaked):
    out = dg.redact(raw)
    assert leaked not in out


def test_redaction_keeps_what_names_the_problem():
    assert dg.redact("Can't connect to MySQL server on '127.0.0.1:3307'") == "Can't connect to MySQL server on '?'"
    assert "for key 'tx_hash'" in dg.redact("Duplicate entry '?' for key 'tx_hash'")
    assert "reason=clock_off" in dg.redact("sign-in code refused: reason=clock_off")


@pytest.mark.parametrize("msg,word", [
    ("statement save failed: IntegrityError errno=1062 sqlstate=23000: Duplicate entry '?' for key 'transactions.tx_hash'", "0004"),
    ("sign-in code refused: reason=already_used", "next code"),
    ("sign-in code refused: reason=clock_off", "automatic"),
    ("sign-in code refused: reason=wrong_code", "labelled"),
    ("A stored sign-in key could not be decrypted: SS_TOTP_KEY does not match", "original SS_TOTP_KEY"),
    ("Database schema is at 0003_passkeys, the app needs 0004", "alembic upgrade head"),
    ("Database connection failed: 2003 (HY000): Can't connect to MySQL server", "DB_HOST"),
    ("Database settings missing: DB_HOST, DB_USER. Read .env, but these keys are not in it.", "DB_*"),
])
def test_known_problems_come_with_a_fix(msg, word):
    cause, fix = dg.explain(msg)
    assert cause and word in fix


def test_unknown_problems_have_no_made_up_fix():
    assert dg.explain("something nobody has seen before") is None


def test_install_collects_and_writes_redacted_lines(on):
    assert dg.install() is True and dg.install() is False          # once
    logging.getLogger("ss.finance").warning("sign-in code refused: reason=clock_off (code 123456)")
    ev = dg.recent()[0]
    assert ev["level"] == "WARNING" and "123456" not in ev["message"] and "automatic" in ev["fix"]
    text = (on / "diagnostics.log").read_text(encoding="utf-8")
    assert "reason=clock_off" in text and "123456" not in text


def test_summary_counts_each_problem_once():
    lines = ["2026-12-24 18:00:00,1 WARNING ss.finance: sign-in code refused: reason=clock_off"] * 3 + \
            ["2026-12-24 18:00:01,1 ERROR x: brand new failure 42"]
    out = dg.summarise(lines)
    assert out[0][0] == 3 and "clock" in out[0][1] and out[0][2]
    assert out[1][0] == 1 and out[1][2] is None
