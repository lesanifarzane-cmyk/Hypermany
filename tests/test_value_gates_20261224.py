"""Owner rules 2026-12-24 («قوانین جدید») — value gates & scan-law basics.

Locks in the audit fixes:
  • position floors: BTC ≥ $1M, ETH ≥ $500k, XRP/SOL/DOGE/alts ≥ $300k;
  • cohort bar: ≥3 wallets & > $1M cumulative, or ≥2 wallets & cumulative
    ≥ the asset floor — dust ($4/$16) is never an alert;
  • 2h report rows need > $200k same-direction window volume; quiet windows
    get ONE "no significant volume" card; one general report per STANDARD
    UTC day boundary (Q4 answer — Tehran +3:30 dropped);
  • discovery screen: ≥ $100k traded within at most 3 trading days,
    official fills only (Q3 answer — win rate has precedence);
  • completed-volume baseline: trimmed mean (sharp moves >2× median out);
  • spot selection: Ourbit 24h volume ≥ $500k, NO upper cap (Q answer);
    spot channel brand = VSMS.
"""
from __future__ import annotations

from decimal import Decimal

import pandas as pd

from smart_money.aggregate import (
    ACTIVITY_WINDOW_MS,
    REPORT_MIN_SYMBOL_USD,
    activity_summary,
    cohort_value_qualifies,
    format_activity_quiet_fa,
    position_value_floor_usd,
)
from smart_money.aggregate_runtime import AggregateCoordinator
from smart_money.completed_volume import _trimmed_baseline_mean
from smart_money.discovery import CandidateHint, _screen_candidate
from smart_money.models import (
    EventOrigin,
    EventType,
    PositionEvent,
    PositionState,
    TradeStyle,
)
from smart_money.spot_hunter import SpotHunterConfig
from smart_money.store import SqlRadarStore


# ── 1. floors & cohort qualification ───────────────────────────────────────

def test_position_value_floors_match_asset_tiers():
    assert position_value_floor_usd("BTC") == 1_000_000.0
    assert position_value_floor_usd("BTCUSDT") == 1_000_000.0
    assert position_value_floor_usd("ETH") == 500_000.0
    assert position_value_floor_usd("ETHUSDT") == 500_000.0
    for alt in ("XRP", "SOL", "DOGE", "TRUMP", "PEPEUSDT"):
        assert position_value_floor_usd(alt) == 300_000.0


def test_cohort_value_gate_blocks_dust_and_allows_real_sizes():
    # Dust: three wallets × $16 — never an alert («۴ دلار اسمارت مانی است؟»).
    assert cohort_value_qualifies("TRUMP", 3, 48) is False
    assert cohort_value_qualifies("BTC", 3, 999_999) is False
    # ≥3 wallets & > $1M cumulative.
    assert cohort_value_qualifies("BTC", 3, 1_000_001) is True
    # ≥2 wallets & cumulative ≥ asset floor (valuable-position complement).
    assert cohort_value_qualifies("BTC", 2, 1_000_000) is True
    assert cohort_value_qualifies("ETH", 2, 500_000) is True
    assert cohort_value_qualifies("XRP", 2, 300_000) is True
    assert cohort_value_qualifies("XRP", 2, 299_999) is False
    assert cohort_value_qualifies("XRP", 1, 5_000_000) is False


# ── 2. activity window volume + report gates ──────────────────────────────

def _ev(*, event_id, wallet, event_time_ms, notional, direction="LONG",
        ev_type=EventType.OPEN, previous=Decimal("0"), new=Decimal("10")):
    return PositionEvent(
        event_id=event_id, event_type=ev_type, base_event_type=ev_type,
        origin=EventOrigin.LIVE, wallet=wallet, asset="BTC", market="PERP",
        direction=direction, style=TradeStyle.SWING,
        event_time_ms=event_time_ms, source_fill_id=event_id,
        position_id=f"p-{event_id}", previous_position_id="",
        parent_event_id="", previous_size=previous, new_size=new,
        entry_price=Decimal("100"), event_price=Decimal("101"),
        notional_usd=Decimal(str(notional)), leverage=Decimal("2"),
        closed_pnl=Decimal("0"), fee=Decimal("0"), recovered=False)


def test_activity_summary_accumulates_window_volume_per_side():
    start, end = 1_000 * ACTIVITY_WINDOW_MS, 1_001 * ACTIVITY_WINDOW_MS
    events = [
        _ev(event_id="a", wallet="0xa", event_time_ms=start + 10,
            notional=300_000),
        _ev(event_id="b", wallet="0xb", event_time_ms=start + 20,
            notional=150_000, ev_type=EventType.INCREASE),
        _ev(event_id="c", wallet="0xc", event_time_ms=start + 30,
            notional=400_000, direction="SHORT",
            ev_type=EventType.REVERSE, previous=Decimal("-5"),
            new=Decimal("-9")),
        # Out of window — must not count.
        _ev(event_id="d", wallet="0xd", event_time_ms=end + 5,
            notional=900_000),
    ]
    rows = activity_summary(events, start_ms=start, end_ms=end)
    assert len(rows) == 1
    row = rows[0]
    assert float(row["long_window_usd"]) == 450_000.0
    assert float(row["short_window_usd"]) == 400_000.0
    assert REPORT_MIN_SYMBOL_USD == 200_000.0


