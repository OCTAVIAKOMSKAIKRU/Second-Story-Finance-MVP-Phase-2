"""Product events for the Finance warehouse: finance_raw.events, built by ../warehouse/ (see warehouse/README.md).

What leaves the app is deliberately small:
- the event name, from EVENTS below; any other name is refused;
- a few counts or fixed words per event, from EVENTS below; nothing else is accepted. Never an amount, a balance,
  a description, a payer, a category the user typed, a file name, a username or an account number;
- user_key: HMAC-SHA256 of the user id with a pepper. The pepper is a secret (Secret Manager in production) and never
  leaves this process, so the warehouse cannot turn a key back into a user;
- anonymous_id: a random id for this browser session, never stored with the user.

Nothing is sent unless SS_ANALYTICS_TOPIC and SS_ANALYTICS_PEPPER are set AND the signed-in user said yes to
CONSENT_TEXT at CONSENT_VERSION. Off by default; no answer means no. Changing the text means bumping the version,
which asks everyone again. Decisions are stored per user, append-only (database: consent_log).
A failure to send never affects the user's action.
"""
import hashlib
import hmac
import json
import logging
import os
import uuid
from datetime import datetime, timezone

log = logging.getLogger(__name__)
PRODUCT = "finance"

# event name -> {property: allowed values}. int means a non-negative whole number; a tuple lists the allowed words.
# Names and keys must match warehouse/includes/finance.js (tests/test_warehouse_events.py checks it),
# or assert_finance_events fails.
EVENTS = {
    "account_created": {},
    "statement_saved": {"lines_saved": int, "duplicates_skipped": int, "months": int},
    "line_relabelled": {},
    "rule_remembered": {"source": ("reconcile", "income_prompt"), "lines_relabelled": int},
    "income_answered": {"answer": ("yes", "no")},
    "receipt_matched": {},
}

PURPOSE = "analytics"
CONSENT_VERSION = "2026-12-22.1"
CONSENT_TEXT = {
    "title": "Help us improve Second Story Finance?",
    "body": ("If you agree, the app records which steps you use, such as saving a statement, relabelling a line or "
             "matching a receipt, with counts like how many lines a statement had. We use this to see which parts help "
             "and which get in the way."),
    "never": ("Never sent: amounts, balances, descriptions, payers, categories you type, file names, your username or "
              "any account number. In the usage data you appear only as a code, never by your username."),
    "choice": "It is off unless you turn it on. Saying no changes nothing in the app. You can change your mind in Vault at any time.",
}

def analytics_configured():
    return _config() is not None

def consent_given(decision):
    """A stored decision counts only if it is a yes to the current text version."""
    return bool(decision) and bool(decision.get("granted")) and decision.get("version") == CONSENT_VERSION

def needs_consent_prompt(decision):
    """Ask when analytics is switched on and this user has not answered the current version (yes or no)."""
    return analytics_configured() and (not decision or decision.get("version") != CONSENT_VERSION)

def user_key(user_id, pepper):
    """Pseudonymous, stable per user, useless without the pepper."""
    return hmac.new(pepper.encode(), str(user_id).encode(), hashlib.sha256).hexdigest()

def new_anonymous_id():
    return str(uuid.uuid4())

def build_event(name, user_id, anonymous_id, pepper, consent_version, now=None, **props):
    """One raw_events row as a dict. Raises ValueError for a name or property outside EVENTS."""
    if name not in EVENTS:
        raise ValueError(f"unknown event: {name}")
    allowed = EVENTS[name]
    for k, v in props.items():
        rule = allowed.get(k)
        if rule is None:
            raise ValueError(f"{name}: property not allowed: {k}")
        if rule is int:
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                raise ValueError(f"{name}.{k}: must be a whole number >= 0")
        elif v not in rule:
            raise ValueError(f"{name}.{k}: must be one of {', '.join(rule)}")
    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return {
        "event_id": str(uuid.uuid4()),
        "event_name": name,
        "event_ts": ts.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "product": PRODUCT,
        "anonymous_id": anonymous_id,
        "user_key": user_key(user_id, pepper) if user_id is not None else None,
        "session_hint": None,
        "consent_version": consent_version,
        "properties": dict(sorted(props.items())),   # a JSON object in the message, for a JSON column
    }

def _config():
    topic, pepper = (os.getenv(k, "").strip() for k in ("SS_ANALYTICS_TOPIC", "SS_ANALYTICS_PEPPER"))
    return (topic, pepper) if topic and pepper else None

_publisher = None

def _publish(topic, event):
    """Fire and forget to Pub/Sub. The BigQuery subscription writes the row; Pub/Sub's publish_time is the trusted clock."""
    global _publisher
    from google.cloud import pubsub_v1   # imported only when analytics is switched on; not needed otherwise
    if _publisher is None:
        _publisher = pubsub_v1.PublisherClient()
    _publisher.publish(topic, json.dumps(event).encode())

def emit(name, user_id, anonymous_id, consented, **props):
    """Send one event if analytics is configured and the user consented. Returns the event sent, or None.
    Never raises: a bad event is a bug (logged by name only), a failed send is lost, the user's action stands."""
    cfg = _config()
    if not consented or cfg is None:
        return None
    topic, pepper = cfg
    try:
        event = build_event(name, user_id, anonymous_id, pepper, CONSENT_VERSION, **props)
        _publish(topic, event)
        return event
    except Exception as e:  # never the event's contents: only its name and the error type
        log.warning("analytics event %s not sent: %s", name, type(e).__name__)
        return None
