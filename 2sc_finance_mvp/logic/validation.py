"""Data integrity: every line is checked against the running balance before it can reach the ledger."""
import re
import pandas as pd
from logic.categorize import categorize_transaction, canonical, suggest_pattern, _has, SET_ASIDE, REVERSAL, UNSET, ALL_CATEGORIES

TOL = 0.01
_FIG = re.compile(r"\d{1,3}(?: \d{3})+[.,]\d{2}|\d+[.,]\d{2}")
_DIR = re.compile(r"^(POS PURCHASE|PURCHASE|POS CASH WDL|CASH WDL|TRANSACTION FEE|FEE)")
OPENING_MARKERS = {"BALANCE BROUGHT FORWARD", "BAL BROUGHT FORWARD"}  # balance markers, not transactions
USE_BAL, LEAVE_OUT, KEEP = "Use balance difference", "Leave out", "Keep as read"
ACTIONS = [USE_BAL, LEAVE_OUT, KEEP]

def figures(text):
    out = []
    for m in _FIG.findall(str(text)):
        parts = re.split(r"[.,]", m.replace(" ", ""))
        out.append(float("".join(parts[:-1]) + "." + parts[-1]))
    return out

def verify_running_balance(df, tol=TOL):
    d = df.copy().reset_index(drop=True)
    d["expected_amount"] = d["balance"].astype(float).diff().round(2)
    checks, issues = [], []
    for i, r in d.iterrows():
        a, b, e = round(float(r["amount"]), 2), round(float(r["balance"]), 2), r["expected_amount"]
        figs, desc = figures(r["description"]), str(r["description"]).upper()
        c, t = "ok", ""
        if i == 0: c = "opening"
        elif abs(e - a) > tol: c, t = "mismatch", f"Balance moved by R{e:,.2f} but the amount reads R{a:,.2f}"
        elif a != 0 and abs(a) == abs(b): c, t = "balance_as_amount", "The amount equals the balance, so the balance was probably read as the amount"
        elif a == 0 and figs and max(figs) > 0: c, t = "zero", f"Amount is R0.00 but the description shows R{max(figs):,.2f}"
        elif figs and a != 0 and not any(abs(abs(a) - f) <= tol for f in figs): c, t = "figure_mismatch", f"Amount R{abs(a):,.2f} differs from the figure in the description (R{figs[-1]:,.2f})"
        elif a > 0 and _DIR.match(desc): c, t = "direction", "A purchase or fee should lower the balance, but this line raises it"
        checks.append(c); issues.append(t)
    d["check"], d["issue"] = checks, issues
    d["flagged"] = ~d["check"].isin(["ok", "opening"])
    return d

def default_action(check):
    return USE_BAL if check == "mismatch" else (LEAVE_OUT if check not in ("ok", "opening") else "")

def prepare_statement(raw, rules=None):
    d = raw[["date", "description", "amount", "balance"]].copy()
    d["date"] = pd.to_datetime(d["date"]); d["amount"] = d["amount"].astype(float).round(2); d["balance"] = d["balance"].astype(float).round(2)
    n = len(d)
    d = d.drop_duplicates(subset=["date", "description", "amount", "balance"]).reset_index(drop=True)
    d = verify_running_balance(d)
    # Notices with no money (SMS-count lines, "unsuccessful" notices): drop them only when the running balance
    # confirms nothing moved. A zero line that shows a figure is flagged instead, so a misread still reaches the user.
    info = (d["amount"] == 0) & (d["check"] == "ok")
    d = d[~info].reset_index(drop=True)
    d["category"] = [categorize_transaction(x, y, rules) for x, y in zip(d["description"], d["amount"])]
    d["action"] = d["check"].map(default_action)
    rep = dict(rows_read=n, info_skipped=int(info.sum()), duplicates_ignored=n - len(d) - int(info.sum()), verified=int((d["check"] == "ok").sum()), opening=int((d["check"] == "opening").sum()),
               needs_review=int(d["flagged"].sum()), set_aside=int(d["category"].isin(SET_ASIDE).sum()))
    return d, rep

def apply_review(d, actions=None, categories=None, rules=None):
    """actions: {row_index: action}. Defaults come from default_action. Nothing is dropped silently.
    categories: {row_index: category} chosen by the user during review; unknown categories are ignored.
    The opening-balance marker row (amount 0) is only there to verify the first line, so it is not stored."""
    d = d.copy(); actions = actions or {}; keep = []
    for i, r in d.iterrows():
        if str(r["description"]).strip().upper() in OPENING_MARKERS and float(r["amount"]) == 0:
            keep.append(False); continue
        act = actions.get(i, r.get("action", "")) if r["flagged"] else ""
        if act == LEAVE_OUT: keep.append(False); continue
        if act == USE_BAL and pd.notna(r["expected_amount"]): d.at[i, "amount"] = r["expected_amount"]
        keep.append(True)
    d = d[keep].copy()
    d["category"] = [categorize_transaction(x, y, rules) for x, y in zip(d["description"], d["amount"])]
    for i, c in (categories or {}).items():
        if i in d.index and c in ALL_CATEGORIES:
            d.at[i, "category"] = c
    return d[["date", "description", "amount", "balance", "category"]].reset_index(drop=True)