def test_quiet_card_states_no_significant_volume():
    text = format_activity_quiet_fa("۰۶:۰۰–۰۸:۰۰")
    assert "حجم بالایی در جهت لانگ و شورت" in text
    assert "VIVA-MON-SIGNALS" in text


def _window_bounds(now_ms):
    cur = (now_ms // ACTIVITY_WINDOW_MS) * ACTIVITY_WINDOW_MS
    return cur - ACTIVITY_WINDOW_MS, cur


def _coordinator(store):
    return AggregateCoordinator(store, bundle_loader=lambda _a: None,
                                details_enabled=True)


def test_global_activity_quiet_card_when_no_qualifying_volume(tmp_path):
    store = SqlRadarStore(tmp_path / "quiet.sqlite", use_postgres=False)
    coord = _coordinator(store)
    now = int(pd.Timestamp("2026-12-12 08:30:00", tz="UTC").timestamp() * 1000)
    coord._publish_global_activity([], selected_wallets={"0xa"},
                                   wallet_tiers={}, now_ms=now)
    row = store.claim_next_aggregate_outbox(now_ms=now + 1000)
    assert row is not None and row["kind"] == "ACTIVITY"
    assert "حجم بالایی" in row["payload_text"]
    # Nothing else queued for the same window (deduped).
    assert store.claim_next_aggregate_outbox(now_ms=now + 2000) is None


def test_global_activity_filters_symbols_below_200k(tmp_path):
    store = SqlRadarStore(tmp_path / "gate.sqlite", use_postgres=False)
    coord = _coordinator(store)
    now = int(pd.Timestamp("2026-12-12 08:30:00", tz="UTC").timestamp() * 1000)
    prev_start, cur_start = _window_bounds(now)
    # One dust entry ($50k < $200k) — must NOT produce a symbol row.
    store.events_between = lambda **kw: [
        _ev(event_id="dust", wallet="0xa",
            event_time_ms=prev_start + 60_000, notional=50_000)]
    coord._publish_global_activity([], selected_wallets={"0xa"},
                                   wallet_tiers={}, now_ms=now)
    row = store.claim_next_aggregate_outbox(now_ms=now + 1000)
    assert row is not None
    assert "حجم بالایی" in row["payload_text"]
    assert "BTCUSDT" not in row["payload_text"]


def test_global_activity_reports_symbols_over_200k(tmp_path):
    store = SqlRadarStore(tmp_path / "rep.sqlite", use_postgres=False)
    coord = _coordinator(store)
    now = int(pd.Timestamp("2026-12-12 08:30:00", tz="UTC").timestamp() * 1000)
    prev_start, _ = _window_bounds(now)
    store.events_between = lambda **kw: [
        _ev(event_id="big", wallet="0xa",
            event_time_ms=prev_start + 60_000, notional=300_000)]
    coord._publish_global_activity([], selected_wallets={"0xa"},
                                   wallet_tiers={}, now_ms=now)
    row = store.claim_next_aggregate_outbox(now_ms=now + 1000)
    assert row is not None
    assert "BTCUSDT" in row["payload_text"]
    assert "حجم بالایی" not in row["payload_text"]


def test_global_activity_first_window_after_utc_midnight_is_general(tmp_path):
    store = SqlRadarStore(tmp_path / "gen.sqlite", use_postgres=False)
    coord = _coordinator(store)
    # Q4 answer (owner 2026-12-24): the general report follows the
    # STANDARD/GLOBAL UTC day — the first window after the UTC boundary
    # closes at 02:00 UTC (prev_start = 00:00 UTC), regardless of the
    # Tehran hour.  Its recap covers the previous full UTC day.
    now = int(pd.Timestamp("2026-12-13 02:00:00", tz="UTC").timestamp() * 1000) + 60_000
    prev_start, _ = _window_bounds(now)
    assert prev_start == int(
        pd.Timestamp("2026-12-13 00:00:00", tz="UTC").timestamp() * 1000)
    store.events_between = lambda **kw: [
        _ev(event_id="day", wallet="0xa",
            event_time_ms=int(kw.get("start_ms", prev_start)) + 60_000,
            notional=300_000)]
    coord._publish_global_activity([], selected_wallets={"0xa"},
                                   wallet_tiers={}, now_ms=now)
    row = store.claim_next_aggregate_outbox(now_ms=now + 1000)
    assert row is not None
    assert "گزارش کلی روز" in row["payload_text"]
    assert "BTCUSDT" in row["payload_text"]


# ── 3. discovery $100k/day screen ──────────────────────────────────────────

class _FillClient:
    def __init__(self, rows):
        self.rows = rows

    def user_fills(self, *args, **kwargs):
        return list(self.rows)


def test_screen_rejects_wallet_below_100k_3d_volume():
    now = 2_000_000_000_000
    # Two tiny closes: $200 total → far below the owner's ≥$100k-within-
    # -3-trading-days floor (Q3 answer, 2026-12-24).
    rows = [
        {"coin": "SOL", "side": "B", "sz": "1", "px": "100",
         "startPosition": "0", "time": now - 3_000, "tid": 1},
        {"coin": "SOL", "side": "A", "sz": "1", "px": "100",
         "startPosition": "1", "time": now - 1_000, "tid": 2},
    ]
    result = _screen_candidate(
        CandidateHint("0xdead", 1.0), _FillClient(rows), now_ms=now,
        minimum_closed_trades=1, minimum_altcoin_ratio=0.0,
        minimum_unique_altcoins=0)
    assert result["passed"] is False
    assert any(r.startswith("SCREEN_LOW_3D_VOLUME")
               for r in result["evidence"]["reasons"])
    assert result["evidence"]["volume_3d_usd"] < 100_000.0


def test_screen_accepts_wallet_at_100k_within_3_days():
    now = 2_000_000_000_000
    # $400k traded within the 3-day window (even in a single day — the
    # screen is a window sum, not a per-day average; Q3 answer).
    rows = [
        {"coin": "SOL", "side": "B", "sz": "2", "px": "100000",
         "startPosition": "0", "time": now - 3_000, "tid": 1},
        {"coin": "SOL", "side": "A", "sz": "2", "px": "100000",
         "startPosition": "2", "time": now - 1_000, "tid": 2},
    ]
    result = _screen_candidate(
        CandidateHint("0xdead", 1.0), _FillClient(rows), now_ms=now,
        minimum_closed_trades=1, minimum_altcoin_ratio=0.0,
        minimum_unique_altcoins=0)
    assert result["passed"] is True, result["evidence"]["reasons"]
    assert result["evidence"]["volume_3d_usd"] >= 100_000.0


def test_screen_rejects_wallet_whose_volume_sits_outside_3d_window():
    now = 2_000_000_000_000
    # $400k traded 4 days ago — outside the 3-day window → rejected.
    rows = [
        {"coin": "SOL", "side": "B", "sz": "2", "px": "100000",
         "startPosition": "0", "time": now - 4 * 86_400_000 - 3_000,
         "tid": 1},
        {"coin": "SOL", "side": "A", "sz": "2", "px": "100000",
         "startPosition": "2", "time": now - 4 * 86_400_000 - 1_000,
         "tid": 2},
    ]
    result = _screen_candidate(
        CandidateHint("0xdead", 1.0), _FillClient(rows), now_ms=now,
        minimum_closed_trades=1, minimum_altcoin_ratio=0.0,
        minimum_unique_altcoins=0)
    assert result["passed"] is False
    assert any(r.startswith("SCREEN_LOW_3D_VOLUME")
               for r in result["evidence"]["reasons"])


# ── 4. completed-volume baseline (same-exchange, pump-proof) ──────────────

def test_trimmed_baseline_mean_excludes_sharp_moves():
    quiet = [100.0] * 95
    pump = quiet + [50_000.0]  # a single sharp spike
    mean = _trimmed_baseline_mean(pump)
    assert abs(mean - 100.0) < 1.0  # spike never drags the average up
    assert _trimmed_baseline_mean([]) == 0.0
    assert _trimmed_baseline_mean([0.0, 0.0]) == 0.0
    # Sustained growth keeps a sane baseline (no crash to ~0).
    ramp = [float(v) for v in range(1, 97)]
    assert _trimmed_baseline_mean(ramp) > 0


# ── 5. spot selection floor + VSMS brand ───────────────────────────────────

def test_spot_selection_requires_500k_ourbit_volume_no_cap():
    # Owner 2026-12-24 answers: ≥$500k 24h volume, NO upper cap —
    # replaces the $1M floors (floor-only selection).
    cfg = SpotHunterConfig()
    assert cfg.ourbit_min_24h_usd == 500_000.0
    assert cfg.min_global_vol_usd == 500_000.0


def test_spot_card_footer_uses_vsms_brand():
    import inspect
    import smart_money.spot_hunter as sh
    source = inspect.getsource(sh)
    assert "<b>VSMS</b>" in source
    assert "Viva Smart Money Spot" in source
