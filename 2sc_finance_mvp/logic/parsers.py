import io
import re

import pandas as pd
import pdfplumber

# One categoriser for the whole app. Personal references (landlord, account numbers, employer)
# are personal rules stored per user (the user_rules table), never in this file.
from logic.categorize import categorize_transaction  # noqa: F401  (re-exported for older imports)

OPENING_MARKERS = ("BALANCE BROUGHT FORWARD", "BAL BROUGHT FORWARD")
OPENING_LABEL = "BALANCE BROUGHT FORWARD"

def clean_amount_safe(val_str):
    """Correctly handles SA formats like '24 835,46' without multiplying by 100."""
    if not val_str or str(val_str).strip().lower() in ["none", "", "r0.00"]:
        return 0.0

    clean = str(val_str).replace("R", "").replace(" ", "").strip()
    clean = clean.replace("-", "")

    punctuations = [i for i, char in enumerate(clean) if char in [",", "."]]
    if punctuations:
        last_idx = punctuations[-1]
        whole = re.sub(r"[,.]", "", clean[:last_idx])
        decimal = clean[last_idx+1:]
        clean = f"{whole}.{decimal}"

    try:
        return float(clean)
    except ValueError:
        return 0.0

DATE_PATTERN = re.compile(r"^(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})")
# An "R" is only a currency sign when it does not end a word: "SPAR 1 250.00" must keep its R.
MONEY_PATTERN = re.compile(r'((?<![A-Za-z])-?R?\s?\d{1,3}(?:[ ,.]\d{3})*[.,]\d{2}-?)')
CARD_NO = re.compile(r"CARD NO\.?\s?\d{4}", re.IGNORECASE)

def _to_date(s):
    try:
        return (pd.to_datetime(s) if '-' in s else pd.to_datetime(s, dayfirst=True)).date()
    except (ValueError, TypeError):
        return None

def _signed_balance(s):
    v = clean_amount_safe(s)
    return -v if s.strip().endswith("-") or s.strip().startswith("-") else v  # overdrawn balance

def parse_statement_text(text):
    """
    Turns extracted statement text into transactions.
    The opening balance ("Balance Brought Forward") becomes a first row with amount 0, so the running-balance
    check can verify the first real transaction too. validation.apply_review leaves that marker row out of the ledger.
    Sign: when the balance moved by exactly the printed amount, the bank's own balance decides the direction.
    Otherwise the sign is a keyword guess, and validation.verify_running_balance flags the line for the user.
    """
    txns, opening, current_date, prev_bal = [], None, None, None
    for line in text.split('\n'):
        # Card numbers go first: "CARD NO. 1234 312.40" would otherwise read as one amount, 1 234 312.40
        line = " ".join(CARD_NO.sub(" ", line).split())
        if not line or "Transaction Description" in line:
            continue
        upper = line.upper()
        date_match = DATE_PATTERN.search(line)
        if date_match:
            current_date = date_match.group(1)
        found = list(MONEY_PATTERN.finditer(line))
        amounts = [m.group(1) for m in found]

        if any(m in upper for m in OPENING_MARKERS):
            if amounts and opening is None:
                opening = (_to_date(current_date) if current_date else None, _signed_balance(amounts[-1]))
                prev_bal = opening[1]
            continue

        # We need a date AND at least two money figures to define a transaction
        if not (current_date and len(amounts) >= 2):
            continue
        amt_str, bal_str = amounts[-2], amounts[-1]
        raw_amt, raw_bal = clean_amount_safe(amt_str), _signed_balance(bal_str)

        # Only the trailing amount and balance are removed: figures inside the description
        # (e.g. "POS PURCHASE ... 835.00") stay, because the checks compare against them.
        desc = line[:found[-2].start()]
        if date_match:
            desc = desc.replace(current_date, "", 1)
        desc = " ".join(desc.split()).strip().upper()

        if prev_bal is not None and abs(abs(raw_bal - prev_bal) - raw_amt) <= 0.01:
            final_amt = round(raw_bal - prev_bal, 2)
        else:
            is_neg = "-" in amt_str
            is_cr = any(x in f" {desc} " for x in [" CR ", "CREDIT", "FROM "])
            final_amt = -abs(raw_amt) if (is_neg or not is_cr) else abs(raw_amt)
        prev_bal = raw_bal

        clean_dt = _to_date(current_date)
        if clean_dt is None:
            continue
        txns.append({"date": clean_dt, "description": desc, "amount": final_amt, "balance": raw_bal,
                     "category": categorize_transaction(desc, final_amt)})

    txns.sort(key=lambda x: x['date'])  # stable: keeps statement order within a day
    if txns and opening is not None:
        txns.insert(0, {"date": opening[0] or txns[0]["date"], "description": OPENING_LABEL, "amount": 0.0,
                        "balance": opening[1], "category": "Opening Balance"})
    return txns

