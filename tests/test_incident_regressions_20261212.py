"""Production incident regressions for the 2026-12-12 chart/duplicate report.

The numeric fixtures below are the immutable candidate records behind the two
ZEC alerts and the LTC/BNB/ADA confirmation charts supplied by the owner.  They
are deliberately small policy/funnel tests: no Telegram or durable DB write is
performed.
"""
from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest


def _zone_candidate(*, signal_id: str, setup: str = "ALBROX",
                    zone_bottom: float, zone_top: float, atr: float,
                    lineage: str) -> SimpleNamespace:
    return SimpleNamespace(
        signal_id=signal_id,
        setup_code=setup,
        symbol="ZECUSDT",
        trigger_timeframe="30m",
        direction="LONG",
        style="SWING",
        zone_mid=(zone_bottom + zone_top) / 2.0,
        metadata={"atr": atr, "alert_lineage_key": lineage},
    )


def test_exact_zec_pair_is_one_open_zone_lifecycle_but_independent_lineages_survive(
        monkeypatch):
    """B9A9 and 772D had different semantic hashes but the same public lineage.

    Their source candles are 30 minutes apart and the detector re-fit moves the
    wedge equation slightly; neither difference is permission for a second
    initial alert.  A genuinely different lineage or setup remains independent.
    """
    store = {}
    monkeypatch.setattr("database.bot_kv.get_json",
                        lambda key, *args, **kwargs: store.get(key))
    monkeypatch.setattr("database.bot_kv.set_json",
                        lambda key, value, *args, **kwargs:
                        store.__setitem__(key, value))

    from main import _open_zone_dup, _open_zone_mark

    lineage = (
        "TECHCLASSIC|ZECUSDT|30m|30m|upper|LONG|BRK|"
        "2026-12-10T13:30|2026-12-11T13:00"
    )
    first = _zone_candidate(
        signal_id="viva-ZEC-SW-ALBROX-12112136-B9A9",
        zone_bottom=702.0979809341399,
        zone_top=709.9676785714286,
        atr=12.117857142857149,
        lineage=lineage,
    )
    second = _zone_candidate(
        signal_id="viva-ZEC-SW-ALBROX-12112206-772D",
        zone_bottom=700.8179112898638,
        zone_top=719.2848928571428,
        atr=10.899285714285716,
        lineage=lineage,
    )
    _open_zone_mark(first)
    assert _open_zone_dup(second) is True

    independent = _zone_candidate(
        signal_id="independent-pivots",
        zone_bottom=700.8179112898638,
        zone_top=719.2848928571428,
        atr=10.899285714285716,
        lineage=lineage + "|NEW-PIVOTS",
    )
    assert _open_zone_dup(independent) is False

    other_setup = _zone_candidate(
        signal_id="independent-setup",
        setup="TLBREAK",
        zone_bottom=700.8179112898638,
        zone_top=719.2848928571428,
        atr=10.899285714285716,
        lineage=lineage,
    )
    assert _open_zone_dup(other_setup) is False


