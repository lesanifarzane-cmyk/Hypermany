"""Educational alert publication is chart-first and retry-safe."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_education_lane_never_sends_text_when_chart_is_missing():
    source = (ROOT / "bot" / "messages_v7.py").read_text(encoding="utf-8")
    start = source.index("def send_educational_setup")
    end = source.index("\ndef ", start + 5)
    body = source[start:end]
    assert 'if not chart:' in body
    assert 'if not _photo_mid:' in body
    assert 'return False' in body
    assert 'education_text_pending' in body
    assert 'reply_to_message_id=_existing_photo' not in body


def test_education_text_failure_does_not_upload_a_second_chart():
    source = (ROOT / "bot" / "messages_v7.py").read_text(encoding="utf-8")
    start = source.index("def send_educational_setup")
    end = source.index("\ndef ", start + 5)
    body = source[start:end]
    pending = body.index("if _existing_photo and _text_pending:")
    new_chart = body.index("chart = generate_chart", pending)
    assert pending < new_chart
