"""Render snapshots restore exactly and can be finalized only once."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_restore_does_not_refit_rejudge_unify_or_restamp_snapshot():
    source = (ROOT / "analysis" / "snapshot_lock.py").read_text(encoding="utf-8")
    start = source.index("def lock_render_geometry")
    end = source.index("\ndef restamp_render_geometry", start)
    body = source[start:end]
    restore = body[body.index("if isinstance(stored, dict)"):body.index("if not (md.get")]
    assert "fit_validated_line" not in restore
    assert "_law_stamp" not in restore
    assert "unify_trade_geometry(md)" not in restore
    assert "kv_set(snapshot_key(sid)" not in restore
    assert 'md.pop(k, None)' in restore


def test_restamp_is_once_only_after_first_chart_drawn_set():
    source = (ROOT / "analysis" / "snapshot_lock.py").read_text(encoding="utf-8")
    start = source.index("def restamp_render_geometry")
    body = source[start:]
    assert 'stored.get("drawn_set")' in body
    assert 'snap["drawn_set"] = True' in body
