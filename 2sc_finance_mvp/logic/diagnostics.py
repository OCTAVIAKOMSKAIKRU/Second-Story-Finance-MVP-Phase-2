"""Diagnostics for internal testing: every warning and error is logged automatically, kept on screen, and matched
against known problems so each comes with a suggested fix.

Off unless SS_DIAGNOSTICS=1, and never on Cloud Run (K_SERVICE is set there), so staging and live cannot show it.
When on:
- every WARNING or ERROR from the app, the API and Streamlit goes to an in-memory list (the newest 200) and to
  logs/diagnostics.log (rotated at 1 MB, 3 old files kept; logs/ is never committed);
- every line is redacted first: quoted values, runs of 6 or more digits, long base32 keys and email addresses
  become "?" or "<key>", so a code, a key, an amount or a description cannot reach the screen or the file;
- KNOWN maps a line to the likely cause and the fix.

From the command line, `python -m logic.diagnostics` reads the log file and prints each problem once, with how
often it happened and its fix.
"""
import logging
import logging.handlers
import os
import re
import sys
from collections import Counter, deque
from datetime import datetime

LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
LOG_FILE = os.path.join(LOG_DIR, "diagnostics.log")
_KEEP = 200
_NOTICE = "diagnostics on (testing only)"
_recent = deque(maxlen=_KEEP)

# (pattern, cause, fix). The first match wins, so the more specific patterns come first.
KNOWN = [
    (r"errno=1062.*tx_hash|Duplicate entry .* for key '(transactions\.)?tx_hash'",
     "The database still has the old cross-account unique index on statement lines.",
     "Back up the database, then from 2sc_finance_mvp run: alembic upgrade head (migration 0004)."),
    (r"Database schema is at",
     "The database schema is behind the app.",
     "Back up the database, then from 2sc_finance_mvp run: alembic upgrade head, and start the app again."),
    (r"reason=already_used",
     "The same 30-second code was entered twice (or was just used to turn the lock on).",
     "Wait for the next code in the authenticator app and enter it once."),
    (r"reason=clock_off",
     "The phone's or this computer's clock (or time zone) is off.",
     "Turn on automatic date, time and time zone on both; in Google Authenticator use Time correction > Sync now."),
    (r"reason=wrong_code",
     "The code came from a different key: another entry in the app, or a key typed wrongly.",
     "Use the app entry labelled with this username. If none matches, the account must be signed in with a recovery code."),
    (r"reason=key_unreadable|could not be decrypted",
     "SS_TOTP_KEY is not the key the authenticator secrets were stored with.",
     "Put back the original SS_TOTP_KEY in .env (never generate a new one for an existing database)."),
    (r"not a valid Fernet key|SS_TOTP_KEY is missing|reason=not_configured",
     "SS_TOTP_KEY is missing or malformed.",
     "Set SS_TOTP_KEY in .env to the key this database uses; see README, 'Sign-in codes'."),
    (r"reason=passkey_only",
     "A 6-digit code was entered on an account that only has a passkey (no authenticator app).",
     "Sign in with the passkey (fingerprint or screen lock), or a recovery code."),
    (r"reason=recovery_not_found",
     "A recovery code was mistyped or already used.",
     "Check the code against the saved list; each works once."),
    (r"errno=1045|Access denied for user",
     "The database refused the user name or password.",
     "Check DB_USER and DB_PASSWORD in .env (do not paste them anywhere else)."),
    (r"errno=200[35]|Can't connect to MySQL|Unknown MySQL server host|Database connection failed",
     "The database cannot be reached.",
     "Check DB_HOST and DB_PORT in .env, that the database is running, and the network or VPN."),
    (r"database is not configured|settings (are )?missing",
     "Database settings are missing on this computer.",
     "Fill in the DB_* lines in .env (see README, 'Run it locally')."),
    (r"statement save failed",
     "A statement could not be saved; the line above names the database error.",
     "Nothing was stored. Read the errno: 1062 is a duplicate (see migration 0004), 2013/2006 a dropped connection (try again)."),
    (r"statement unreadable: reason=(locked|no_text|damaged|not_pdf)",
     "An uploaded statement was password-protected, scanned, damaged or not a PDF.",
     "The person was told what to do on screen (a copy without a password, or the PDF from ABSA online banking)."),
    (r"statement unreadable: reason=not_absa",
     "A PDF with text but no ABSA statement lines: another bank, another document, or an ABSA layout the parser misses.",
     "If it really is an ABSA statement, the parser needs this layout: describe it (never send the file) to the developer."),
    (r"TesseractNotFound|tesseract is not installed",
     "Receipt photos cannot be read: the Tesseract program is not installed.",
     "Install Tesseract, or type the amount by hand (the app asks)."),
]
_KNOWN = [(re.compile(p, re.I), cause, fix) for p, cause, fix in KNOWN]

