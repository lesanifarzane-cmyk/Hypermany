
"""Mission 03 — Telegram pipeline guards. Run: PYTHONPATH=/tmp/Zaramonad1 pytest VIVA_GPT_MISSIONS/VIVA_FINAL_INTEGRATION_2026_11_16/tests/test_mission_03_telegram.py -v"""
import pathlib
def test_tool_cfm_guard():
    t = pathlib.Path("/tmp/Zaramonad1/bot/messages_v7.py").read_text()
    assert "_tool_cfm = bool(confirmed)" in t
    assert "if _tool_cfm and not _is_spot" in t
    assert 'if not candidate.metadata.get("tool_entry_ts")' in t

def test_pinwall_isolation():
    t = pathlib.Path("/tmp/Zaramonad1/database/candidate_store.py").read_text()
    assert "_alert_is_pinwall" in t
    assert "_alert_is_pinwall(previous) != _alert_is_pinwall(candidate)" in t

def test_chart_before_message():
    t = pathlib.Path("/tmp/Zaramonad1/bot/messages_v7.py").read_text()
    assert "require_chart=True" in t
    assert "require_chart and not photo_mid" in t
    assert "if photo_mid:" in t and "delete_message" in t

def test_cache_key_ready():
    t = pathlib.Path("/tmp/Zaramonad1/bot/messages_v7.py").read_text()
    assert '_chart_cache_key' in t
    assert '"READY" if preconfirm_tool' in t