def with_categories(df, rules=None):
    """For rows read back from the database: keep the user's edits, only fill the blanks."""
    d = df.copy(); d["category"] = d["category"].map(canonical)
    blank = d["category"].isin(UNSET) | d["category"].isna()
    d.loc[blank, "category"] = [categorize_transaction(x, y, rules) for x, y in zip(d.loc[blank, "description"], d.loc[blank, "amount"].astype(float))]
    return d

def summarise(df, month=None):
    d = df if month is None else df[df["Month"] == month]
    amt = d["amount"].astype(float); cat = d["category"]
    # Only 'Monthly Income' counts as income. Other credits (refunds, money from people) are shown separately
    # until the user confirms them as income in Reconcile: a credit is not proof of income.
    income = amt[(amt > 0) & (cat == "Monthly Income")].sum()
    other_credits = amt[(amt > 0) & (cat == "Other Credits")].sum()
    debits = -amt[(amt < 0) & ~cat.isin(SET_ASIDE)].sum()
    reversals = amt[(amt > 0) & (cat == REVERSAL)].sum()
    spend = max(0.0, debits - reversals)
    set_aside = {c: float(abs(amt[cat == c].sum())) for c in SET_ASIDE if c != REVERSAL and (cat == c).any()}
    return dict(income=round(float(income), 2), spend=round(float(spend), 2), net=round(float(income - spend), 2),
                rate=round(float((income - spend) / income * 100), 1) if income > 0 else 0.0,
                set_aside=set_aside, other_credits=round(float(other_credits), 2), emergency=round(set_aside.get("Emergency Fund", 0.0), 2))

def ledger_frame(rows, rules=None):
    """The user's stored transactions (rows from get_user_transactions) as the ledger every view reads: typed, without
    repeated lines, blanks categorised with the user's rules, oldest first. Empty DataFrame when there are none."""
    if not rows: return pd.DataFrame()
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"]); df["amount"] = df["amount"].astype(float); df["balance"] = df["balance"].astype(float)
    df = with_categories(df.drop_duplicates(subset=["date", "description", "amount", "balance"]), rules)
    if "receipt_matched" not in df: df["receipt_matched"] = 0
    return df.sort_values("date")

def period_summary(d):
    """Every Reflect figure for one period of the ledger (all months, or one month)."""
    s = summarise(d)
    by_cat, returned = spend_by_category(d)
    cat, amt = d["category"], d["amount"].astype(float)
    return dict(income=s["income"], spend=s["spend"], net=s["net"], rate=s["rate"], other_credits=s["other_credits"], emergency=s["emergency"],
                set_aside=s["set_aside"], by_cat=by_cat, returned=returned,
                rent=round(float(-amt[(cat == "Rent & Accommodation") & (amt < 0)].sum()), 2),
                card=round(float(-amt[(cat == "Credit Card Payment") & (amt < 0)].sum()), 2),
                receipts=int((d.get("receipt_matched", pd.Series(0, index=d.index)).fillna(0).astype(int) == 1).sum()))

def spend_by_category(df):
    """Real spending per category (debits that are not set aside), plus what came back as reversals.
    sum(by_cat) - returned == summarise(df)['spend'] whenever spending is positive."""
    amt = df["amount"].astype(float); cat = df["category"]
    debits = df[(amt < 0) & ~cat.isin(SET_ASIDE)]
    by_cat = {str(k): round(float(-v), 2) for k, v in debits.groupby("category")["amount"].sum().items() if v}
    returned = round(float(amt[(amt > 0) & (cat == REVERSAL)].sum()), 2)
    return by_cat, returned

def candidate_matches(df, receipt_amount, tol=TOL):
    d = df[df["amount"].astype(float) < 0]
    if "receipt_matched" in d:
        d = d[d["receipt_matched"].fillna(0).astype(int) == 0]
    return d[(d["amount"].astype(float).abs() - float(receipt_amount)).abs() <= tol]

def income_candidate(df, rules=None):
    """When no line counts as income yet, the credit most likely to be the salary, so the app can ask once.
    Credits already covered by a personal rule are never suggested again (answering 'not income' stores a rule too).
    Prefers a payer seen in more months, then the larger amount. Returns None when there is nothing to ask."""
    if df.empty: return None
    amt = df["amount"].astype(float)
    if ((amt > 0) & (df["category"] == "Monthly Income")).any(): return None
    known = [w for ws in (rules or {}).values() for w in ws]
    c = df[(amt > 0) & (df["category"] == "Other Credits")].copy()
    c = c[[not _has(str(x).upper(), known) for x in c["description"]]] if known else c
    c["pattern"] = c["description"].map(suggest_pattern)
    c = c[c["pattern"].str.len() >= 4]
    if c.empty: return None
    g = c.groupby("pattern").agg(months=("date", lambda s: pd.to_datetime(s).dt.strftime("%Y-%m").nunique()),
                                 amount=("amount", "max"), lines=("amount", "size"), example=("description", "first"))
    top = g.sort_values(["months", "amount"], ascending=False).iloc[0]
    return dict(pattern=str(top.name), example=str(top["example"]), amount=round(float(top["amount"]), 2),
                months=int(top["months"]), lines=int(top["lines"]))
