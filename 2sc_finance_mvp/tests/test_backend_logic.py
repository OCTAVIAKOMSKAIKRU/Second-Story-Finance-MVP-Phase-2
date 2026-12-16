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


# --- notice lines and merchant keywords -------------------------------------------------------------
from logic.categorize import categorize_transaction as cat

def _stmt(rows):
    return pd.DataFrame(rows, columns=["date", "description", "amount", "balance"])

def test_zero_amount_notice_lines_are_skipped_when_the_balance_confirms_it():
    d, rep = prepare_statement(_stmt([
        ("2026-01-01", "BALANCE BROUGHT FORWARD", 0.0, 1000.0),
        ("2026-01-02", "NOTIFIC FEE SMS NOTIFYME 33 SMS", 0.0, 1000.0),      # notice: nothing moved
        ("2026-01-03", "CHECKERS", -100.0, 900.0)]))
    assert rep["info_skipped"] == 1 and rep["duplicates_ignored"] == 0 and rep["rows_read"] == 3
    assert "NOTIFIC FEE SMS NOTIFYME 33 SMS" not in list(d["description"])
    assert list(apply_review(d)["description"]) == ["CHECKERS"]

def test_zero_amount_line_is_kept_for_review_when_the_balance_moved():
    d, rep = prepare_statement(_stmt([
        ("2026-01-01", "BALANCE BROUGHT FORWARD", 0.0, 1000.0),
        ("2026-01-02", "PURCHASE MISREAD", 0.0, 900.0)]))                     # balance says R100 left
    assert rep["info_skipped"] == 0 and rep["needs_review"] == 1

def test_zero_amount_line_showing_a_figure_is_kept_for_review():
    d, rep = prepare_statement(_stmt([
        ("2026-01-01", "BALANCE BROUGHT FORWARD", 0.0, 1000.0),
        ("2026-01-02", "CARD PURCHASE 250.00", 0.0, 1000.0)]))
    assert rep["info_skipped"] == 0 and rep["needs_review"] == 1

def test_widened_merchant_keywords():
    assert cat("POS PURCHASE (EFFEC 02/01/2026) KFC ROSEBANK", -89.9) == "Entertainment"
    assert cat("POS PURCHASE SUPERSPAR MALL", -450.0) == "Groceries & Essentials"
    assert cat("POS PURCHASE BP GARAGE N1", -600.0) == "Transport & Travel"
    assert cat("ACB DEBIT:EXTERNAL INSTNTLIFE 123", -530.93) == "Health & Insurance"
    assert cat("POS PURCHASE VIDA E CAFFE COFFEE", -45.0) == "Entertainment"   # not Bank Fees via 'COFFEE'

def test_short_keywords_do_not_fire_inside_other_words():
    assert cat("POS PURCHASE LAPTOPS DIRECT", -5000.0) == "General Spending"   # not TOPS, not BP
    assert cat("POS PURCHASE BPAY SERVICES", -100.0) == "General Spending"
    assert cat("POS PURCHASE TOTALSPORTS", -300.0) == "General Spending"

def test_credits_never_use_merchant_keywords():
    assert cat("REFUND CHECKERS", 100.0) == "Other Credits"


# --- personal rules respect the direction of the money (as the Phase 2 rules did) ----------------------
import json
import logic.categorize as categorize_mod

def _with_rules(tmp_path, monkeypatch, rules):
    f = tmp_path / "user_rules.json"; f.write_text(json.dumps(rules), encoding="utf-8")
    monkeypatch.setenv("SS_USER_RULES", str(f)); monkeypatch.setattr(categorize_mod, "_user", None)

def test_income_rule_labels_only_money_in(tmp_path, monkeypatch):
    _with_rules(tmp_path, monkeypatch, {"Monthly Income": ["ACME CREDIT"]})
    assert cat("ACME CREDIT JHB CI EFT", 30000.00) == "Monthly Income"
    assert cat("ACME CREDIT REFUND TO EMPLOYER", -100.0) == "General Spending"

def test_spend_and_transfer_rules_label_only_money_out(tmp_path, monkeypatch):
    _with_rules(tmp_path, monkeypatch, {"Internal Transfer": ["CASHSEND"], "Health & Insurance": ["INSTNTLIFE"]})
    assert cat("CASHSEND DIGITAL ABSA", -500.0) == "Internal Transfer"
    assert cat("CAN CASHSEND IB", 2000.0) == "Other Credits"             # money someone sent you
    assert cat("UNPAID DEBIT INSTNTLIFE NOT PROVIDED", 530.93) == "Payment Reversal"

