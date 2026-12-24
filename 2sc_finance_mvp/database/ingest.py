import hashlib
import re
import pandas as pd
from sqlalchemy import text, bindparam
from database.engine import get_engine

def describe_failure(e):
    """A save failure, safe to log: the error type, the database's error code and its message with every quoted
    value masked. Never str(e): SQLAlchemy's text carries the SQL parameters, i.e. the user's statement lines."""
    orig = getattr(e, "orig", None)
    if orig is None:
        return type(e).__name__
    msg = re.sub(r"(?<!column )(?<!key )'[^']*'", "'?'", str(getattr(orig, "msg", "") or ""))[:200]
    return f"{type(orig).__name__} errno={getattr(orig, 'errno', None)} sqlstate={getattr(orig, 'sqlstate', None)}: {msg}"


def tx_hash(date, description, amount, balance):
    # The date is normalised to a Timestamp so rows read back from the database (datetime.date)
    # hash exactly like rows from the parser (Timestamp). The format is unchanged from v3.
    return hashlib.sha256(f"{pd.Timestamp(date)}{str(description).strip().upper()}{float(amount):.2f}{float(balance):.2f}".encode()).hexdigest()

def save_statement(user_id, file_name, display_name, file_hash, df, replaces=None):
    """
    Stores the document record and its reviewed transactions in ONE database transaction,
    so a failure never leaves an empty document behind that blocks a re-upload.
    Lines already in the user's ledger (for example from an overlapping statement) are skipped and counted.
    replaces: one of the user's statements to remove in the same transaction (its lines, its receipt links, its
    record), so a fresh read replaces it or nothing changes at all.
    Returns dict(doc_id, inserted, already_in_ledger).
    """
    rows, seen = [], set()
    for _, r in df.iterrows():
        h = tx_hash(r["date"], r["description"], r["amount"], r["balance"])
        if h in seen:
            continue
        seen.add(h)
        rows.append(dict(uid=user_id, dt=pd.Timestamp(r["date"]).date(), desc=r["description"], amt=round(float(r["amount"]), 2),
                         bal=round(float(r["balance"]), 2), cat=r.get("category", "Uncategorized"), hsh=h))
    with get_engine().begin() as c:
        if replaces is not None:
            p = dict(d=replaces, u=user_id)
            c.execute(text("UPDATE transactions SET receipt_matched = FALSE, receipt_doc_id = NULL "
                           "WHERE receipt_doc_id = :d AND user_id = :u"), p)
            c.execute(text("DELETE FROM transactions WHERE doc_id = :d AND user_id = :u"), p)
            if c.execute(text("DELETE FROM documents WHERE doc_id = :d AND user_id = :u AND file_type = 'statement'"), p).rowcount != 1:
                raise LookupError("statement to replace not found")
        doc_id = c.execute(text("INSERT INTO documents (user_id, file_name, display_name, file_hash, file_type) "
                                "VALUES (:uid, :fn, :dn, :fh, 'statement')"),
                           dict(uid=user_id, fn=file_name[:255], dn=display_name[:255], fh=file_hash)).lastrowid
        existing = set()
        if rows:
            q = text("SELECT tx_hash FROM transactions WHERE user_id = :uid AND tx_hash IN :h").bindparams(bindparam("h", expanding=True))
            hashes = [r["hsh"] for r in rows]
            for i in range(0, len(hashes), 500):
                existing.update(x[0] for x in c.execute(q, dict(uid=user_id, h=hashes[i:i + 500])))
        new = [dict(r, did=doc_id) for r in rows if r["hsh"] not in existing]
        if new:
            c.execute(text("INSERT INTO transactions (user_id, doc_id, date, description, amount, balance, category, tx_hash) "
                           "VALUES (:uid, :did, :dt, :desc, :amt, :bal, :cat, :hsh)"), new)
    return dict(doc_id=doc_id, inserted=len(new), already_in_ledger=len(rows) - len(new))
