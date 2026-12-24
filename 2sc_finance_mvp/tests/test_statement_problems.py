"""Why a statement gave no lines, on real (synthetic) PDF bytes: each problem is named, none raises."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import pdf_samples
from logic.parsers import read_statement_pdf, STATEMENT_PROBLEMS


@pytest.mark.parametrize("data,problem", [
    (pdf_samples.locked_pdf(), "locked"),
    (pdf_samples.blank_pdf(), "no_text"),
    (pdf_samples.text_pdf(), "not_absa"),
    (b"%PDF-1.4 damaged synthetic bytes", "damaged"),
    (b"plain text, not a pdf", "not_pdf"),
])
def test_each_problem_is_named(data, problem):
    assert read_statement_pdf(data) == ([], problem)


def test_every_problem_says_what_to_do_next():
    for key, text in STATEMENT_PROBLEMS.items():
        assert len(text) > 60 and text.endswith("."), key


def test_the_locked_sample_is_really_locked():
    import io, pdfplumber
    with pdfplumber.open(io.BytesIO(pdf_samples.locked_pdf()), password="synthetic") as pdf:
        assert len(pdf.pages) == 1


def test_synthetic_statement_text_is_read():
    lines = ["SYNTHETIC BANK ABSA CHEQUE ACCOUNT STATEMENT"]
    rows, problem = read_statement_pdf(pdf_samples.text_pdf(lines))
    assert problem == "not_absa"      # text without statement lines is still named, not read as an empty success
