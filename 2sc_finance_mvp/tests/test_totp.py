"""logic/totp.py against the RFC 6238 test vectors (Appendix B, SHA-1, key "12345678901234567890")."""
import base64
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pytest

from logic import totp

RFC_KEY = base64.b32encode(b"12345678901234567890").decode()


@pytest.mark.parametrize("t,expected", [(59, "94287082"), (1111111109, "07081804"), (1111111111, "14050471"),
                                        (1234567890, "89005924"), (2000000000, "69279037"), (20000000000, "65353130")])
def test_rfc6238_vectors(t, expected):
    assert totp.code_at(RFC_KEY, t // 30, digits=8) == expected


def test_six_digit_codes_match_within_one_step_only():
    now = 1_700_000_000
    step = totp.current_step(now)
    for drift in (-1, 0, 1):
        assert totp.matching_step(RFC_KEY, totp.code_at(RFC_KEY, step + drift), now) == step + drift
    assert totp.matching_step(RFC_KEY, totp.code_at(RFC_KEY, step + 2), now) is None
    assert totp.matching_step(RFC_KEY, totp.code_at(RFC_KEY, step - 2), now) is None
    for bad in ("", "12345", "1234567", "abcdef", None):
        assert totp.matching_step(RFC_KEY, bad, now) is None


def test_secrets_are_random_160_bit_base32():
    a, b = totp.new_secret(), totp.new_secret()
    assert a != b and len(base64.b32decode(a + "=" * (-len(a) % 8))) == 20


def test_setup_link_and_grouping():
    link = totp.setup_link("ABCDEFGH", "user.name")
    assert link.startswith("otpauth://totp/Second%20Story%20Finance%3Auser.name?secret=ABCDEFGH&issuer=")
    assert "digits=6" in link and "period=30" in link
    assert totp.group("ABCDEFGHIJ") == "ABCD EFGH IJ"
