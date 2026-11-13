"""Regression coverage for VIVA Telegram pairing, market isolation and early confirms."""
from types import SimpleNamespace


def test_chart_required_package_never_falls_back_to_text(monkeypatch):
    import bot.messages_v7 as M
    sent = []
    monkeypatch.setattr(M, "send_photo", lambda *a, **k: 0)
    monkeypatch.setattr(M, "send_message", lambda *a, **k: sent.append(a) or 123)
    photo_mid, text_mid = M._post_chart_then_text(
        b"png", "trade card", "-100123", require_chart=True)
    assert (photo_mid, text_mid) == (0, 0)
    assert sent == []


def test_candidate_lineage_never_crosses_spot_and_perpetual():
    from database.candidate_store import _same_alert_lineage

    def candidate(market):
        return SimpleNamespace(
            symbol="BTCUSDT", trigger_timeframe="4h", setup_code="PINVAL",
            direction="LONG", zone_mid=100.0,
            metadata={"market": market, "atr": 2.0},
        )

    assert _same_alert_lineage(candidate("SPOT"), candidate("FUTURES")) is False
    assert _same_alert_lineage(candidate("PERPETUAL"), candidate("FUTURES")) is True


def test_tohom_close_beyond_tp1_is_missed_not_confirmed(monkeypatch):
    import pandas as pd
    import main as App
    import analysis.tohom as TOHOM
    import analysis.confirm_r62 as Confirm

    cand = SimpleNamespace(
        signal_id="tohom-missed", symbol="BTCUSDT", direction="LONG",
        setup_code="ALBROX", sl=100.0, tp1=110.0, planned_entry=105.0,
        status="APPROACHING", confirmed_at="",
        metadata={"atr": 1.0},
    )
    def fake_eval(candidate, frame, sub_tf=None):
        candidate.metadata.update({
            "technical_confirmation_complete": True,
            "tohom_confirm_close": 111.0,
            "tohom_confirm_bar": "2026-11-14 12:00:00",
        })
        candidate.status = "CONFIRMED"
        candidate.confirmed_at = "2026-11-14T12:05:00+00:00"
        return True, candidate, "early"
    monkeypatch.setattr(TOHOM, "tohom_frame_tf", lambda c: "5m")
    monkeypatch.setattr(TOHOM, "evaluate_tohom_confirmation", fake_eval)
    monkeypatch.setattr(Confirm, "confirm_edge_at", lambda *a, **k: 0.0)
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-11-14", periods=30, freq="5min"),
        "open": [100.0] * 30, "high": [101.0] * 30,
        "low": [99.0] * 30, "close": [100.0] * 30,
        "volume": [1000.0] * 30,
    })
    monkeypatch.setattr(App, "get_klines", lambda *a, **k: frame)
    ok, result, _ = App._r62_tohom_attempt(cand, 111.0, {})
    assert ok is False
    assert result.status == "APPROACHING"
    assert result.confirmed_at == ""
    assert result.metadata["tohom_entry_missed"] is True
    assert "technical_confirmation_complete" not in result.metadata


def test_tohom_close_inside_entry_ladder_can_confirm(monkeypatch):
    import pandas as pd
    import main as App
    import analysis.tohom as TOHOM
    import analysis.confirm_r62 as Confirm

    cand = SimpleNamespace(
        signal_id="tohom-valid", symbol="BTCUSDT", direction="LONG",
        setup_code="ALBROX", sl=100.0, tp1=110.0, planned_entry=105.0,
        status="APPROACHING", confirmed_at="",
        metadata={"atr": 1.0},
    )
    def fake_eval(candidate, frame, sub_tf=None):
        candidate.metadata.update({
            "technical_confirmation_complete": True,
            "tohom_confirm_close": 105.0,
            "tohom_confirm_bar": "2026-11-14 12:00:00",
        })
        candidate.status = "CONFIRMED"
        candidate.confirmed_at = "2026-11-14T12:05:00+00:00"
        return True, candidate, "early"
    monkeypatch.setattr(TOHOM, "tohom_frame_tf", lambda c: "5m")
    monkeypatch.setattr(TOHOM, "evaluate_tohom_confirmation", fake_eval)
    monkeypatch.setattr(Confirm, "confirm_edge_at", lambda *a, **k: 0.0)
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-11-14", periods=30, freq="5min"),
        "open": [100.0] * 30, "high": [101.0] * 30,
        "low": [99.0] * 30, "close": [100.0] * 30,
        "volume": [1000.0] * 30,
    })
    monkeypatch.setattr(App, "get_klines", lambda *a, **k: frame)
    ok, result, _ = App._r62_tohom_attempt(cand, 105.0, {})
    assert ok is True
    assert result.planned_entry == 105.0
    assert result.metadata["fast_break_bar"] == "2026-11-14 12:00:00"
