from sqlalchemy import text
from database.engine import get_engine

def match_receipt(user_id, tx_id, file_name, display_name, file_hash):
    """
    Records a receipt and links it to one of the user's own, still unmatched, debit payments, in one transaction.
    Returns (ok, message).
    """
    with get_engine().begin() as c:
        tx = c.execute(text("SELECT amount, receipt_matched FROM transactions WHERE id = :t AND user_id = :u FOR UPDATE"),
                       dict(t=tx_id, u=user_id)).first()
        if tx is None:
            return False, "That payment is not in your ledger."
        if tx.receipt_matched:
            return False, "That payment already has a receipt."
        if float(tx.amount) >= 0:
            return False, "Receipts can only be matched to payments out of your account."
        if c.execute(text("SELECT 1 FROM documents WHERE user_id = :u AND file_hash = :h"), dict(u=user_id, h=file_hash)).first():
            return False, "This receipt image is already in your Vault."
        doc_id = c.execute(text("INSERT INTO documents (user_id, file_name, display_name, file_hash, file_type) "
                                "VALUES (:u, :fn, :dn, :h, 'receipt')"),
                           dict(u=user_id, fn=file_name[:255], dn=display_name[:255], h=file_hash)).lastrowid
        c.execute(text("UPDATE transactions SET receipt_matched = TRUE, receipt_doc_id = :d WHERE id = :t AND user_id = :u"),
                  dict(d=doc_id, t=tx_id, u=user_id))
    return True, "Matched."
