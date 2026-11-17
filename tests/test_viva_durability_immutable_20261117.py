"""Regression tests for VIVA durability, evidence and immutable geometry laws."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _source(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_candidate_slot_queries_do_not_disagree_on_advisory_expiry():
    source = _source("database/candidate_store.py")
    assert "status IN ('EDUCATIONAL', 'APPROACHING') AND expires_at>?" not in source
    assert "COALESCE(telegram_purged_at,'')<>''" in source


def test_bot_kv_backend_is_independent_of_candidate_backend_override():
    source = _source("database/bot_kv.py")
    assert "from database.candidate_store import _active_cache_namespace, _connection, _use_pg" not in source
    assert "BOT_KV_DB_BACKEND" in source
    assert "CANDIDATE_DB_BACKEND" not in source


def test_render_law_shim_preserves_pivot_evidence():
    source = _source("analysis/render_kit.py")
    assert "points=_points" in source
    assert "touches=_touches" in source
    assert "timestamps=_timestamps" in source


def test_snapshot_restore_never_refits_frozen_edges():
    source = _source("analysis/snapshot_lock.py")
    restore = source[source.index('if isinstance(stored, dict)'):source.index('if not (md.get("render_patterns")')]
    assert "fit_validated_line" not in restore
    assert "HEAL-ONCE" not in restore
    assert "IMMUTABLE SNAPSHOT LAW" in restore
