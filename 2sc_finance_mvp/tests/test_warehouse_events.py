"""The warehouse (warehouse/includes/finance.js) must accept exactly the events and keys the app sends."""
import json, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from logic.analytics import EVENTS

JS = os.path.join(os.path.dirname(__file__), "..", "..", "warehouse", "includes", "finance.js")

def warehouse_events():
    block = re.search(r"// EVENTS-JSON-START\s*const EVENTS = (\{.*?\});\s*// EVENTS-JSON-END", open(JS).read(), re.S)
    assert block, "EVENTS-JSON block not found in warehouse/includes/finance.js"
    return json.loads(block.group(1))

def test_same_event_names():
    assert set(warehouse_events()) == set(EVENTS)

def test_same_property_keys_per_event():
    wh = warehouse_events()
    for name, props in EVENTS.items():
        assert set(wh[name]["keys"]) == set(props), name

def test_every_event_has_a_known_stage():
    assert {e["stage"] for e in warehouse_events().values()} <= {"activation", "engagement", "intent", "outcome"}
