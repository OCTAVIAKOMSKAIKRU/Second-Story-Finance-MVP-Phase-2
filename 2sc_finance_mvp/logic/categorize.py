"""One source of truth for categories. No personal identifiers live in this file.
Your own recurring references (landlord, account numbers, employer) go in config/user_rules.json,
which is git-ignored. See config/user_rules.example.json."""

import json, os

SET_ASIDE = {"Internal Transfer", "Credit Card Payment", "Payment Reversal", "Emergency Fund"}
INCOME_CATS = {"Monthly Income", "Other Credits"}
REVERSAL = "Payment Reversal"
SPEND_CATS = ["Rent & Accommodation", "Tax & Government", "Groceries & Essentials", "Transport & Travel",
              "Health & Insurance", "Entertainment", "Bank Fees", "General Spending"]
ALL_CATEGORIES = SPEND_CATS + ["Monthly Income", "Other Credits", "Internal Transfer", "Credit Card Payment",
                               "Payment Reversal", "Emergency Fund"]
_LEGACY = {"Internal Transfers": "Internal Transfer", "Transfers": "Internal Transfer", "Savings Transfer": "Emergency Fund"}
UNSET = {"", "Uncategorized", "Financial/Admin", None}
_user = None

def canonical(cat):
    return _LEGACY.get(cat, cat)

def _user_rules():
    global _user
    if _user is None:
        p = os.getenv("SS_USER_RULES", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "user_rules.json"))
        try:
            with open(p, encoding="utf-8") as f:
                _user = {k: [x.upper() for x in v] for k, v in json.load(f).items() if k in ALL_CATEGORIES}
        except (OSError, ValueError):
            _user = {}
    return _user

def _has(desc, words):
    return any(w in desc for w in words)

def categorize_transaction(description, amount):
    d = str(description).upper(); credit = amount > 0
    for cat, words in _user_rules().items():
        if _has(d, words):
            return cat
    if not credit and _has(d, ["RENT"]): return "Rent & Accommodation"
    if not credit and "SARS" in d: return "Tax & Government"
    if _has(d, ["CREDIT CARD", "CARD PAYMENT", "DC INTERNAL"]):
        return "Internal Transfer" if credit else "Credit Card Payment"
    if credit and _has(d, ["UNPAID", "UNSUCCESSFUL", "REVERSAL", "RETURNED"]): return REVERSAL
    if _has(d, ["TRANSFER TO", "TRANSFER FROM", "OWN ACCOUNT", "SAVINGS"]): return "Internal Transfer"
    if "EMERGENCY" in d: return "Internal Transfer" if credit else "Emergency Fund"
    if credit: return "Monthly Income" if _has(d, ["SALARY", "PAYROLL", "WAGES", "INCOME"]) else "Other Credits"
    if _has(d, ["CHECKERS", "PICK N PAY", "PNP", "SPAR", "WOOLWORTHS", "SHOPRITE"]): return "Groceries & Essentials"
    if _has(d, ["NETFLIX", "SHOWMAX", "SPOTIFY", "RESTAURANT", "UBER EATS", "MR D", "CINEMA", "LIQUOR"]): return "Entertainment"
    if _has(d, ["UBER", "BOLT", "SASOL", "ENGEN", "SHELL", "GAUTRAIN"]): return "Transport & Travel"
    if _has(d, ["CLICKS", "DISCHEM", "PHARMACY", "MEDICAL", "DISCOVERY", "INSURANCE"]): return "Health & Insurance"
    if _has(d, ["FEE", "CHARGES", "SMS NOTIFY"]): return "Bank Fees"
    return "General Spending"
