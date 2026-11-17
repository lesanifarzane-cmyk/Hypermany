"""OFF/ON persistence policy keeps restart-critical state in both modes."""
import json
from types import SimpleNamespace

from database.persistence_policy import serialize_candidate


def _candidate():
    payload = {
        "signal_id": "sid-1", "symbol": "BTCUSDT", "setup_code": "TECHCLASSIC",
        "direction": "LONG", "status": "APPROACHING", "trigger_timeframe": "4h",
        "planned_entry": 100, "sl": 95, "tp1": 110, "tp2": 120,
        "market": {"market_intelligence": {"depth": [1, 2]}},
        "metadata": {
            "render_patterns": [{"type": "CHANNEL_ASCENDING"}],
            "render_zones": [],
            "confirmed_snapshot": {"entry": 100, "sl": 95, "tp1": 110, "tp2": 120},
            "tool_entry_ts": "2026-11-17T00:00:00Z",
            "tool_right_ts": "2026-11-24T00:00:00Z",
            "telegram_message_id": 123,
            "r29_execution": {"large": "advisory"},
            "market_intelligence": {"large": "advisory"},
            "money_management": {"large": "advisory"},
        },
    }
    return SimpleNamespace(to_json=lambda: json.dumps(payload))


def test_off_keeps_identity_geometry_tool_and_telegram_receipt(monkeypatch):
    monkeypatch.setenv("VIVA_FULL_PERSISTENCE", "0")
    out = json.loads(serialize_candidate(_candidate()))
    assert out["signal_id"] == "sid-1"
    assert out["metadata"]["render_patterns"]
    assert out["metadata"]["confirmed_snapshot"]["entry"] == 100
    assert out["metadata"]["tool_entry_ts"]
    assert out["metadata"]["tool_right_ts"]
    assert out["metadata"]["telegram_message_id"] == 123
    assert "r29_execution" not in out["metadata"]
    assert "market_intelligence" not in out["metadata"]
    assert "market_intelligence" not in out["market"]


def test_on_keeps_the_complete_payload(monkeypatch):
    monkeypatch.setenv("VIVA_FULL_PERSISTENCE", "1")
    out = json.loads(serialize_candidate(_candidate()))
    assert out["metadata"]["r29_execution"]
    assert out["metadata"]["market_intelligence"]
    assert out["market"]["market_intelligence"]
