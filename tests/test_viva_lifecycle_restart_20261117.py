"""Lifecycle transition restores the durable terminal record after restart."""
from analysis import pattern_engine as pe
from database import bot_kv


def test_lifecycle_observe_loads_persisted_terminal_state(monkeypatch):
    pe.lifecycle_reset()
    persisted = {
        "pattern_id": "restart-terminal",
        "state": "INVALIDATED",
        "reason": "opposite_side_break_close",
    }
    writes = []
    monkeypatch.setattr(bot_kv, "get_json", lambda key, default=None: persisted)
    monkeypatch.setattr(bot_kv, "set_json", lambda key, value: writes.append((key, value)))
    result = pe.lifecycle_observe("restart-terminal", "EDGE_NEAR")
    assert result["state"] == "INVALIDATED"
    assert writes == []
