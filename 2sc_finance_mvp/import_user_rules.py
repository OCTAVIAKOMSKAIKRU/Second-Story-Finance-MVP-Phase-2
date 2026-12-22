"""
Moves the personal rules in config/user_rules.json into ONE user's rules in the database (Phase 3a).
The app no longer reads that file: rules are now stored per user, so they can never label someone else's lines.

    python import_user_rules.py --user <username>            # dry run: lists the rules and the lines they would relabel
    python import_user_rules.py --user <username> --apply    # stores them and relabels those lines, in one transaction

Only that user's rows are read or changed. Adds rules; never removes any. Lines a rule relabels are the same ones
the app's "Remember" button would relabel. Back up the database before running with --apply.
After a successful import you can delete config/user_rules.json.
"""
import argparse
import json
import os
import sys

from database.db_manager import (get_db_connection, init_db, missing_settings, settings_help, check_rule, _rule_targets)

RULES_FILE = os.getenv("SS_USER_RULES", os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", "user_rules.json"))

def _load(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except OSError:
        sys.exit(f"No rules file at {path}. Nothing to import.")
    except ValueError as e:
        sys.exit(f"{path} is not valid JSON: {e}")
    out, problems = [], []
    for cat, words in data.items():
        for w in words if isinstance(words, list) else []:
            p, problem = check_rule(w, cat)
            (problems.append(f"  skipped '{w}' -> {cat}: {problem}") if problem else out.append((p, cat)))
    return out, problems

def main(username, apply):
    if missing_settings():
        sys.exit(settings_help(missing_settings()))
    rules, problems = _load(RULES_FILE)
    if apply and not init_db():  # the schema must be current (alembic upgrade head) before rules are written
        sys.exit("The database schema is not up to date. From 2sc_finance_mvp run: alembic upgrade head")
    conn = get_db_connection()
    if conn is None:
        sys.exit("Could not connect. Check DB_HOST, DB_USER, DB_PASS, DB_NAME, DB_PORT.")
    cur = conn.cursor()
    try:
        cur.execute("SELECT user_id FROM users WHERE username = %s", (username,))
        row = cur.fetchone()
        if row is None:
            sys.exit(f"No user called '{username}'.")
        uid = row[0]
        cur.execute("SHOW TABLES LIKE 'user_rules'")
        if cur.fetchone() is None:  # dry run on a database the app has not opened since Phase 3a
            print("The user_rules table does not exist yet. --apply creates it (or start the app once).")
            print(f"{len(rules)} rules would be imported for '{username}':")
            for p, cat in rules: print(f"  {p} -> {cat}")
            print("\n".join(problems)); return
        total = 0
        print(f"{'Importing' if apply else 'Would import'} {len(rules)} rules for '{username}':")
        for p, cat in rules:
            if apply:
                cur.execute("INSERT INTO user_rules (user_id, pattern, category) VALUES (%s, %s, %s) "
                            "ON DUPLICATE KEY UPDATE category = VALUES(category)", (uid, p, cat))
            targets = _rule_targets(cur, uid, p, cat)
            if apply and targets:
                cur.executemany("UPDATE transactions SET category = %s WHERE id = %s AND user_id = %s",
                                [(new, tx_id, uid) for tx_id, new in targets])
            total += len(targets)
            print(f"  {p} -> {cat}: {len(targets)} saved lines {'relabelled' if apply else 'would be relabelled'}")
        if problems: print("\n".join(problems))
        if apply:
            conn.commit(); print(f"Done. {total} lines relabelled. You can now delete {RULES_FILE}.")
        else:
            conn.rollback(); print("Dry run: nothing changed. Run again with --apply to import.")
    except Exception:
        conn.rollback(); raise
    finally:
        conn.close()

if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--user", required=True); a.add_argument("--apply", action="store_true")
    args = a.parse_args(); main(args.user, args.apply)
