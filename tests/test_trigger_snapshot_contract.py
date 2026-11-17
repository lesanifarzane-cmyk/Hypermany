"""Regression guards for the VIVA Trigger-Snapshot / MTF separation law."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def source(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_mtf_has_no_hardcoded_100_candle_fetches():
    tree = ast.parse(source("analysis/mtf.py"))
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "get_klines"
    ]
    assert calls
    assert all(len(call.args) == 2 for call in calls)


def test_render_pattern_detection_uses_full_trigger_frame():
    text = source("analysis/render_kit.py")
    assert '_pattern_frame = trigger_df.reset_index(drop=True)' in text
    assert 'detect_patterns(_pattern_frame' in text
    assert 'detect_patterns(trigger_df.tail(_rw64)' not in text


def test_higher_timeframe_patterns_and_zones_do_not_enter_position_chart():
    render = source("analysis/render_kit.py")
    messages = source("bot/messages_v7.py")
    assert 'md["htf_zones"] = []' in render
    assert 'detect_patterns(htf_df.tail(300)' not in render
    assert 'notes.append((f"HTF {_htf_tf}' not in messages
    assert 'get("render_htf_pattern")' not in messages


def test_chart_timeframe_is_owned_by_trigger_snapshot():
    text = source("bot/messages_v7.py")
    assert '_tf99o = str(getattr(candidate, "trigger_timeframe", "") or "15m").lower()' in text


def test_unanchored_chart_fallback_has_at_least_90_candles():
    text = source("analysis/spot_pattern_engine.py")
    assert 'start_idx = max(0, n_total - min(n_total, 90))' in text
    assert 'n_total - min(n_total, 60)' not in text


def test_spot_detection_and_chart_do_not_tail_clip_by_fixed_tf_count():
    engine = source("analysis/spot_engine.py")
    messages = source("bot/messages_v7.py")
    assert ".tail(_spot_count(" not in engine
    assert "df = df.tail(_n73w)" not in messages
