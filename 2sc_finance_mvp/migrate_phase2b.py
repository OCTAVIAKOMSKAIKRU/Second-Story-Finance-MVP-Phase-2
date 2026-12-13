"""
Brings a Phase 2 database up to the v3 ledger rules.

    python migrate_phase2b.py           # dry run: reports what would change, changes nothing
    python migrate_phase2b.py --apply   # applies the changes in one transaction

What it does:
  1. Adds the tx_hash and receipt_doc_id columns if they are missing (additive, no data removed).
  2. Replaces an old GLOBAL unique index named tx_hash with the per-user key (user_id, tx_hash).
  3. Fills tx_hash for older rows that have none, so re-uploading an old statement is recognised.
     Rows whose hash already exists for that user (true duplicates) are left untouched and listed by id.
Back up the database before running with --apply.
"""
import sys
from collections import defaultdict

import mysql.connector
from dotenv import load_dotenv

load_dotenv()
from database.db_manager import get_db_connection, missing_settings, settings_help  # noqa: E402
from database.ingest import tx_hash  # noqa: E402

def _columns(cur):
    cur.execute("SHOW COLUMNS FROM transactions")
    return {r[0] for r in cur.fetchall()}

def _indexes(cur):
    cur.execute("SHOW INDEX FROM transactions")
    return {r[2] for r in cur.fetchall()}

def main(apply):
    if missing_settings():
        sys.exit(settings_help(missing_settings()))
    conn = get_db_connection()
    if conn is None:
        sys.exit("Could not connect. Check DB_HOST, DB_USER, DB_PASS, DB_NAME, DB_PORT.")
    cur = conn.cursor()
    try:
        cols, idx = _columns(cur), _indexes(cur)
        plan = []
        if "tx_hash" not in cols: plan.append("ALTER TABLE transactions ADD COLUMN tx_hash VARCHAR(64) NULL")
        if "receipt_doc_id" not in cols: plan.append("ALTER TABLE transactions ADD COLUMN receipt_doc_id INT NULL")
        if "tx_hash" in idx: plan.append("ALTER TABLE transactions DROP INDEX tx_hash")
        for sql in plan:
            print(("apply: " if apply else "would run: ") + sql)
            if apply: cur.execute(sql)  # DDL commits implicitly in MySQL
        if "tx_hash" not in cols and not apply:
            print("tx_hash column missing: every existing row would be backfilled.")
            return

        cur.execute("SELECT id, user_id, date, description, amount, balance, tx_hash FROM transactions ORDER BY id")
        rows = cur.fetchall()
        taken = defaultdict(set)
        for _id, uid, *_rest, h in rows:
            if h: taken[uid].add(h)
        updates, duplicates = [], []
        for _id, uid, d, desc, amt, bal, h in rows:
            if h: continue
            new = tx_hash(d, desc, amt, bal)
            if new in taken[uid]: duplicates.append(_id); continue
            taken[uid].add(new); updates.append((new, _id))
        print(f"rows without tx_hash: {len(updates) + len(duplicates)}  ->  to fill: {len(updates)}, duplicates left untouched: {len(duplicates)}")
        if duplicates:
            print("duplicate row ids (same date, description, amount and balance as another row of that user):", duplicates[:50], "..." if len(duplicates) > 50 else "")
        if apply and updates:
            cur.executemany("UPDATE transactions SET tx_hash = %s WHERE id = %s AND tx_hash IS NULL", updates)
            conn.commit()
            print(f"filled {len(updates)} rows")

        if "uq_user_tx" not in _indexes(cur):
            if apply:
                try:
                    cur.execute("ALTER TABLE transactions ADD UNIQUE KEY uq_user_tx (user_id, tx_hash)"); print("added uq_user_tx")
                except mysql.connector.Error as e:
                    print("could not add uq_user_tx:", e)
            else:
                print("would add: UNIQUE KEY uq_user_tx (user_id, tx_hash)")
        if not apply: print("\nDry run only. Nothing was changed. Re-run with --apply after a backup.")
    except mysql.connector.Error as e:
        conn.rollback(); sys.exit(f"Migration stopped, data changes rolled back: {e}")
    finally:
        conn.close()

if __name__ == "__main__":
    main("--apply" in sys.argv)
