"""Authenticator-app codes (TOTP, RFC 6238 with HMAC-SHA1, 30-second steps, 6 digits): the second sign-in factor.
Standard library only. These are the codes Google Authenticator, Microsoft Authenticator and similar apps show."""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

STEP_S, DIGITS = 30, 6
DRIFT_STEPS = 1          # accept the previous and next 30-second step too, for phone clocks that are slightly off
ISSUER = "Second Story Finance"


def new_secret():
    """A random 160-bit key, base32 as authenticator apps expect (RFC 4226 recommends 160 bits)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _key(secret_b32):
    s = secret_b32.strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def code_at(secret_b32, step, digits=DIGITS):
    """The code for one time step (RFC 4226 HOTP with the step as the counter)."""
    mac = hmac.new(_key(secret_b32), struct.pack(">Q", step), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    n = struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF
    return str(n % 10 ** digits).zfill(digits)


def current_step(now=None):
    return int((time.time() if now is None else now) // STEP_S)


def matching_step(secret_b32, code, now=None):
    """The time step this code belongs to, within the allowed drift, or None. The caller must refuse a step that is
    not newer than the last one accepted, so a code works only once."""
    code = (code or "").strip().replace(" ", "")
    if len(code) != DIGITS or not code.isdigit():
        return None
    step = current_step(now)
    for s in range(step - DRIFT_STEPS, step + DRIFT_STEPS + 1):
        if hmac.compare_digest(code_at(secret_b32, s), code):
            return s
    return None


def setup_link(secret_b32, username):
    """otpauth:// link: tapped on a phone it opens the authenticator app with the account filled in."""
    label = quote(f"{ISSUER}:{username}")
    return (f"otpauth://totp/{label}?secret={secret_b32}&issuer={quote(ISSUER)}"
            f"&algorithm=SHA1&digits={DIGITS}&period={STEP_S}")


def qr_svg(link):
    """The setup link as a QR code (SVG markup), drawn on the server by segno: scanning it with the phone adds the key
    without typing 32 characters. Dark on white with the standard quiet zone, so every authenticator app reads it."""
    import io
    import segno
    out = io.BytesIO()   # with the SVG namespace (svg_inline omits it), so a browser draws it when it is added to the page
    segno.make(link, error="m").save(out, kind="svg", xmldecl=False, svgns=True, nl=False, omitsize=True, scale=5, border=4,
                                     dark="#1f241d", light="#ffffff")
    return out.getvalue().decode("utf-8")


def group(secret_b32):
    """The key in groups of four, easier to type by hand."""
    return " ".join(secret_b32[i:i + 4] for i in range(0, len(secret_b32), 4))
