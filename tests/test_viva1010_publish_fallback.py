"""10-10 publish-lateness surgery.

S1 PUBLISH-BYPASS: send_confirmed force-fetches its trigger frame when the
monitor's window-gated frames dict has nothing (TOHOM early-confirms were
born stuck: chart_df None -> blocked forever outside the window).
S2 ARTIFACT-FIRST: a confirmation never publishes text-only. Repeated chart
failures remain pending; a legacy text-only owner can be repaired only by
publishing a complete immutable chart+text stage package.
S3 EARLY-WATCH: approaching band widened with his 0.5% gate (0.30 ATR sat
~0.1% from the zone on fast frames — the final watch came AT the touch).
"""

import pandas as pd


def _df(n=60, px=100.0):
    import numpy as _np
    from datetime import datetime, timedelta, timezone
    ts = [datetime(2026, 10, 9, tzinfo=timezone.utc) + timedelta(minutes=15 * i) for i in range(n)]
    close = px + _np.linspace(0, 1.0, n)
    return pd.DataFrame({"timestamp": ts, "open": close - 0.05, "high": close + 0.1,
                         "low": close - 0.1, "close": close,
                         "volume": _np.full(n, 900.0)})


def _cand():
    import uuid
    from datetime import datetime, timezone
    from analysis.models import SignalCandidate as _SC, EvidenceItem as _EV
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat(timespec="seconds")
    code = f"PUB-{uuid.uuid4().hex[:10]}"
    return _SC(signal_id=code, symbol="TSTUSDT", style="DAYTRADE",
               setup_code="PINVAL", setup_name="VIVA-PINVAL", strategy_fa="x",
               direction="LONG", score=9, status="CONFIRMED",
               entry_zone_bottom=99.9, entry_zone_top=100.0, planned_entry=99.95,
               sl=98.5, tp1=102.0, tp2=104.0, rr_tp1=2.0, rr_tp2=4.0, bias="BULLISH",
               trigger_timeframe="15m",
               evidence=[_EV("pin", "t", "d", True, 2)],
               confirmations=[], warnings=[], mandatory_gates={"rr": True},
               market={"turnover24h": 1e9, "spread_pct": 0.02, "tick_size": 0.01,
                       "asset_class": "CRYPTO", "universe_role": "CRYPTO",
                       "native_crypto": True,
                       "eligibility_schema": "OURBIT_NATIVE_ROLE_V1",
                       "eligibility_proof": "INDEPENDENT_CRYPTO_WHITELIST"},
               metadata={"atr": 1.0, "public_code": code, "touched": True},
               created_at=now, confirmed_at=now)


def _mock_env(monkeypatch, klines_ret, chart_ret):
    import bot.messages_v7 as m7
    import data.fetcher as _f
    calls = {"fetch": [], "post": [], "announce": [], "deleted": []}

    def fake_klines(symbol, tf, size, **k):
        calls["fetch"].append((symbol, tf, size))
        return klines_ret() if callable(klines_ret) else klines_ret

    monkeypatch.setattr(_f, "get_klines", fake_klines)
    monkeypatch.setattr(
        m7, "generate_chart",
        lambda *a, **k: chart_ret() if callable(chart_ret) else chart_ret)

    def fake_stage(owner, stage, role, chart, text, target, **kw):
        calls["post"].append({"owner": getattr(owner, "signal_id", owner),
                              "stage": stage, "role": role, "chart": chart,
                              "text": text, "file_id": kw.get("file_id")})
        return 101, 202

    monkeypatch.setattr(m7, "_post_stage_chart_then_text", fake_stage)
    monkeypatch.setattr(
        m7, "tf_channel_publish_confirmed",
        lambda c, chart=None, **kw:
        calls["announce"].append((chart, kw.get("file_id"))) or 303)
    monkeypatch.setattr(m7, "delete_message",
                        lambda chat, mid: calls["deleted"].append((chat, mid)) or True)
    monkeypatch.setattr(m7, "CHAT_ID_EXECUTION", "-100EXEC")
    monkeypatch.setattr(m7, "CHAT_ID_VIVA_SIGNALS", "")
    monkeypatch.setattr(m7, "CHAT_ID_SWING_SHORT", "-100SHORT")
    return m7, calls


def test_bypass_fetch_cures_none_chart_df(monkeypatch):
    m7, calls = _mock_env(monkeypatch, _df(), b"PNG")
    c = _cand()
    assert m7.send_confirmed(c, None) is True
    assert any(tf == "15m" and size >= 140 for _, tf, size in calls["fetch"])
    assert calls["post"][0]["chart"] == b"PNG"
    assert calls["post"][0]["stage"] == "confirmation"
    assert c.metadata.get("confirmation_chart_sent") is True


def test_no_text_fallback_after_repeated_chart_failures(monkeypatch):
    m7, calls = _mock_env(monkeypatch, None, None)
    c = _cand()
    assert m7.send_confirmed(c, None) is False
    assert m7.send_confirmed(c, None) is False
    assert m7.send_confirmed(c, None) is False
    assert calls["post"] == []
    assert c.metadata.get("chart_fail_attempts") == 3
    assert not c.metadata.get("confirmation_message_sent")
    assert not c.metadata.get("confirmation_chart_sent")


def test_no_duplicate_text_while_photo_pending(monkeypatch):
    m7, calls = _mock_env(monkeypatch, None, None)
    c = _cand()
    c.metadata["chart_fail_attempts"] = 5
    c.metadata["confirmation_message_sent"] = True
    c.metadata["confirmation_photo_pending"] = True
    assert m7.send_confirmed(c, None) is False
    assert len(calls["post"]) == 0  # text already out: no twin


def test_legacy_text_followup_publishes_complete_stage_package(monkeypatch):
    m7, calls = _mock_env(monkeypatch, _df(), b"PNG2")
    c = _cand()
    c.metadata["confirmation_message_sent"] = True
    c.metadata["confirmation_photo_pending"] = True
    c.metadata["confirmation_chart_message_id"] = 999
    assert m7.send_confirmed_photo_followup(c) is True
    assert calls["post"][0]["stage"] == "confirmation"
    assert calls["post"][0]["chart"] == b"PNG2"
    assert calls["deleted"] == [("-100EXEC", 999)]
    assert c.metadata.get("confirmation_chart_sent") is True
    assert not c.metadata.get("confirmation_photo_pending")


def test_photo_followup_no_text_no_package(monkeypatch):
    m7, calls = _mock_env(monkeypatch, _df(), b"PNG2")
    c = _cand()  # no explicit legacy text owner: repair must not fire
    assert m7.send_confirmed_photo_followup(c) is False
    assert calls["post"] == []


def test_approach_band_half_percent():
    from analysis.quality_engine import approaching_entry
    c = _cand()  # LONG zone [99.9, 100.0], atr 1.0
    assert approaching_entry(c, 99.6)[0] is True    # 0.30 ATR: old gate
    assert approaching_entry(c, 99.55)[0] is True   # 0.45%: NEW 0.5% gate
    assert approaching_entry(c, 99.4)[0] is False   # 0.60%: still quiet
