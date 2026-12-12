"""Backend logic that needs no database: statement text parsing, receipt totals, income rule, receipt candidates. Synthetic data only."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pandas as pd
import pytest
pytest.importorskip("pdfplumber")
from logic.parsers import parse_statement_text, receipt_total, clean_amount_safe
from logic.validation import prepare_statement, apply_review, summarise, candidate_matches

STATEMENT = """Transaction Description Amount Balance
01/08/2026 Bal Brought Forward 2 400.00
01/08/2026 SALARY ACME PAYROLL CREDIT 32 500.00 34 900.00
02/08/2026 RENT PAYMENT 8 200.00 26 700.00
03/08/2026 CHECKERS HYPER CARD NO. 1234 312.40 26 387.60
"""

def test_opening_balance_lets_the_first_real_line_be_verified():
    rows = parse_statement_text(STATEMENT)
    assert rows[0]["description"] == "BALANCE BROUGHT FORWARD" and rows[0]["amount"] == 0 and rows[0]["balance"] == 2400.0
    d, rep = prepare_statement(pd.DataFrame(rows))
    assert rep["verified"] == 3 and rep["needs_review"] == 0       # salary, rent, groceries all agree with the balance
    assert rows[1]["amount"] == 32500.0 and rows[2]["amount"] == -8200.0 and rows[3]["amount"] == -312.40
    assert "CARD NO" not in rows[3]["description"]

def test_opening_marker_is_not_stored_as_a_transaction():
    clean = apply_review(prepare_statement(pd.DataFrame(parse_statement_text(STATEMENT)))[0])
    assert len(clean) == 3 and "BALANCE BROUGHT FORWARD" not in set(clean["description"])

def test_statement_without_opening_line_still_parses():
    rows = parse_statement_text("\n".join(STATEMENT.splitlines()[2:]))
    assert len(rows) == 3 and rows[0]["description"].startswith("SALARY")

def test_descriptions_ending_in_r_keep_their_r():
    rows = parse_statement_text("06/08/2026 SPAR 1 250.00 25 012.60\n07/08/2026 CHECKERS HYPER R312.40 24 700.20")
    assert [r["description"] for r in rows] == ["SPAR", "CHECKERS HYPER"]
    assert [r["amount"] for r in rows] == [-1250.0, -312.40] and rows[0]["category"] == "Groceries & Essentials"

def test_balance_movement_decides_the_sign_when_it_matches():
    text = "01/08/2026 Bal Brought Forward 2 400.00\n01/08/2026 SALARY ACME PAYROLL 32 500.00 34 900.00\n" \
           "02/08/2026 UNPAID DEBIT ORDER GYM 599.00 35 499.00\n03/08/2026 CHECKERS SIXTY60 1 250.00 35 374.00"
    rows = parse_statement_text(text)
    assert [r["amount"] for r in rows[1:]] == [32500.0, 599.0, -1250.0]   # last: balance says -125, so the guess stays and gets flagged
    assert rows[2]["category"] == "Payment Reversal"
    d, rep = prepare_statement(pd.DataFrame(rows))
    assert rep["needs_review"] == 1 and d.loc[3, "expected_amount"] == -125.0

def test_figures_inside_descriptions_are_kept():
    rows = parse_statement_text("01/08/2026 Bal Brought Forward 410.60\n02/08/2026 POS PURCHASE WOOLWORTHS FOOD 835.00 165.00 575.60")
    assert rows[1]["description"] == "POS PURCHASE WOOLWORTHS FOOD 835.00" and rows[1]["amount"] == 165.0
    d, _ = prepare_statement(pd.DataFrame(rows))
    assert d.loc[1, "check"] == "figure_mismatch"

def test_overdrawn_balance_keeps_its_sign():
    rows = parse_statement_text("05/08/2026 CHECKERS 100.00 50.00-")
    assert rows[0]["balance"] == -50.0

def test_sa_number_formats():
    assert clean_amount_safe("24 835,46") == 24835.46 and clean_amount_safe("R1,250.00") == 1250.0 and clean_amount_safe("abc") == 0.0

def test_receipt_total_prefers_total_over_change_and_subtotal():
    slip = "WOOLWORTHS\nSUBTOTAL 300.00\nVAT 12.40\nTOTAL 312.40\nCASH 400.00\nCHANGE 87.60"
    assert receipt_total(slip) == 312.40
    assert receipt_total("ITEM 10.00\nITEM 25.50") == 25.50
    assert receipt_total("no amounts") == 0.0

def test_other_credits_are_not_counted_as_income():
    df = pd.DataFrame(dict(amount=[10000.0, 500.0, -1000.0], category=["Monthly Income", "Other Credits", "Groceries & Essentials"]))
    s = summarise(df)
    assert s["income"] == 10000 and s["other_credits"] == 500 and s["net"] == 9000

def test_already_matched_payments_are_not_offered_again():
    df = pd.DataFrame(dict(id=[1, 2], amount=[-312.40, -312.40], receipt_matched=[1, 0]))
    assert list(candidate_matches(df, 312.40)["id"]) == [2]
