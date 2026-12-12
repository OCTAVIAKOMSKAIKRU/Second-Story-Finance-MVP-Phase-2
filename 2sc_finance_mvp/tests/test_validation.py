import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pandas as pd
from logic.validation import prepare_statement, apply_review, summarise, verify_running_balance, with_categories, candidate_matches, figures
from logic.categorize import categorize_transaction, SET_ASIDE

def mk(rows):
    return pd.DataFrame(rows, columns=["date", "description", "amount", "balance"])

def test_catches_the_round_thousand_pattern_from_the_real_sample():
    # printed 835.00 but parsed +165.00: balance logic holds, the description and direction do not
    d, rep = prepare_statement(mk([("2025-12-20", "BAL BROUGHT FORWARD", 0.0, 410.60),
                                   ("2025-12-20", "POS PURCHASE SETTLEMENT 835.00", 165.0, 575.60),
                                   ("2025-12-20", "DIGITAL TRANSF CR SETTLEMENT 2 000.00", 0.0, 575.60)]))
    assert d.loc[1, "check"] == "figure_mismatch" and d.loc[2, "check"] == "zero" and rep["needs_review"] == 2

def test_catches_a_decimal_shift_against_the_running_balance():
    d, _ = prepare_statement(mk([("2026-01-01", "OPENING", 0.0, 1000.0), ("2026-01-02", "CHECKERS", -1250.0, 875.0)]))
    assert d.loc[1, "check"] == "mismatch" and d.loc[1, "expected_amount"] == -125.0
    clean = apply_review(d)
    assert clean.loc[1, "amount"] == -125.0

def test_exact_duplicates_are_ignored_and_counted():
    _, rep = prepare_statement(mk([("2026-01-01", "A", -10.0, 90.0), ("2026-01-01", "A", -10.0, 90.0), ("2026-01-02", "B", -5.0, 85.0)]))
    assert rep["rows_read"] == 3 and rep["duplicates_ignored"] == 1

def test_internal_transfer_category_matches_the_excluded_set():
    # the original code returned 'Internal Transfers' (plural) but excluded 'Internal Transfer', double counting transfers
    assert categorize_transaction("DIGITAL TRANSFER TO SAVINGS OWN ACCOUNT", -1500) in SET_ASIDE
    assert categorize_transaction("TRANSFER FROM CHEQUE ACCOUNT", 1500) in SET_ASIDE

def test_transfers_cards_and_emergency_never_count_as_spending():
    df = mk([("2026-01-01", "OPENING", 0, 9000), ("2026-01-02", "SALARY ACME PAYROLL", 10000, 19000), ("2026-01-03", "TRANSFER TO SAVINGS OWN ACCOUNT", -2000, 17000),
             ("2026-01-04", "CREDIT CARD PAYMENT", -1500, 15500), ("2026-01-05", "EMERGENCY FUND TRANSFER", -500, 15000), ("2026-01-06", "CHECKERS", -1000, 14000)])
    d, _ = prepare_statement(df); d["Month"] = "January 2026"; s = summarise(apply_review(d).assign(Month="January 2026"))
    assert s["income"] == 10000 and s["spend"] == 1000 and s["net"] == 9000 and s["emergency"] == 500

def test_reversal_nets_against_the_original_debit():
    d = mk([("2026-02-01", "OPENING", 0, 5000), ("2026-02-02", "DEBIT ORDER GYM", -599, 4401), ("2026-02-03", "UNPAID DEBIT ORDER GYM", 599, 5000)])
    p, _ = prepare_statement(d); s = summarise(apply_review(p).assign(Month="x"))
    assert s["spend"] == 0

def test_database_rows_keep_user_edits_and_fix_legacy_names():
    df = pd.DataFrame(dict(description=["CHECKERS", "X", "Y"], amount=[-10.0, -5.0, -3.0], category=["Entertainment", "Uncategorized", "Internal Transfers"]))
    out = with_categories(df)
    assert out.loc[0, "category"] == "Entertainment" and out.loc[1, "category"] == "General Spending" and out.loc[2, "category"] == "Internal Transfer"

def test_receipt_candidates_match_by_exact_amount():
    df = pd.DataFrame(dict(id=[1, 2], amount=[-312.40, -99.0]))
    assert list(candidate_matches(df, 312.40)["id"]) == [1]

def test_space_thousands_and_comma_decimals():
    assert figures("SETTLEMENT 5 410.50 AND 1 000,78") == [5410.5, 1000.78]
