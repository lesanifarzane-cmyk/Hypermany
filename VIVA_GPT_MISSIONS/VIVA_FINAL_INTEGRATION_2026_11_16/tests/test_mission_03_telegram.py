"""Mission 03 — Telegram pipeline guards; paths are repository-relative."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[3]


def read(relative):
    return (ROOT / relative).read_text(encoding="utf-8")


def test_tool_cfm_guard():
    text = read("bot/messages_v7.py")
    assert "_tool_cfm = bool(confirmed)" in text
    assert "if _tool_cfm and not _is_spot" in text
    assert 'if not candidate.metadata.get("tool_entry_ts")' in text


def test_pinwall_isolation():
    text = read("database/candidate_store.py")
    assert "_alert_is_pinwall" in text
    assert "_alert_is_pinwall(previous) != _alert_is_pinwall(candidate)" in text


def test_chart_before_message_and_required_alert_packages():
    text = read("bot/messages_v7.py")
    helper = text[text.index("def _post_chart_then_text"):text.index("def _sig_mirror")]
    photo_gate = helper.index("if require_chart and not photo_mid")
    text_send = helper.index("send_message(text")
    text_gate = helper.index("if require_chart and not text_mid")
    rollback = helper.index("delete_message(target, photo_mid)")
    assert photo_gate < text_send
    assert text_gate < rollback
    assert "require_chart=bool(chart or file_id)" in text
    approach_call = text.index("_post_chart_then_text(chart, caption, target, reply_to=parent")
    assert "require_chart=True" in text[approach_call:approach_call + 350]


def test_cache_key_ready():
    text = read("bot/messages_v7.py")
    assert "_chart_cache_key" in text
    assert '"READY" if preconfirm_tool' in text
