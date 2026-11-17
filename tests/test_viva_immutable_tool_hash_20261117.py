"""Long/Short tool snapshot hash freezes price and time geometry."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_confirmed_snapshot_hash_covers_levels_and_time_geometry():
    source = (ROOT / "analysis" / "quality_engine.py").read_text(encoding="utf-8")
    for field in ("entry", "sl", "tp1", "tp2", "targets", "weights",
                  "tool_entry_ts", "tool_anchor_ts", "tool_right_ts",
                  "tool_width_bars", "chart_view_tf"):
        assert '"' + field + '"' in source
    assert '"tool_geometry_hash"' in source
    assert "hashlib.sha256" in source


def test_renderer_reapplies_tool_snapshot_before_drawing():
    source = (ROOT / "bot" / "messages_v7.py").read_text(encoding="utf-8")
    start = source.index("def generate_chart")
    body = source[start:source.index("\ndef ", start + 5)]
    assert "apply_confirmed_snapshot" in body
