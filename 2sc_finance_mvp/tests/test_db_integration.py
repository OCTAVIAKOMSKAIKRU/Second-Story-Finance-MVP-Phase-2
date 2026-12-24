"""
Runs the real database functions against a DISPOSABLE MySQL/MariaDB database. Skipped unless SS_TEST_DB=1.
It creates and empties tables, so never point it at a database with real data:
    SS_TEST_DB=1 DB_HOST=127.0.0.1 DB_PORT=3306 DB_USER=... DB_PASS=... DB_NAME=ss_test pytest tests/test_db_integration.py
Synthetic data only.
"""
import os, sys
import pytest
if os.getenv("SS_TEST_DB") != "1":
    pytest.skip("set SS_TEST_DB=1 and point DB_* at a disposable database", allow_module_level=True)
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from cryptography.fernet import Fernet
os.environ.setdefault("SS_TOTP_KEY", Fernet.generate_key().decode())   # a throwaway key for the test database only
import pandas as pd
from database import db_manager as db
from database.ingest import save_statement
from database.receipts import match_receipt

def _rows(*items):
    return pd.DataFrame([dict(date=pd.Timestamp(d), description=x, amount=a, balance=b, category="General Spending") for d, x, a, b in items])

def _upgrade():
    from alembic import command
    from alembic.config import Config
    command.upgrade(Config(os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic.ini")), "head")

@pytest.fixture(scope="module")
def users():
    _upgrade()
    assert db.init_db()
    conn = db.get_db_connection(); c = conn.cursor()
    for t in ("transactions", "documents", "user_sessions", "receipts", "users"):
        c.execute(f"DELETE FROM {t}")
    conn.commit(); conn.close()
    assert db.register_user("alice_t", "alice-password")[0] and db.register_user("bob_t", "bobby-password")[0]
    return db.login_user("alice_t", "alice-password"), db.login_user("bob_t", "bobby-password")

def test_init_db_is_idempotent(users):
    assert db.init_db() and db.init_db()

def _sql(q, *p):
    conn = db.get_db_connection(); c = conn.cursor(); c.execute(q, p)
    rows = c.fetchall() if c.with_rows else None
    conn.commit(); conn.close(); return rows

def test_app_refuses_a_database_at_another_revision(users):
    _sql("UPDATE alembic_version SET version_num = 'someone_else'")
    try:
        assert db.init_db() is False
    finally:
        _sql("UPDATE alembic_version SET version_num = %s", db.SCHEMA_REVISION)
    assert db.init_db()

def test_baseline_adopts_an_existing_database_without_touching_it(users):
    a, _ = users
    tables = lambda: {t: _sql(f"SHOW CREATE TABLE {t}")[0][1] for (t,) in _sql("SHOW TABLES") if t != "alembic_version"}
    before, users_before = tables(), _sql("SELECT COUNT(*) FROM users")
    _sql("DROP TABLE alembic_version")       # Alembic's own bookkeeping table: as on a database made by the old init_db
    assert db.init_db() is False
    _upgrade(); _upgrade()                    # adopts it, and a second run is a no-op
    assert tables() == before and _sql("SELECT COUNT(*) FROM users") == users_before
    assert db.init_db()

def test_the_same_line_can_live_in_two_accounts_after_0004(users):
    """Some old databases had UNIQUE(tx_hash) alone: the second account's save failed and told it another account
    held the line. 0004 drops that index and keeps the per-account key, changing no rows."""
    db.register_user("shared_a", "shared-a-password"); db.register_user("shared_b", "shared-b-password")
    a, b = db.login_user("shared_a", "shared-a-password"), db.login_user("shared_b", "shared-b-password")
    _sql("ALTER TABLE transactions ADD UNIQUE KEY tx_hash (tx_hash)")
    _sql("UPDATE alembic_version SET version_num = '0003_passkeys'")
    line = _rows(("2030-03-01", "SYNTHETIC SHARED SHOP", -55.0, 945.0))
    save_statement(a, "a.pdf", "a", "a" * 64, line)
    with pytest.raises(Exception):
        save_statement(b, "b.pdf", "b", "b" * 64, line)          # the bug, before the migration
    rows_before = _sql("SELECT COUNT(*) FROM transactions")
    _upgrade(); _upgrade()                                        # a second run changes nothing
    uniques = {r[0] for r in _sql("SELECT index_name FROM information_schema.statistics WHERE table_schema = DATABASE() "
                                  "AND table_name = 'transactions' AND non_unique = 0")}
    assert "tx_hash" not in uniques and "uq_user_tx" in uniques
    assert _sql("SELECT COUNT(*) FROM transactions") == rows_before
    assert save_statement(b, "b.pdf", "b", "b" * 64, line)["inserted"] == 1
    assert save_statement(a, "a2.pdf", "a2", "c" * 64, line)["inserted"] == 0   # still once per account
    assert db.init_db()

def test_a_replace_is_all_or_nothing(users):
    db.register_user("rep_a", "rep-a-password"); db.register_user("rep_b", "rep-b-password")
    a, b = db.login_user("rep_a", "rep-a-password"), db.login_user("rep_b", "rep-b-password")
    mine = save_statement(a, "m.pdf", "m", "m" * 64, _rows(("2030-04-01", "SYNTHETIC MINE", -10.0, 90.0)))["doc_id"]
    theirs = save_statement(b, "t.pdf", "t", "t" * 64, _rows(("2030-04-02", "SYNTHETIC THEIRS", -20.0, 80.0)))["doc_id"]
    with pytest.raises(LookupError):                     # not A's statement: nothing changes, not even A's new read
        save_statement(a, "x.pdf", "x", "x" * 64, _rows(("2030-04-03", "SYNTHETIC NEW", -5.0, 85.0)), replaces=theirs)
    assert [t["description"] for t in db.get_user_transactions(a)] == ["SYNTHETIC MINE"]
    assert [t["description"] for t in db.get_user_transactions(b)] == ["SYNTHETIC THEIRS"]
    out = save_statement(a, "m.pdf", "m", "m" * 64, _rows(("2030-04-01", "SYNTHETIC MINE AGAIN", -10.0, 90.0)), replaces=mine)
    assert out["inserted"] == 1 and [t["description"] for t in db.get_user_transactions(a)] == ["SYNTHETIC MINE AGAIN"]

def test_setup_keeps_the_key_already_scanned(users):
    """Refreshing the setup screen must not replace the key on the phone: the same key comes back until confirmed."""
    from database import second_factor as mfa
    from logic import totp
    db.register_user("scan_a", "scan-a-password"); uid = db.login_user("scan_a", "scan-a-password")
    k1, _ = mfa.begin_setup(uid)
    k2, _ = mfa.begin_setup(uid)                       # e.g. the page was refreshed after scanning
    assert k1 and k1 == k2
    good, _, codes = mfa.confirm_setup(uid, totp.code_at(k1, totp.current_step()))
    assert good and len(codes) == 8
    k3, msg = mfa.begin_setup(uid)
    assert k3 is None and "already set up" in msg

def test_a_used_code_is_told_apart_from_a_wrong_one(users):
    from database import second_factor as mfa
    from logic import totp
    db.register_user("used_a", "used-a-password"); uid = db.login_user("used_a", "used-a-password")
    k, _ = mfa.begin_setup(uid)
    code = totp.code_at(k, totp.current_step())
    assert mfa.confirm_setup(uid, code)[0]
    assert mfa.verify(uid, code) == (False, None)            # the same window again: refused
    assert mfa.why_refused(uid, code) == "already_used"       # and the app can say why
    wrong = next(x for x in ("000000", "111111", "222222") if all(totp.code_at(k, s) != x
                 for s in range(totp.current_step() - 121, totp.current_step() + 122)))
    assert mfa.why_refused(uid, wrong) == "wrong_code"
    off = totp.code_at(k, totp.current_step() + 20)            # ten minutes ahead: a phone clock that is off
    if all(totp.code_at(k, s) != off for s in range(totp.current_step() - 1, totp.current_step() + 2)):
        assert mfa.why_refused(uid, off) == "clock_off"
    assert mfa.why_refused(uid, "ABCD-EFGH-JKLM-NPQR-STUV") == "recovery_not_found"

def test_a_code_on_a_passkey_only_account_says_so(users):
    """No authenticator app, only a passkey: a typed code is not 'no lock', it is the wrong kind of lock."""
    from database import second_factor as mfa
    db.register_user("pk_only", "pk-only-password"); uid = db.login_user("pk_only", "pk-only-password")
    assert mfa.why_refused(uid, "123456") == "no_lock"
    conn = db.get_db_connection(); c = conn.cursor()
    c.execute("INSERT INTO passkeys (user_id, credential_id, credential_hash, public_key, sign_count, backed_up, name) "
              "VALUES (%s, %s, %s, %s, 0, 0, 'synthetic device')", (uid, b"synthetic-id", "0" * 64, b"synthetic-key"))
    conn.commit(); conn.close()
    assert mfa.why_refused(uid, "123456") == "passkey_only"
    assert "fingerprint" in mfa.REFUSED["passkey_only"]

def test_credentials_are_validated(users):
    assert db.register_user("x" * 60, "long-enough-pw")[0] is False
    assert db.register_user("ok_name", "short")[0] is False
    assert db.register_user("<b>x</b>", "long-enough-pw")[0] is False
    assert db.register_user("alice_t", "alice-password") == (False, "This username is already taken.")
    assert db.login_user("alice_t", "x" * 100) is None          # no bcrypt crash on >72 bytes
    assert db.login_user("alice_t", "wrong-password") is None

def test_statement_save_is_atomic_and_dedupes_across_statements(users):
    a, _ = users
    r1 = save_statement(a, "aug.pdf", "Statement Aug", "hash-aug", _rows(("2026-08-02", "RENT", -8200, 26700), ("2026-08-03", "SPAR", -100, 26600)))
    assert r1["inserted"] == 2 and r1["already_in_ledger"] == 0
    # overlapping statement: one line already stored
    r2 = save_statement(a, "aug2.pdf", "Statement Aug 2", "hash-aug2", _rows(("2026-08-03", "SPAR", -100, 26600), ("2026-08-04", "BOLT", -50, 26550)))
    assert r2["inserted"] == 1 and r2["already_in_ledger"] == 1
    assert len(db.get_user_transactions(a)) == 3

def test_failed_save_leaves_no_orphan_document(users):
    a, _ = users
    before = len(db.get_user_documents(a))
    bad = _rows(("2026-08-05", "X", -1, 1)); bad.loc[0, "category"] = "C" * 80   # longer than VARCHAR(50)
    with pytest.raises(Exception):
        save_statement(a, "bad.pdf", "Bad", "hash-bad", bad)
    assert len(db.get_user_documents(a)) == before and db.get_document_by_hash(a, "hash-bad") is None

def test_users_cannot_touch_each_others_data(users):
    a, b = users
    tx = db.get_user_transactions(a)[0]; doc = db.get_user_documents(a)[0]
    db.update_mysql_records(pd.DataFrame([dict(id=tx["id"], category="Entertainment")]), b)
    assert db.rename_document(doc["doc_id"], "bob was here", b) == (False, "Document not found.")
    assert db.delete_document_bundle(doc["doc_id"], b)[0] is False
    assert match_receipt(b, tx["id"], "r.jpg", "Receipt", "hash-r-bob")[0] is False
    after = {t["id"]: t for t in db.get_user_transactions(a)}
    assert after[tx["id"]]["category"] == tx["category"] and db.get_user_documents(a)[0]["display_name"] == doc["display_name"]
    assert db.get_user_transactions(b) == [] and db.get_document_by_hash(b, "hash-aug") is None

def test_category_edits_are_validated_and_saved(users):
    a, _ = users
    tx = db.get_user_transactions(a)[0]
    assert db.update_mysql_records(pd.DataFrame([dict(id=tx["id"], category="Not A Category")]), a)[0] == 0
    assert db.update_mysql_records(pd.DataFrame([dict(id=tx["id"], category="Entertainment")]), a)[0] == 1
    assert {t["id"]: t for t in db.get_user_transactions(a)}[tx["id"]]["category"] == "Entertainment"

def test_rename_validates_and_saves(users):
    a, _ = users
    doc = db.get_user_documents(a)[0]
    assert db.rename_document(doc["doc_id"], "   ", a)[0] is False
    assert db.rename_document(doc["doc_id"], "August statement", a) == (True, "Renamed.")

def test_receipt_match_unmatch_cycle(users):
    a, _ = users
    spar = next(t for t in db.get_user_transactions(a) if t["description"] == "SPAR")
    assert match_receipt(a, spar["id"], "r.jpg", "Receipt R 100", "hash-r1") == (True, "Matched.")
    assert match_receipt(a, spar["id"], "r2.jpg", "Receipt R 100", "hash-r2")[0] is False     # already matched
    bolt = next(t for t in db.get_user_transactions(a) if t["description"] == "BOLT")
    assert match_receipt(a, bolt["id"], "r.jpg", "Receipt", "hash-r1")[0] is False             # same image twice
    receipt_doc = db.get_document_by_hash(a, "hash-r1")
    assert receipt_doc["file_type"] == "receipt"
    ok, _ = db.delete_document_bundle(receipt_doc["doc_id"], a)
    spar_after = next(t for t in db.get_user_transactions(a) if t["id"] == spar["id"])
    assert ok and not spar_after["receipt_matched"] and spar_after["receipt_doc_id"] is None   # payment is un-matched, not deleted

def test_deleting_a_statement_removes_only_its_lines(users):
    a, _ = users
    doc = db.get_document_by_hash(a, "hash-aug2")
    assert db.delete_document_bundle(doc["doc_id"], a)[0]
    assert sorted(t["description"] for t in db.get_user_transactions(a)) == ["RENT", "SPAR"]

# --- Phase 3a: personal rules are stored per user and relabel only that user's lines --------------------
def test_rules_are_validated(users):
    a, _ = users
    assert db.remember_rule(a, "abc", "Monthly Income")[0] is False                 # too short
    assert db.remember_rule(a, "ACME PAYROLL", "Not A Category")[0] is False
    assert db.get_user_rules(a) == {}

def test_remember_relabels_only_this_users_matching_lines(users):
    a, b = users
    rows = _rows(("2026-09-25", "ACME PAY 0925", 30000, 60000), ("2026-09-26", "ACME PAY REFUND 1", -100, 59900))
    rows["category"] = ["Other Credits", "General Spending"]
    save_statement(a, "sep.pdf", "Sep", "hash-sep-a", rows)
    save_statement(b, "sep.pdf", "Sep", "hash-sep-b", rows)
    assert db.preview_rule(a, "acme pay", "Monthly Income") == 1
    ok, _, n = db.remember_rule(a, "  acme   pay ", "Monthly Income")
    assert ok and n == 1                                                            # the debit is not income
    cats = {t["description"]: t["category"] for t in db.get_user_transactions(a)}
    assert cats["ACME PAY 0925"] == "Monthly Income" and cats["ACME PAY REFUND 1"] == "General Spending"
    assert {t["category"] for t in db.get_user_transactions(b) if t["description"].startswith("ACME")} == {"Other Credits", "General Spending"}
    assert db.get_user_rules(a) == {"Monthly Income": ["ACME PAY"]} and db.get_user_rules(b) == {}
    assert db.preview_rule(a, "ACME PAY", "Monthly Income") == 0                    # nothing left to change

def test_relearning_a_pattern_repoints_it_and_longer_rules_keep_their_lines(users):
    a, _ = users
    assert db.remember_rule(a, "ACME PAY 0925", "Other Credits")[2] == 1
    ok, _, n = db.remember_rule(a, "ACME PAY", "Monthly Income")                    # the longer rule keeps its line
    assert ok and n == 0
    assert db.remember_rule(a, "ACME PAY", "Other Credits")[0]                       # re-pointed, not duplicated
    assert db.get_user_rules(a) == {"Other Credits": ["ACME PAY", "ACME PAY 0925"]}

def test_rules_cannot_be_forgotten_by_another_user(users):
    a, b = users
    rule = db.list_user_rules(a)[0]
    assert db.delete_user_rule(b, rule["rule_id"]) == (False, "Rule not found.")
    assert db.delete_user_rule(a, rule["rule_id"]) == (True, "Forgotten.")
    assert len(db.list_user_rules(a)) == 1

def test_like_wildcards_in_a_pattern_are_literal(users):
    a, _ = users
    assert db.preview_rule(a, "AC%E PAY", "Monthly Income") == 0 and db.preview_rule(a, "ACM_ PAY", "Monthly Income") == 0

def test_consent_is_append_only_and_the_latest_answer_wins(users):
    a, b = users
    assert db.get_consent(a, "analytics") is None
    assert db.record_consent(a, "analytics", "v1", True)[0] and db.record_consent(a, "analytics", "v1", False)[0]
    got = db.get_consent(a, "analytics")
    assert got["granted"] is False and got["version"] == "v1" and got["decided_at"] is not None
    assert db.get_consent(b, "analytics") is None                       # one user's answer never applies to another
    conn = db.get_db_connection(); c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM consent_log WHERE user_id = %s", (a,)); assert c.fetchone()[0] == 2   # history kept
    conn.close()
    assert db.record_consent(a, "", "v1", True)[0] is False and db.record_consent(a, "analytics", "v" * 31, True)[0] is False

def _threads(c):
    c.execute("SHOW STATUS LIKE 'Threads_connected'"); return int(c.fetchone()[1])

def test_connections_come_from_one_pool_and_are_reused(users):
    a, _ = users
    probe = db.get_db_connection(); c = probe.cursor(); before = _threads(c)
    for _ in range(40):                       # each call borrows and returns a pooled connection
        db.get_user_documents(a); db.list_user_rules(a)
    assert _threads(c) <= before + 1          # not 80 new connections: at most one more pooled one
    probe.close()

def test_a_returned_connection_drops_uncommitted_work(users):
    a, _ = users
    conn = db.get_db_connection(); c = conn.cursor()
    c.execute("INSERT INTO user_rules (user_id, pattern, category) VALUES (%s, 'POOL ROLLBACK', 'Groceries')", (a,))
    conn.close()                              # never committed
    assert not any(r["pattern"] == "POOL ROLLBACK" for r in db.list_user_rules(a))

def test_lockout_lives_in_the_database(users):
    from security import is_locked, record_failure, reset_attempts, MAX_ATTEMPTS
    db.clear_failed_logins("lock_t"); db.clear_failed_logins("other_t")
    for _ in range(MAX_ATTEMPTS - 1): record_failure("lock_t")
    assert not is_locked("lock_t")
    record_failure("Lock_T ")                 # same username, other case and spacing
    assert is_locked("lock_t") and is_locked("LOCK_T") and not is_locked("other_t")
    conn = db.get_db_connection(); c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM login_attempts WHERE key_hash LIKE %s", ("%lock%",)); assert c.fetchone()[0] == 0  # hashed, not readable
    conn.close()
    reset_attempts("lock_t"); assert not is_locked("lock_t")

def test_old_failures_do_not_lock(users):
    from security import is_locked, MAX_ATTEMPTS
    db.clear_failed_logins("old_t")
    conn = db.get_db_connection(); c = conn.cursor()
    c.executemany("INSERT INTO login_attempts (key_hash, attempted_at) VALUES (%s, NOW() - INTERVAL 10 MINUTE)",
                  [(db._attempt_key("old_t"),)] * MAX_ATTEMPTS)
    conn.commit(); conn.close()
    assert not is_locked("old_t")             # outside the five-minute window

def test_sign_in_does_the_same_work_for_unknown_usernames(users, monkeypatch):
    import bcrypt
    checked = []
    real = bcrypt.checkpw
    monkeypatch.setattr(db.bcrypt, "checkpw", lambda pw, h: checked.append(h) or real(pw, h))
    assert db.login_user("no_such_user_t", "some-password") is None
    assert db.login_user("alice_t", "wrong-password") is None
    assert len(checked) == 2 and checked[0].startswith(b"$2")  # a real bcrypt check ran for the unknown name too

def test_registration_has_a_service_wide_ceiling(users):
    n = _sql("SELECT COUNT(*) FROM users WHERE created_at > NOW() - INTERVAL %s SECOND", db.REGISTRATION_WINDOW_S)[0][0]
    try:
        for i in range(db.REGISTRATION_LIMIT - n):
            assert db.register_user(f"ceiling_{i}_t", "ceiling-password")[0]
        assert db.register_user("one_too_many_t", "ceiling-password") == (False, db.REGISTRATION_BUSY)
    finally:  # age the test accounts, so they do not count against later tests
        _sql("UPDATE users SET created_at = NOW() - INTERVAL 1 DAY")
    assert db.register_user("after_window_t", "ceiling-password")[0]
