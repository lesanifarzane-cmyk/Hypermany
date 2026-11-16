"""No Telegram I/O: verify the initial chart + detailed alert are paired and retryable."""
from contextlib import nullcontext
from types import SimpleNamespace

import bot.messages_v7 as M


def _candidate():
    return SimpleNamespace(
        metadata={"education_separator_attempted": True},
        symbol="BTCUSDT",
        style="SWING",
        setup_code="PINVAL",
        signal_id="PINVAL-BTC-TEST",
        trigger_timeframe="4h",
        direction="LONG",
    )


def _patch_common(monkeypatch, candidate):
    monkeypatch.setattr(M, "CHAT_ID_EDUCATION", "education")
    monkeypatch.setattr(M, "CHAT_ID_ADMIN", None)
    monkeypatch.setattr(M, "CHAT_ID_EXECUTION", "execution")
    monkeypatch.setattr(M, "_package", lambda _target: nullcontext())
    monkeypatch.setattr(M, "_stamp_source_candle", lambda *_a, **_k: None)
    monkeypatch.setattr(M, "_stale_alert_verdict", lambda *_a, **_k: (True, 0))
    monkeypatch.setattr(M, "send_signal_separator", lambda *_a, **_k: None)
    monkeypatch.setattr(M, "generate_chart", lambda *_a, **_k: b"PNG")
    monkeypatch.setattr(M, "build_educational_message", lambda *_a, **_k: "detailed alert")
    monkeypatch.setattr(M, "_public_code", lambda *_a, **_k: "VIVA-PINVAL-K123")
    monkeypatch.setattr(M, "_iran_time", lambda *_a, **_k: "03:00")
    monkeypatch.setattr(M, "_telegram_message_link", lambda *_a, **_k: None)
    monkeypatch.setattr(M, "_compact_alert_caption", lambda *_a, **_k: "compact")
    monkeypatch.setattr(M, "_setup_chain_get", lambda *_a, **_k: {})
    monkeypatch.setattr(M, "_setup_chain_set", lambda *_a, **_k: None)
    monkeypatch.setattr(M, "_pro_slot_post", lambda *_a, **_k: 777)
    monkeypatch.setattr(
        M, "_store_alert_message_id",
        lambda cand, key, mid: cand.metadata.__setitem__(key, int(mid)) if mid else None,
    )


def test_no_chart_means_no_text_only_detailed_alert(monkeypatch):
    cand = _candidate()
    _patch_common(monkeypatch, cand)
    monkeypatch.setattr(M, "generate_chart", lambda *_a, **_k: None)
    sent = []
    monkeypatch.setattr(M, "send_message", lambda *a, **k: sent.append(a) or 55)
    monkeypatch.setattr(M, "send_photo", lambda *a, **k: None)

    assert M.send_educational_setup(cand, object()) is False
    assert sent == []
    assert cand.metadata.get("education_package_missing_chart") is True


def test_photo_failure_does_not_send_detailed_text(monkeypatch):
    cand = _candidate()
    _patch_common(monkeypatch, cand)
    sent = []
    monkeypatch.setattr(M, "send_photo", lambda *a, **k: None)
    monkeypatch.setattr(M, "send_message", lambda *a, **k: sent.append(a) or 55)

    assert M.send_educational_setup(cand, object()) is False
    assert sent == []
    assert "education_message_id" not in cand.metadata


def test_text_failure_retries_only_missing_component_without_duplicate_photo(monkeypatch):
    cand = _candidate()
    _patch_common(monkeypatch, cand)
    photos, texts = [], []
    outcomes = [None, None, 66]
    monkeypatch.setattr(M, "send_photo", lambda *a, **k: photos.append(a) or 44)
    monkeypatch.setattr(M, "send_message", lambda *a, **k: texts.append(a) or outcomes.pop(0))

    assert M.send_educational_setup(cand, object()) is False
    assert cand.metadata["education_chart_message_id"] == 44
    assert "education_message_id" not in cand.metadata
    assert len(photos) == 1

    # Retry: existing photo receipt is reused; only the missing text is sent.
    assert M.send_educational_setup(cand, object()) is True
    assert len(photos) == 1
    assert cand.metadata["education_message_id"] == 66
    assert len(texts) == 3


def test_completed_detailed_package_is_not_duplicated(monkeypatch):
    cand = _candidate()
    _patch_common(monkeypatch, cand)
    cand.metadata["education_chart_message_id"] = 44
    cand.metadata["education_message_id"] = 66
    cand.metadata["alerts_short_message_id"] = 77
    photos, texts = [], []
    monkeypatch.setattr(M, "send_photo", lambda *a, **k: photos.append(a) or 88)
    monkeypatch.setattr(M, "send_message", lambda *a, **k: texts.append(a) or 99)

    assert M.send_educational_setup(cand, object()) is True
    assert photos == []
    assert texts == []
