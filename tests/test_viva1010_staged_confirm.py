"""Pre-entry confirmation lifecycle after retirement of public Stage B.

The first WATCH and every pre-confirmation update are text-only.  The old Stage
A/B chart publishers allocate nothing.  Closed-candle evidence remains owned by
the quality engine; its Confirmed package is the sole setup chart and is released
only in the directional near-Entry band.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd


def _df(n=60, px=100.0):
    ts = [datetime(2026, 10, 9, tzinfo=timezone.utc)
          + timedelta(minutes=15 * i) for i in range(n)]
    close = px + np.linspace(0, 1.0, n)
    return pd.DataFrame({
        "timestamp": ts, "open": close - 0.05, "high": close + 0.1,
        "low": close - 0.1, "close": close,
        "volume": np.full(n, 900.0),
    })


def _cand(**kw):
    from analysis.models import EvidenceItem, SignalCandidate

    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat(
        timespec="seconds")
    values = dict(
        signal_id="STG-1", symbol="TSTUSDT", style="DAYTRADE",
        setup_code="PINVAL", setup_name="VIVA-PINVAL", strategy_fa="x",
        direction="LONG", score=8, status="APPROACHING",
        entry_zone_bottom=99.9, entry_zone_top=100.0, planned_entry=100.0,
        sl=98.5, tp1=102.0, tp2=104.0, rr_tp1=2.0, rr_tp2=4.0,
        bias="BULLISH", trigger_timeframe="15m",
        evidence=[EvidenceItem("pin", "t", "d", True, 2)],
        confirmations=[], warnings=[], mandatory_gates={"rr": True},
        market={
            "turnover24h": 1e9, "spread_pct": 0.02, "tick_size": 0.01,
            "asset_class": "CRYPTO", "universe_role": "CRYPTO",
            "native_crypto": True,
            "eligibility_schema": "OURBIT_NATIVE_ROLE_V1",
            "eligibility_proof": "INDEPENDENT_CRYPTO_WHITELIST",
        },
        metadata={"atr": 1.0, "public_code": "STG-1", "touched": True},
        created_at=now, confirmed_at=now,
    )
    values.update(kw)
    return SignalCandidate(**values)


def test_internal_proximity_has_no_stage_b_identity():
    from analysis.quality_engine import approach_stage

    candidate = _cand()
    assert approach_stage(candidate, 99.4)[0] == "FAR"
    assert approach_stage(candidate, 99.55)[0] == "A"
    assert approach_stage(candidate, 99.7)[0] == "NEAR"
    assert approach_stage(candidate, 99.95)[0] == "NEAR"
    assert approach_stage(candidate, None)[0] == "FAR"

    wide_atr = _cand(metadata={"atr": 10.0})
    assert approach_stage(wide_atr, 99.4)[0] == "NEAR"
    short = _cand(direction="SHORT", entry_zone_bottom=100.0,
                  entry_zone_top=100.1, metadata={"atr": 1.0})
    assert approach_stage(short, 100.4)[0] == "NEAR"
    assert approach_stage(short, 100.7)[0] == "FAR"


def test_stage_a_and_stage_b_allocate_nothing_in_active_profile(monkeypatch):
    import bot.messages_v7 as messages

    monkeypatch.setenv("VIVA_DELIVERY_PROFILE", "COST_SAVER_V1")
    candidate = _cand(setup_code="TLBREAK")
    monkeypatch.setattr(
        messages, "_stage_chart",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("retired pre-confirm chart rendered")))
    monkeypatch.setattr(
        messages, "_post_stage_chart_then_text",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("retired pre-confirm package posted")))

    assert messages.send_stage_a_watch(candidate, 99.7, 0.2, 0.002) is False
    assert messages.send_stage_b_ready(candidate, _df(), 99.7, 0.2) is False
    assert not candidate.metadata.get("stage_b_sent")
    assert not candidate.metadata.get("stage_b_chart_mid")
    assert not candidate.metadata.get("stage_b_text_mid")


def test_directional_confirmation_timing_reuses_calibrated_near_band():
    from analysis.publication_policy import confirmation_timing_decision

    long = _cand(direction="LONG", planned_entry=100.0,
                 metadata={"atr": 2.0})
    assert confirmation_timing_decision(long, 99.75).allowed  # 0.125 ATR
    far = confirmation_timing_decision(long, 99.60)
    assert not far.allowed and far.reason == "PRE_ENTRY_NOT_NEAR"
    crossed = confirmation_timing_decision(long, 100.0001)
    assert not crossed.allowed and crossed.reason == "ENTRY_ALREADY_CROSSED"

    short = _cand(direction="SHORT", planned_entry=100.0,
                  metadata={"atr": 2.0})
    assert confirmation_timing_decision(short, 100.25).allowed
    far = confirmation_timing_decision(short, 100.40)
    assert not far.allowed and far.reason == "PRE_ENTRY_NOT_NEAR"
    crossed = confirmation_timing_decision(short, 99.9999)
    assert not crossed.allowed and crossed.reason == "ENTRY_ALREADY_CROSSED"


def test_confirmed_is_the_sole_chart_and_replies_to_text_watch(monkeypatch):
    import bot.messages_v7 as messages
    from analysis.quality_engine import freeze_confirmed_snapshot
    from analysis.trade_management import build_ladder

    posts = []
    candidate = _cand(setup_code="TECHCLASSIC")
    candidate.metadata["target_ladder"] = build_ladder(
        candidate.planned_entry, candidate.sl, candidate.direction,
        candidate.market, candidate.tp2, structural_tp1=candidate.tp1,
        fee_pct=0.0018)
    freeze_confirmed_snapshot(candidate)

    monkeypatch.setattr(messages, "_publication_score_gate", lambda *a, **k: True)
    monkeypatch.setattr(messages, "CHAT_ID_VIVA_SIGNALS", "")
    monkeypatch.setattr(messages, "CHAT_ID_SWING_LONG", "setup-channel")
    monkeypatch.setattr(messages, "_stage_file_id", lambda *a, **k: "")
    monkeypatch.setattr(messages, "_stage_chart",
                        lambda *a, **k: (b"CONFIRM-PNG", ""))
    monkeypatch.setattr(messages, "_confirmed_chart_caption",
                        lambda _candidate: "CONFIRMED")
    monkeypatch.setattr(messages, "_setup_chain_get",
                        lambda _candidate: {"anchor_pro": 222})
    monkeypatch.setattr(messages, "_setup_chain_set", lambda *a, **k: None)
    monkeypatch.setattr(messages, "_chain_by_code_get", lambda *a, **k: {})
    monkeypatch.setattr(messages, "_setup_chain_set_by_code",
                        lambda *a, **k: None)
    monkeypatch.setattr(messages, "tf_channel_publish_confirmed",
                        lambda *a, **k: 551)

    def post(owner, stage, role, chart, text, target, **kwargs):
        posts.append((stage, role, chart, text, kwargs.get("reply_to")))
        return 331, 441

    monkeypatch.setattr(messages, "_post_stage_chart_then_text", post)
    assert messages.send_confirmed(candidate, _df()) is True
    assert posts == [
        ("confirmation", "execution", b"CONFIRM-PNG", "CONFIRMED", 222)
    ]
    assert candidate.metadata["confirmation_chart_sent"] is True
    assert candidate.metadata["confirmation_message_sent"] is True