def test_open_zone_guard_is_runtime_reachable_in_discovery_funnel(monkeypatch):
    """Integration regression: ALBROX reaches the guard despite the empty set.

    The old source-order test passed while ``_STRUCTURAL_QUALITY_LANES`` was an
    empty frozenset, making the guarded call unreachable at runtime.  This runs
    one real discovery funnel candidate and proves suppression happens before
    any reservation/publication branch.
    """
    import analysis.prebreak_lane as prebreak
    import analysis.publication_freshness as freshness
    import analysis.publication_policy as policy
    import database.bot_kv as bot_kv
    import main
    import webapp_viva

    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-10-01", periods=100, freq="30min"),
        "open": [700.0] * 100,
        "high": [705.0] * 100,
        "low": [695.0] * 100,
        "close": [701.0] * 100,
        "volume": [1000.0] * 100,
    })
    candidate = SimpleNamespace(
        signal_id="FUNNEL-ZEC-772D",
        symbol="ZECUSDT",
        style="SWING",
        setup_code="ALBROX",
        direction="LONG",
        trigger_timeframe="30m",
        score=10,
        market={"asset_class": "CRYPTO"},
        metadata={"atr": 10.0},
    )
    bundle = SimpleNamespace(get=lambda _tf: frame)
    calls = []
    kv = {}

    monkeypatch.setattr(main, "_SHUTDOWN", False)
    monkeypatch.setattr(main, "_QUIET_RUN", 0)
    monkeypatch.setattr(main.UNIVERSE, "get", lambda: (
        ["ZECUSDT"], {"ZECUSDT": {"asset_class": "CRYPTO"}}))
    monkeypatch.setattr(main, "get_active_candidate_book", lambda: [])
    monkeypatch.setattr(main, "get_market_bundle", lambda *args, **kwargs: bundle)
    monkeypatch.setattr(main, "_symbol_may_skip", lambda *args, **kwargs: False)
    # The current release splits raw detection from enrichment; pin both seams
    # so this regression executes the real publication funnel, not an obsolete
    # scan_bundle compatibility alias.
    monkeypatch.setattr(
        main, "detect_bundle",
        lambda _bundle, trigger_tfs=None: [candidate])
    monkeypatch.setattr(main, "_extend_discovery_bundle",
                        lambda current, _tfs: current)
    monkeypatch.setattr(main, "enrich_bundle_candidates",
                        lambda _bundle, cores: list(cores))
    monkeypatch.setattr(prebreak, "prebreak_candidates", lambda *args, **kwargs: [])
    monkeypatch.setattr(main, "universe_market_eligibility",
                        lambda *args, **kwargs: (True, ""))
    monkeypatch.setattr(main, "_tombstone_hit", lambda _candidate: False)
    monkeypatch.setattr(policy, "publication_decision",
                        lambda *args, **kwargs: SimpleNamespace(allowed=True))
    monkeypatch.setattr(policy, "score10_window_active", lambda *args, **kwargs: False)
    monkeypatch.setattr(webapp_viva, "publish_allowed", lambda _candidate: True)
    monkeypatch.setattr(freshness, "initial_publication_freshness",
                        lambda *args, **kwargs: (True, {}))
    monkeypatch.setattr(main, "_chart_frame", lambda *args, **kwargs: frame)
    monkeypatch.setattr(main, "_open_zone_dup",
                        lambda value: calls.append(value.signal_id) or True)
    monkeypatch.setattr(main, "cleanup_candidates", lambda: None)
    monkeypatch.setattr(bot_kv, "get_json",
                        lambda key, default=None: kv.get(key, default))
    monkeypatch.setattr(bot_kv, "set_json",
                        lambda key, value: kv.__setitem__(key, value))

    stats = main.run_discovery_scan()

    assert calls == [candidate.signal_id]
    assert stats.get("open_zone_dup") == 1
    assert stats["new"] == 0
    assert stats["errors"] == 0


_PRODUCTION_BAD_PLANS = [
    pytest.param(
        "viva-LTC-SW-TECHCLAS-12110104-B969",
        36.25, 34.194, "1h", 41.38999999999999,
        14.179310344827567,
        id="ltc-b969",
    ),
    pytest.param(
        "viva-albroxz-BNBUSDT-2h-2026-12-02 22:00-FLIP-SHORT",
        432.85, 575.5421857142858, "2h", 76.11953571428563,
        82.41433852043765,
        id="bnb-flip",
    ),
    pytest.param(
        "viva-albroxz-ADAUSDT-4h-2026-12-01 20:00-OB_SUPPLY-SHORT",
        0.1236, 0.1560483, "4h", 0.04247925000000001,
        65.63167475728154,
        id="ada-ob-supply",
    ),
]


@pytest.mark.parametrize(
    "signal_id,entry,stop,trigger_tf,final_target,observed_path_pct",
    _PRODUCTION_BAD_PLANS,
)
def test_exact_ltc_bnb_ada_plans_fail_closed_at_publication(
        signal_id, entry, stop, trigger_tf, final_target, observed_path_pct):
    from analysis.publication_policy import minimum_reward_decision
    from analysis.trade_management import trade_geometry_horizon

    horizon = trade_geometry_horizon(entry, stop, trigger_tf)
    assert horizon["allowed"] is False
    assert horizon["minimum_path_pct"] > horizon["cap_pct"]

    sign = 1.0 if final_target > entry else -1.0
    distance = abs(final_target - entry)
    targets = [entry + sign * distance / 3.0,
               entry + sign * distance * 2.0 / 3.0,
               final_target]
    subject = SimpleNamespace(
        signal_id=signal_id,
        planned_entry=entry,
        sl=stop,
        trigger_timeframe=trigger_tf,
        metadata={
            "target_ladder": {
                "entry": entry,
                "original_sl": stop,
                "targets": targets,
                "weights": [60.0, 20.0, 20.0],
                "trigger_tf": trigger_tf,
                "path_pct": observed_path_pct,
                "minimum_reward_applied": True,
                "target_cap_overridden_for_min_r": True,
            },
            "confirmed_snapshot": {
                "entry": entry,
                "sl": stop,
                "targets": targets,
                "weights": [60.0, 20.0, 20.0],
                "trigger_timeframe": trigger_tf,
            },
        },
    )
    decision = minimum_reward_decision(subject, stage="confirmation")
    assert decision.allowed is False
    assert decision.reason == "STOP_TARGET_HORIZON_CONFLICT"


