"""One source of truth for categories. No personal identifiers live in this file.
Each user's own recurring references (employer, landlord, card account) are personal rules, stored per user in the
user_rules table and passed in as `rules`. config/user_rules.json (git-ignored) is only read when no rules are passed,
for scripts and tests; the app never reads it, so one person's rules can never label another person's lines."""
import json, os, re
SET_ASIDE = {"Internal Transfer", "Credit Card Payment", "Payment Reversal", "Emergency Fund"}
INCOME_CATS = {"Monthly Income", "Other Credits"}
REVERSAL = "Payment Reversal"
REVERSAL_WORDS = ["UNPAID", "UNSUCCESSFUL", "REVERSAL", "RETURNED"]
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
    """Long keywords match anywhere (SPAR also matches SUPERSPAR). Keywords of 3 characters or fewer
    (BP, KFC, MTN) must stand alone, so they cannot fire inside an unrelated word."""
    for w in words:
        if len(w) <= 3:
            if re.search(r"(?<![A-Z0-9])" + re.escape(w) + r"(?![A-Z0-9])", desc): return True
        elif w in desc:
            return True
    return False

# Public South African merchants and payees, by category. Debits only; checked in this order.
# Personal references (employer, landlord, account numbers) never go here: use config/user_rules.json.
GROCERIES = ["CHECKERS", "PICK N PAY", "PNP", "SPAR", "WOOLWORTHS", "SHOPRITE", "USAVE", "BOXER", "FOOD LOVER",
             "FRUIT & VEG", "MAKRO", "OK FOODS", "OK MINI", "CHOPPIES", "SIXTY60", "BUTCHERY", "BAKERY"]
ENTERTAINMENT = ["NETFLIX", "SHOWMAX", "SPOTIFY", "DSTV", "YOUTUBE", "DISNEY", "APPLE.COM", "PLAYSTATION", "XBOX", "STEAMGAMES",
                 "RESTAURANT", "UBER EATS", "MR D", "CINEMA", "NU METRO", "STER KINEKOR", "LIQUOR", "TOPS AT SPAR", "BOTTLE STORE",
                 "KFC", "MCD", "MCDONALDS", "BURGER KING", "NANDOS", "STEERS", "DEBONAIRS", "ROMANS PIZZA", "WIMPY", "SPUR",
                 "OCEAN BASKET", "FISHAWAYS", "CHICKEN LICKEN", "STARBUCKS", "VIDA E", "MUGG", "BOOTLEGGER", "COFFEE"]
TRANSPORT = ["UBER", "BOLT", "SASOL", "ENGEN", "SHELL", "BP", "TOTALENERGIES", "TOTAL GARAGE", "CALTEX", "ASTRON", "GAUTRAIN", "FLYSAFAIR",
             "LIFT AIR", "AIRLINK", "SAFAIR", "PUTCO", "TOLL", "SANRAL", "PARKING", "TAXI", "INDRIVER"]
HEALTH = ["CLICKS", "DISCHEM", "DIS-CHEM", "PHARMACY", "MEDICAL", "MEDIRITE", "HOSPITAL", "NETCARE", "LIFE HEALTH",
          "DOCTOR", "DENTAL", "DISCOVERY", "MOMENTUM", "BONITAS", "INSURANCE", "ASSURANCE", "INSTNTLIFE", "LIFE COVER",
          "OLD MUTUAL", "SANLAM", "LIBERTY", "OUTSURANCE", "KING PRICE", "MIWAY", "HOLLARD", "FUNERAL"]
BANK_FEES = ["FEE", "CHARGES", "SMS NOTIFY", "NOTIFIC", "ADMIN CHARGE", "DEBIT INTEREST", "SERVICE CHARGE"]

def rule_label(description, amount, pattern, category):
    """The label a personal rule gives this line, or None when it does not apply.
    Income rules only label money in; card rules label payments, and money back from the card is a transfer;
    every other category only labels money out. A failed debit order coming back stays a reversal."""
    d = str(description).upper(); credit = amount > 0
    if credit and _has(d, REVERSAL_WORDS): return None
    if not _has(d, [normalise_pattern(pattern)]): return None
    if category in INCOME_CATS: return category if credit else None
    if category == "Credit Card Payment": return "Internal Transfer" if credit else category
    return None if credit else category

def winning_rule(description, amount, rules):
    """(pattern, label) of the personal rule that labels this line, or None. The longest pattern wins,
    so a specific rule beats a general one; ties go to the alphabetically first pattern, so the result is stable."""
    for word, cat in sorted(((w, c) for c, ws in rules.items() for w in ws), key=lambda x: (-len(x[0]), x[0])):
        hit = rule_label(description, amount, word, cat)
        if hit: return word, hit
    return None

def rule_can_apply(category, amount):
    """Whether a rule for this category can ever label a line going this way (money in or out)."""
    return category in ALL_CATEGORIES and (category == "Credit Card Payment" or (category in INCOME_CATS) == (amount > 0))

def normalise_pattern(p):
    return " ".join(str(p or "").upper().split())

def suggest_pattern(description):
    """The stable part of a description to remember: the leading words, stopping at the first word with a digit
    (references and dates change every month). 'ACME CREDIT JHB 4471 CI' gives 'ACME CREDIT JHB'."""
    out = []
    for w in normalise_pattern(description).split():
        if any(ch.isdigit() for ch in w): break
        if len(" ".join(out + [w])) > 40: break
        out.append(w)
    return " ".join(out)

def categorize_transaction(description, amount, rules=None):
    """rules: {category: [patterns]} for the signed-in user. None reads config/user_rules.json (scripts and tests only)."""
    d = str(description).upper(); credit = amount > 0
    # A failed debit order coming back is a reversal whatever else the line says.
    if credit and _has(d, REVERSAL_WORDS): return REVERSAL
    # Personal rules respect the direction of the money, as the Phase 2 rules did (see rule_label).
    hit = winning_rule(d, amount, _user_rules() if rules is None else rules)
    if hit: return hit[1]
    if not credit and _has(d, ["RENT"]): return "Rent & Accommodation"
    if not credit and "SARS" in d: return "Tax & Government"
    if _has(d, ["CREDIT CARD", "CARD PAYMENT", "DC INTERNAL"]):
        return "Internal Transfer" if credit else "Credit Card Payment"
    if _has(d, ["TRANSFER TO", "TRANSFER FROM", "OWN ACCOUNT", "SAVINGS"]): return "Internal Transfer"
    if "EMERGENCY" in d: return "Internal Transfer" if credit else "Emergency Fund"
    if credit: return "Monthly Income" if _has(d, ["SALARY", "PAYROLL", "WAGES", "INCOME"]) else "Other Credits"
    if _has(d, GROCERIES): return "Groceries & Essentials"
    if _has(d, ENTERTAINMENT): return "Entertainment"
    if _has(d, TRANSPORT): return "Transport & Travel"
    if _has(d, HEALTH): return "Health & Insurance"
    if _has(d, BANK_FEES): return "Bank Fees"
    return "General Spending"
