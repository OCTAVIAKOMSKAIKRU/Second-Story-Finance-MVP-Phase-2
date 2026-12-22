"""Product events: what may leave the app, and that nothing leaves unless configured and consented. Synthetic ids only."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from datetime import datetime, timezone
import pytest
from logic import analytics as a

PEPPER = "test-pepper-not-a-secret"

def test_event_has_the_raw_events_columns_and_only_allowed_properties():
    e = a.build_event("statement_saved", 42, "anon-1", PEPPER, "v1",
                      now=datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc), lines_saved=31, duplicates_skipped=0, months=1)
    assert set(e) == {"event_id", "event_name", "event_ts", "product", "anonymous_id", "user_key",
                      "session_hint", "consent_version", "properties"}
    assert e["product"] == "finance" and e["event_ts"] == "2026-12-01T08:00:00.000000Z"
    assert e["properties"] == {"duplicates_skipped": 0, "lines_saved": 31, "months": 1}
    assert json.loads(json.dumps(e))["properties"]["lines_saved"] == 31   # serialises as a JSON object

def test_user_key_is_stable_pseudonymous_and_depends_on_the_pepper():
    k = a.user_key(42, PEPPER)
    assert k == a.user_key(42, PEPPER) and k != a.user_key(43, PEPPER) and k != a.user_key(42, "other")
    assert len(k) == 64 and "42" not in k[:2]
    assert a.build_event("account_created", None, "anon-1", PEPPER, "v1")["user_key"] is None

@pytest.mark.parametrize("name, props", [
    ("statement_uploaded_with_amount", {}),                       # unknown event
    ("statement_saved", {"amount_zar": 1200}),                    # an amount is never a property
    ("statement_saved", {"description": "ACME CREDIT"}),          # nor any text from the statement
    ("statement_saved", {"lines_saved": -1}),
    ("statement_saved", {"lines_saved": 3.5}),
    ("statement_saved", {"lines_saved": True}),
    ("income_answered", {"answer": "maybe"}),
])
def test_anything_outside_the_allow_list_is_refused(name, props):
    with pytest.raises(ValueError):
        a.build_event(name, 1, "anon-1", PEPPER, "v1", **props)

@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(a, "_publish", lambda topic, e: out.append((topic, e)))
    for k in ("SS_ANALYTICS_TOPIC", "SS_ANALYTICS_PEPPER", "SS_ANALYTICS_CONSENT_VERSION"):
        monkeypatch.delenv(k, raising=False)
    return out

def configure(monkeypatch):
    monkeypatch.setenv("SS_ANALYTICS_TOPIC", "projects/example/topics/events")
    monkeypatch.setenv("SS_ANALYTICS_PEPPER", PEPPER)
    monkeypatch.setenv("SS_ANALYTICS_CONSENT_VERSION", "v1")

def test_nothing_is_sent_when_not_configured(sent):
    assert a.emit("account_created", 1, "anon-1", consented=True) is None and sent == []

def test_nothing_is_sent_without_consent(sent, monkeypatch):
    configure(monkeypatch)
    assert a.emit("account_created", 1, "anon-1", consented=False) is None and sent == []

def test_sent_when_configured_and_consented(sent, monkeypatch):
    configure(monkeypatch)
    e = a.emit("rule_remembered", 1, "anon-1", consented=True, source="reconcile", lines_relabelled=5)
    assert sent == [("projects/example/topics/events", e)] and e["consent_version"] == "v1"

def test_a_bad_event_or_failed_send_never_raises(sent, monkeypatch):
    configure(monkeypatch)
    assert a.emit("rule_remembered", 1, "anon-1", consented=True, amount=5) is None and sent == []
    def boom(topic, e): raise ConnectionError("network down")
    monkeypatch.setattr(a, "_publish", boom)
    assert a.emit("account_created", 1, "anon-1", consented=True) is None