def parse_absa_robust(file_bytes):
    """Text-based parsing of an ABSA PDF statement."""
    with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
        text = "\n".join(page.extract_text() or "" for page in pdf.pages)
    return parse_statement_text(text)


# Why a file gave no lines, and what the person can do next. No dead ends: each says the next step.
STATEMENT_PROBLEMS = {
    "not_pdf": "This file is not a PDF. Download your statement from ABSA online banking or the ABSA app as a PDF, "
               "then upload that file.",
    "locked": "This PDF is password-protected, so it cannot be read. Open it with its password, save a copy without "
              "one (for example Print, then Save as PDF), and upload that copy.",
    "damaged": "This PDF could not be opened. It may be damaged or only partly downloaded. Download it again and retry.",
    "no_text": "This PDF has no text in it: it looks like a scan or a photo. Download the statement from ABSA online "
               "banking or the ABSA app instead, which gives a PDF with text.",
    "not_absa": "No ABSA statement lines were found in this PDF. Only ABSA PDF statements can be read for now: "
                "check that this is an ABSA account statement, not another bank's or a different document.",
}


def read_statement_pdf(file_bytes):
    """(rows, None) when lines were read, else ([], problem) with a key of STATEMENT_PROBLEMS. Never raises for a bad
    file: a locked, damaged or scanned PDF is a message for the person, not a crash."""
    if not file_bytes.startswith(b"%PDF"):
        return [], "not_pdf"
    try:
        with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
            text = "\n".join(page.extract_text() or "" for page in pdf.pages)
    except Exception as e:  # pdfplumber wraps pdfminer's errors; the original is its first argument
        inner = e.args[0] if e.args else e
        return [], "locked" if "Password" in type(inner).__name__ or "Encrypt" in type(inner).__name__ else "damaged"
    if not text.strip():
        return [], "no_text"
    rows = parse_statement_text(text)
    return (rows, None) if rows else ([], "not_absa")

_RECEIPT_AMOUNT = re.compile(r"(\d{1,3}(?:[ ,]\d{3})*[.,]\d{2}|\d+[.,]\d{2})")

def receipt_total(text):
    """Prefers the amount on the last TOTAL line (not SUBTOTAL); falls back to the largest amount on the slip."""
    def num(m):
        return clean_amount_safe(m)
    totals = [l for l in text.splitlines() if re.search(r"\bTOTAL\b", l, re.IGNORECASE) and not re.search(r"SUB\s*-?\s*TOTAL", l, re.IGNORECASE)]
    for line in reversed(totals):
        found = _RECEIPT_AMOUNT.findall(line)
        if found:
            return num(found[-1])
    found = [num(m) for m in _RECEIPT_AMOUNT.findall(text)]
    return max(found) if found else 0.0

def parse_receipt_ocr(image_bytes):
    """Reads a receipt photo. Raises ValueError for unreadable images; the OCR libraries are only needed here."""
    import cv2
    import numpy as np
    import pytesseract
    img = cv2.imdecode(np.frombuffer(image_bytes, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("This file could not be opened as an image.")
    text = pytesseract.image_to_string(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
    return {"text": text, "amount": receipt_total(text)}