def test_card_rule_payment_out_and_money_back_from_card(tmp_path, monkeypatch):
    _with_rules(tmp_path, monkeypatch, {"Credit Card Payment": ["CARDREF123"]})
    assert cat("JOURNAL DEBIT CARDREF123", -2083.0) == "Credit Card Payment"
    assert cat("JOURNAL CREDIT CARDREF123", 500.0) == "Internal Transfer"

# --- Phase 3a: personal rules passed in per user (synthetic descriptions only) -------------------------
from logic.categorize import suggest_pattern, rule_can_apply, winning_rule
from logic.validation import income_candidate

def test_rules_passed_in_replace_the_file(tmp_path, monkeypatch):
    _with_rules(tmp_path, monkeypatch, {"Monthly Income": ["ACME CREDIT"]})
    assert cat("ACME CREDIT 0425 REF", 30000.0) == "Monthly Income"                # scripts: file fallback
    assert cat("ACME CREDIT 0425 REF", 30000.0, {}) == "Other Credits"             # app: this user has no rules
    assert cat("ACME CREDIT 0425 REF", 30000.0, {"Monthly Income": ["ACME CREDIT"]}) == "Monthly Income"

def test_longest_rule_wins_whatever_the_order():
    rules = {"Monthly Income": ["ACME"], "Other Credits": ["ACME REFUNDS"]}
    assert cat("ACME REFUNDS DESK 22", 120.0, rules) == "Other Credits"
    assert cat("ACME LTD SALARY RUN", 30000.0, rules) == "Monthly Income"
    assert winning_rule("ACME REFUNDS DESK", 120.0, rules) == ("ACME REFUNDS", "Other Credits")

def test_rules_still_respect_direction_and_reversals():
    rules = {"Monthly Income": ["ACME"], "Groceries & Essentials": ["CORNER SHOP"]}
    assert cat("ACME DEBIT ORDER", -50.0, rules) == "General Spending"
    assert cat("UNPAID ACME", 50.0, rules) == "Payment Reversal"
    assert cat("CORNER SHOP REFUND", 20.0, rules) == "Other Credits"
    assert rule_can_apply("Monthly Income", 10.0) and not rule_can_apply("Monthly Income", -10.0)
    assert rule_can_apply("Groceries & Essentials", -10.0) and not rule_can_apply("Groceries & Essentials", 10.0)
    assert rule_can_apply("Credit Card Payment", 10.0) and rule_can_apply("Credit Card Payment", -10.0)
    assert not rule_can_apply("Made Up", -10.0)

def test_suggested_pattern_drops_references_and_dates():
    assert suggest_pattern("ACME CREDIT JHB 4471 CI EFT") == "ACME CREDIT JHB"
    assert suggest_pattern("  acme   payroll  ") == "ACME PAYROLL"
    assert suggest_pattern("12345 ACME") == ""
    assert len(suggest_pattern("A " * 40)) <= 40

def _ledger(*items):
    return pd.DataFrame([dict(date=pd.Timestamp(d), description=x, amount=a, category=c) for d, x, a, c in items])

def test_income_candidate_prefers_the_repeating_payer():
    df = _ledger(("2026-07-25", "ACME CREDIT 0725", 30000.0, "Other Credits"), ("2026-08-25", "ACME CREDIT 0825", 30000.0, "Other Credits"),
                 ("2026-08-10", "FRIEND CASHSEND", 45000.0, "Other Credits"), ("2026-08-11", "SPAR", -200.0, "Groceries & Essentials"))
    c = income_candidate(df, {})
    assert c["pattern"] == "ACME CREDIT" and c["months"] == 2 and c["lines"] == 2 and c["amount"] == 30000.0

def test_income_candidate_asks_once_and_only_when_needed():
    df = _ledger(("2026-08-25", "ACME CREDIT 0825", 30000.0, "Other Credits"))
    assert income_candidate(df, {})["pattern"] == "ACME CREDIT"
    assert income_candidate(df, {"Other Credits": ["ACME CREDIT"]}) is None        # answered 'not income'
    paid = pd.concat([df, _ledger(("2026-08-26", "WAGES", 100.0, "Monthly Income"))])
    assert income_candidate(paid, {}) is None                                       # income already counted
    assert income_candidate(_ledger(("2026-08-11", "SPAR", -200.0, "Groceries & Essentials")), {}) is None
