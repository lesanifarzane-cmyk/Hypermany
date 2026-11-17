"""Telegram cleanup receipt must represent verified success, never timeout."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_purge_scheduler_never_marks_receipt_after_failed_timeout():
    source = (ROOT / "bot" / "messages_v7.py").read_text(encoding="utf-8")
    start = source.index("def purge_stale_unconfirmed_posts")
    end = source.index("\ndef purge_candidate_alert_posts", start)
    body = source[start:end]
    assert "terminal_attempt" not in body
    assert "46 * 3600" not in body
    assert 'if int(result.get("failed") or 0) == 0:' in body