_REDACT = [
    (re.compile(r"(?<!column )(?<!key )(?<![A-Za-z])'[^']*'"), "'?'"),   # not an apostrophe inside a word (Can't)
    (re.compile(r'(?<!column )(?<!key )"[^"]*"'), '"?"'),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "<email>"),
    (re.compile(r"\b[A-Z2-7]{16,}\b"), "<key>"),
    (re.compile(r"\d{6,}"), "<digits>"),
]


def enabled():
    return os.getenv("SS_DIAGNOSTICS") == "1" and not os.getenv("K_SERVICE")


def redact(text):
    for pattern, repl in _REDACT:
        text = pattern.sub(repl, text)
    return text


def explain(message):
    """(cause, fix) for a known problem, or None."""
    for pattern, cause, fix in _KNOWN:
        if pattern.search(message):
            return cause, fix
    return None


class _Collector(logging.Handler):
    def emit(self, record):
        if str(record.msg).startswith(_NOTICE):
            return
        try:
            msg = redact(record.getMessage())
            if record.exc_info and record.exc_info[0]:
                msg += f" ({record.exc_info[0].__name__})"
            hint = explain(msg)
            _recent.append({"time": datetime.fromtimestamp(record.created).strftime("%H:%M:%S"),
                            "level": record.levelname, "source": record.name, "message": msg,
                            "cause": hint[0] if hint else None, "fix": hint[1] if hint else None})
        except Exception:
            self.handleError(record)


class _RedactingFormatter(logging.Formatter):
    def format(self, record):
        return redact(super().format(record))


def install():
    """Attach the collector and the log file to the root logger, once. Does nothing unless enabled()."""
    root = logging.getLogger()
    if not enabled() or any(isinstance(h, _Collector) for h in root.handlers):
        return False
    collector = _Collector(level=logging.WARNING)
    root.addHandler(collector)
    os.makedirs(LOG_DIR, exist_ok=True)
    fh = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    fh.setLevel(logging.WARNING)
    fh.setFormatter(_RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(fh)
    if root.level > logging.WARNING or root.level == logging.NOTSET:
        root.setLevel(logging.WARNING)
    logging.getLogger("ss.finance").warning(_NOTICE + ": logging warnings and errors to %s", LOG_FILE)
    return True


def recent():
    """Newest first."""
    return list(reversed(_recent))


def summarise(lines):
    """Each problem once: [(count, cause, fix, example)], most frequent first. Lines without a known cause are
    grouped by their message with numbers removed."""
    groups, info = Counter(), {}
    for line in lines:
        if _NOTICE in line:
            continue
        msg = line.split(": ", 1)[-1].strip()
        hint = explain(msg)
        key = hint[0] if hint else re.sub(r"\d+", "#", msg)[:120]
        groups[key] += 1
        info.setdefault(key, (hint[1] if hint else None, redact(msg)[:160]))
    return [(n, key, info[key][0], info[key][1]) for key, n in groups.most_common()]


def main():
    if not os.path.exists(LOG_FILE):
        print(f"No diagnostics log yet ({LOG_FILE}). Start the app with SS_DIAGNOSTICS=1 and reproduce the problem.")
        return 0
    with open(LOG_FILE, encoding="utf-8") as f:
        lines = [ln for ln in f if " WARNING " in ln or " ERROR " in ln or " CRITICAL " in ln]
    problems = summarise(lines)
    if not problems:
        print("No warnings or errors logged.")
        return 0
    for n, what, fix, example in problems:
        print(f"{n}x  {what}")
        if fix:
            print(f"     Fix: {fix}")
        else:
            print(f"     Example: {example}")
            print("     No known fix yet: send this line to the developer.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