def test_horizon_gate_keeps_a_valid_two_percent_stop_and_five_percent_path():
    from analysis.publication_policy import minimum_reward_decision
    from analysis.trade_management import trade_geometry_horizon

    assert trade_geometry_horizon(100.0, 98.0, "1h")["allowed"] is True
    subject = SimpleNamespace(
        signal_id="HEALTHY-1H",
        planned_entry=100.0,
        sl=98.0,
        trigger_timeframe="1h",
        metadata={
            "target_ladder": {
                "entry": 100.0,
                "original_sl": 98.0,
                "targets": [100.0 + 5.0 / 3.0,
                            100.0 + 10.0 / 3.0, 105.0],
                "weights": [60.0, 20.0, 20.0],
                "trigger_tf": "1h",
            },
        },
    )
    decision = minimum_reward_decision(subject, stage="confirmation")
    assert decision.allowed is True
    assert decision.reward_r == pytest.approx(2.5)


def _chart_candidate() -> SimpleNamespace:
    return SimpleNamespace(
        signal_id="LTC-B969-SPARSE-FRAME",
        setup_code="TECHCLASSIC",
        trigger_timeframe="1h",
        direction="LONG",
        planned_entry=36.25,
        sl=34.194,
        tp1=37.96333333333333,
        tp2=41.38999999999999,
        metadata={
            "chart_view_tf": "1h",
            "publication_freshness_contract": "IMMUTABLE_FRAME_V1",
            "pattern_frame_bars": 205,
            "principal_geometry_locked": True,
        },
    )


def _chart_frame(rows: int) -> pd.DataFrame:
    close = [36.0 + 0.01 * i for i in range(rows)]
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-09-01", periods=rows, freq="1h"),
        "open": close,
        "high": [value + 0.2 for value in close],
        "low": [value - 0.2 for value in close],
        "close": close,
        "volume": [1000.0] * rows,
    })


def test_sparse_setup_chart_is_blocked_before_artifact_reservation(monkeypatch):
    import bot.messages_v7 as messages
    from bot import stage_artifacts

    candidate = _chart_candidate()
    reservations = []
    monkeypatch.setattr(
        stage_artifacts, "render_once",
        lambda *args, **kwargs: reservations.append(True) or (b"PNG", "", {}),
    )

    chart, file_id = messages._stage_chart(
        candidate, "confirmation", _chart_frame(3), confirmed=True)

    assert chart is None and file_id == ""
    assert reservations == []
    assert candidate.metadata["chart_quality_block_reason"] == \
        "SETUP_FRAME_INSUFFICIENT_CONTEXT"
    assert candidate.metadata["chart_quality_valid_candles"] == 3
    assert candidate.metadata["chart_quality_min_candles"] == 90


def test_setup_chart_with_ninety_valid_candles_can_reserve(monkeypatch):
    import bot.messages_v7 as messages
    from bot import stage_artifacts

    candidate = _chart_candidate()
    seen = []

    def render_once(_sid, _stage, frame, renderer, **_kwargs):
        seen.append(len(frame))
        return renderer(frame), "", {}

    monkeypatch.setattr(stage_artifacts, "render_once", render_once)
    monkeypatch.setattr(messages, "generate_chart",
                        lambda frame, candidate, **kwargs: b"VALID-PNG")

    chart, file_id = messages._stage_chart(
        candidate, "alert", _chart_frame(90), confirmed=False)

    assert chart == b"VALID-PNG" and file_id == ""
    assert seen == [90]
