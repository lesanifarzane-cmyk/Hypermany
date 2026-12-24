"""Durable coordinator and outbox worker for Smart Money → ALBROX trades.

Responsibilities are intentionally split from ``smart_money/runtime.py``:
- ``AggregateCoordinator.step()`` monitors open positions, persisted position
  events, and closed market candles.  It creates/updates durable trade rows in
  ``smart_money_aggregate_trades`` and queues idempotent outbox rows when
  ``publication_ready`` is true.
- ``AggregateOutboxWorker`` drains ``smart_money_aggregate_outbox`` using the
  already-verified Telegram publishers, never calling Telegram when the
  existing publication gate is closed.
"""
from __future__ import annotations

import copy
import hashlib
import logging
import threading
import time
from dataclasses import dataclass, field, is_dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Iterable, Mapping
from zoneinfo import ZoneInfo

from smart_money.aggregate import (
    ACTIVITY_WINDOW_MS,
    FRESH_ENTRY_MAX_DEVIATION,
    FRESH_POSITION_MAX_AGE_MS,
    MIN_COHORT_WALLETS,
    OPPOSITE_MOVE_THRESHOLD,
    REPORT_MIN_SYMBOL_USD,
    OpenCohort,
    activity_summary,
    closes_direction,
    cohort_value_qualifies,
    direction_of_size,
    format_activity_quiet_fa,
    format_aggregate_trade_fa,
    format_chart_caption,
    format_exit_fa,
    format_global_activity_pages_fa,
    format_symbol_activity_fa,
    format_tp_hit_fa,
    is_fresh_position,
    open_cohorts,
    reference_prices,
    reversal_move_reached,
    same_direction_entry_or_add,
    symbol_continuation_summary,
    trade_public_code,
)
from smart_money.albrox import (
    SM_BE_BUFFER_PCT,
    SM_REVERSAL_MONITOR_TF,
    AggregateCandidate,
    build_best_candidate,
    detect_reversal_candle,
    fetch_monitor_candles,
    fetch_smart_money_bundle,
    render_viva_chart,
)
from smart_money.models import PositionState, decimal_value
from smart_money.selection import TIER_A_ALT_CORE, TIER_B_PROVEN_CRYPTO
from smart_money.store import SqlRadarStore
from smart_money.tiers import DIAMOND, GOLD, SILVER, wallet_tier

logger = logging.getLogger(__name__)
_IRAN = ZoneInfo("Asia/Tehran")
_REPLY_KINDS = frozenset({
    "SYMBOL_ACTIVITY",
    "AGGREGATE_TP1",
    "AGGREGATE_TP2",
    "AGGREGATE_EXIT",
})
# Owner rule 2026-12-19 (domino threading): TP hits carry NO charts — only the
# final result chart is rendered. Legacy/manual TP rows may still hold charts;
# when they do, keep them threaded under the trade's chart thread.
_CHART_REPLY_KINDS = frozenset({
    "AGGREGATE_TP1",
    "AGGREGATE_TP2",
    "AGGREGATE_EXIT",
})
_GLOBAL_CHART_BUDGET_KEY = "__GLOBAL__"
_LINK_TO_CHART_LABEL = "📊 مشاهده چارت در VIVASMC-Chanel"
_LINK_TO_SIGNAL_LABEL = "🔗 مشاهده سیگنال در VIVA-MON-SIGNALS"


def _with_fields(obj, **updates):
    if is_dataclass(obj) and not isinstance(obj, type):
        return replace(obj, **updates)
    cloned = copy.copy(obj)
    for k, v in updates.items():
        setattr(cloned, k, v)
    return cloned


def _now_ms() -> int:
    return int(time.time() * 1000)


def _window_start(now_ms: int, size_ms: int = ACTIVITY_WINDOW_MS) -> int:
    return int(now_ms) // int(size_ms) * int(size_ms)


def _window_label(start_ms: int, end_ms: int) -> str:
    try:
        tz = _IRAN
        a = datetime.fromtimestamp(start_ms / 1000.0, timezone.utc).astimezone(tz)
        b = datetime.fromtimestamp(end_ms / 1000.0, timezone.utc).astimezone(tz)
        return f"{a.strftime('%H:%M')}–{b.strftime('%H:%M')} IRST"
    except Exception:
        return "2h"


def _candle_ms(value) -> int:
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        raw = int(value)
        return raw if raw >= 10**11 else raw * 1000
    try:
        ts = getattr(value, "timestamp", None)
        if callable(ts):
            return int(float(ts()) * 1000)
    except Exception:
        pass
    try:
        text = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except Exception:
        return 0


def _timeframe_step_ms(timeframe: str) -> int:
    return {"1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}.get(
        str(timeframe or "").lower(), 3_600_000)


def _closed_candles_after(bundle, timeframe: str, after_ms: int,
                          *, now_ms: int) -> list[dict[str, Any]]:
    frame = bundle.get(timeframe) if bundle is not None and hasattr(bundle, "get") else None
    if frame is None or getattr(frame, "empty", True):
        return []
    step_ms = _timeframe_step_ms(timeframe)
    rows: list[dict[str, Any]] = []
    for _, row in frame.iterrows():
        stamp = _candle_ms(row.get("timestamp"))
        if stamp <= int(after_ms):
            continue
        # Only inspect candles whose full bar has closed; skip the forming bar.
        if now_ms > 0 and stamp + step_ms > int(now_ms):
            continue
        rows.append({
            "timestamp_ms": stamp,
            "open": float(row.get("open", 0) or 0),
            "high": float(row.get("high", 0) or 0),
            "low": float(row.get("low", 0) or 0),
            "close": float(row.get("close", 0) or 0),
        })
    rows.sort(key=lambda item: item["timestamp_ms"])
    return rows


def _latest_closed_ms(bundle, timeframe: str, *, now_ms: int = 0) -> int:
    candles = _closed_candles_after(bundle, timeframe, 0, now_ms=now_ms)
    return candles[-1]["timestamp_ms"] if candles else 0


_MARK_PRICE_MAX_AGE_MS = 10 * 60 * 1000


def _bundle_price(bundle) -> float:
    if bundle is None:
        return 0.0
    ticker = getattr(bundle, "ticker", None) or {}
    for key in ("live_price", "last_price", "price", "close", "mark_price"):
        try:
            value = float(ticker.get(key) or 0)
            if value > 0:
                return value
        except Exception:
            continue
    for tf in ("1h", "4h", "1d"):
        frame = bundle.get(tf) if hasattr(bundle, "get") else None
        if frame is not None and not getattr(frame, "empty", True):
            try:
                value = float(frame["close"].iloc[-1])
                if value > 0:
                    return value
            except Exception:
                continue
    return 0.0


def _resolve_live_price(
    asset: str, bundle, open_positions: Mapping[str, Any] | list[Any] | tuple[Any, ...] | None,
    *, market: str = "PERP", now_ms: int = 0,
) -> float:
    """Resolve the freshest safe live price for anchoring Entry 1.

    Priority:
      1. ``bundle.ticker["live_price"]`` (live Ourbit contract ticker).
      2. Freshest ``open_positions`` ``mark_price`` for ``(asset, market)``
         updated within 10 minutes (ignoring stale baseline rows), within 5%
         of the latest closed candle.
      3. ``_bundle_price(bundle)`` (latest closed candle close).
    """
    ticker = getattr(bundle, "ticker", None) or {} if bundle is not None else {}
    try:
        lp = float(ticker.get("live_price") or 0)
        if lp > 0:
            return lp
    except Exception:
        pass
    ref_close = _bundle_price(bundle)
    items = (list(open_positions.values()) if isinstance(open_positions, Mapping)
             else list(open_positions or ()))
    want_asset = str(asset or "").upper()
    want_market = str(market or "PERP").upper()
    best_ts = 0
    best_px = 0.0
    for pos in items:
        try:
            if isinstance(pos, Mapping):
                p_asset = str(pos.get("asset") or pos.get("coin") or "").upper()
                p_market = str(pos.get("market") or "PERP").upper()
                px = float(pos.get("mark_price") or 0)
                ts = int(pos.get("updated_at_ms") or 0)
            else:
                p_asset = str(getattr(pos, "asset", "") or "").upper()
                p_market = str(getattr(pos, "market", "PERP") or "PERP").upper()
                px = float(getattr(pos, "mark_price", 0) or 0)
                ts = int(getattr(pos, "updated_at_ms", 0) or 0)
        except Exception:
            continue
        if p_asset != want_asset or p_market != want_market or px <= 0:
            continue
        if now_ms > 0 and (ts <= 0 or (now_ms - ts) > _MARK_PRICE_MAX_AGE_MS):
            continue
        if ts >= best_ts:
            best_ts = ts
            best_px = px
    if best_px > 0 and (ref_close <= 0 or abs(best_px - ref_close) / ref_close <= 0.20):
        return best_px
    return ref_close


def _freeze_ladder_stop(ladder: Mapping[str, Any]) -> dict[str, Any]:
    """Return a copy of ``ladder`` with ``trail_stops`` locked to ``original_sl``."""
    copy_ladder = copy.deepcopy(dict(ladder or {}))
    orig = float(copy_ladder.get("original_sl")
                 or copy_ladder.get("current_sl") or 0.0)
    if orig > 0:
        copy_ladder["original_sl"] = orig
        copy_ladder["current_sl"] = orig
        count = len(copy_ladder.get("trail_stops")
                    or copy_ladder.get("targets") or ())
        if count > 0:
            copy_ladder["trail_stops"] = [orig] * count
    return copy_ladder


def _candidate_snapshot(aggregate: AggregateCandidate) -> dict[str, Any]:
    c = aggregate.candidate
    return {
        "signal_id": str(getattr(c, "signal_id", "") or ""),
        "symbol": str(getattr(c, "symbol", "") or ""),
        "style": str(getattr(c, "style", "") or "SWING"),
        "market": copy.deepcopy(getattr(c, "market", None) or {}),
        "direction": str(getattr(c, "direction", "") or ""),
        "score": int(getattr(c, "score", 0) or 0),
        "setup_code": str(getattr(c, "setup_code", "") or "ALBROX"),
        "setup_name": str(getattr(c, "setup_name", "") or "ALBROX"),
        "pattern_name": aggregate.pattern_name,
        "trigger_timeframe": aggregate.trigger_timeframe,
        "entry_zone_bottom": float(getattr(c, "entry_zone_bottom", 0) or 0),
        "entry_zone_top": float(getattr(c, "entry_zone_top", 0) or 0),
        "planned_entry": float(getattr(c, "planned_entry", 0) or 0),
        "sl": float(getattr(c, "sl", 0) or 0),
        "tp1": float(getattr(c, "tp1", 0) or 0),
        "tp2": float(getattr(c, "tp2", 0) or 0),
        "rr_tp1": float(getattr(c, "rr_tp1", 0) or 0),
        "rr_tp2": float(getattr(c, "rr_tp2", 0) or 0),
        "bias": str(getattr(c, "bias", "") or ""),
        "metadata": copy.deepcopy(getattr(c, "metadata", {}) or {}),
    }


def _reconstruct_aggregate_from_trade(trade: Mapping[str, Any],
                                      bundle) -> AggregateCandidate | None:
    """Rebuild a renderable ``AggregateCandidate`` from persisted trade JSON."""
    if bundle is None:
        return None
    snap = trade.get("candidate") or {}
    try:
        from analysis.models import SignalCandidate
        entry = float(decimal_value(snap.get("planned_entry")
                                    or trade.get("planned_entry")))
        stop = float(decimal_value(snap.get("sl") or trade.get("stop_price")))
        targets = tuple(float(decimal_value(x)) for x in (trade.get("targets") or ()))
        if entry <= 0 or stop <= 0:
            return None
        tp1 = float(snap.get("tp1") or (targets[0] if targets else entry))
        tp2 = float(snap.get("tp2") or (targets[-1] if targets else tp1))
        risk = abs(entry - stop) or 1.0
        direction = str(trade.get("direction") or snap.get("direction") or "LONG").upper()
        timeframe = str(trade.get("trigger_timeframe")
                        or snap.get("trigger_timeframe") or "4h").lower()
        symbol = str(snap.get("symbol") or f"{trade.get('asset', '')}USDT")
        meta_copy = copy.deepcopy(snap.get("metadata") or {})
        style = str(snap.get("style") or meta_copy.get("aggregate_style")
                    or ("SCALP" if timeframe == "1h" else "SWING")).upper()
        market_copy = copy.deepcopy(snap.get("market") or {})
        if not isinstance(market_copy, dict) or not market_copy.get("venue"):
            venue = str(meta_copy.get("smart_money_ohlcv_source") or "OURBIT").upper()
            market_copy = {"venue": venue, "asset_class": "CRYPTO"}
        if not meta_copy.get("aggregate_tier_label") and trade.get("tier_counts"):
            from smart_money.aggregate import cohort_tier_label
            meta_copy["aggregate_tier_label"] = cohort_tier_label(trade.get("tier_counts"))
        candidate = SignalCandidate(
            signal_id=str(snap.get("signal_id") or trade.get("trade_id") or ""),
            symbol=symbol, style=style,
            setup_code=str(snap.get("setup_code") or "ALBROX"),
            setup_name=str(snap.get("setup_name") or "ALBROX"),
            strategy_fa="ALBROX", direction=direction,
            score=int(snap.get("score") or 0), status="CONFIRMED",
            entry_zone_bottom=float(decimal_value(
                snap.get("entry_zone_bottom") or trade.get("entry_low") or entry)),
            entry_zone_top=float(decimal_value(
                snap.get("entry_zone_top") or trade.get("entry_high") or entry)),
            planned_entry=entry, sl=stop, tp1=tp1, tp2=tp2,
            rr_tp1=abs(tp1 - entry) / risk, rr_tp2=abs(tp2 - entry) / risk,
            bias=str(snap.get("bias")
                     or ("BULLISH" if direction == "LONG" else "BEARISH")),
            trigger_timeframe=timeframe, market=market_copy,
            metadata=meta_copy,
        )
        return AggregateCandidate(
            candidate=candidate, trigger_timeframe=timeframe,
            pattern_name=str(trade.get("pattern_name") or "ALBROX"),
            stop_price=stop, targets=targets,
            ladder=copy.deepcopy(trade.get("ladder") or {}),
            bundle=bundle, score_key=(int(candidate.score or 0), 0, 0, 0, 0),
        )
    except Exception:
        return None


def _effective_position_id(pos: PositionState) -> str:
    pid = str(getattr(pos, "position_id", "") or "")
    if pid:
        return pid
    wallet = str(getattr(pos, "wallet", "") or "").strip().lower()
    return f"{wallet}:{int(getattr(pos, 'opened_at_ms', 0) or 0)}"


def _member_position_is_open(
    wallet: str, position_id: str, asset: str, market: str, direction: str,
    position_map: Mapping[tuple[str, str, str], PositionState],
) -> bool:
    pos = position_map.get((str(wallet).lower(), str(asset), str(market).upper()))
    if pos is None or not getattr(pos, "is_open", False):
        return False
    if direction_of_size(getattr(pos, "signed_size", 0)) != str(direction).upper():
        return False
    pid = str(position_id or "")
    pos_pid = _effective_position_id(pos)
    if pid and pos_pid and pos_pid != pid:
        return False
    return True


def _trade_member_pairs(trade: Mapping[str, Any]) -> list[tuple[str, str]]:
    wallets = [str(w).strip().lower() for w in (trade.get("wallets") or ())]
    pids = [str(p or "") for p in (trade.get("position_ids") or ())]
    if len(pids) < len(wallets):
        pids.extend([""] * (len(wallets) - len(pids)))
    return [(w, pid) for w, pid in zip(wallets, pids) if w]


def _cohort_still_open_counts(
    trade: Mapping[str, Any],
    position_map: Mapping[tuple[str, str, str], PositionState],
    *, qualified_wallets: set[str] | None,
) -> tuple[int, int]:
    """Return ``(still_open_original_members, fresh_open_qualified_wallets)``."""
    asset = str(trade.get("asset") or "")
    market = str(trade.get("market") or "PERP").upper()
    direction = str(trade.get("direction") or "").upper()
    members = _trade_member_pairs(trade)
    member_set = {(w, pid) for w, pid in members}
    member_wallets_no_pid = {w for w, pid in members if not pid}

    still_open = sum(
        1 for w, pid in members
        if _member_position_is_open(w, pid, asset, market, direction, position_map)
    )
    fresh_wallets: set[str] = set()
    for (w, pos_asset, pos_market), pos in position_map.items():
        if pos_asset != asset or pos_market != market:
            continue
        if not getattr(pos, "is_open", False):
            continue
        if direction_of_size(getattr(pos, "signed_size", 0)) != direction:
            continue
        if qualified_wallets is not None and w not in qualified_wallets:
            continue
        pid = _effective_position_id(pos)
        if (w, pid) in member_set or w in member_wallets_no_pid:
            continue
        fresh_wallets.add(w)
    return still_open, len(fresh_wallets)


def _wallet_exit_event(
    events: Iterable[Any], trade: Mapping[str, Any], *, after_ms: int = 0
) -> dict[str, Any] | None:
    """Return earliest event where a member wallet closes/reverses out of trade."""
    direction = str(trade.get("direction") or "").upper()
    market = str(trade.get("market") or "PERP").upper()
    members = dict(_trade_member_pairs(trade))
    earliest: dict[str, Any] | None = None
    for event in events or ():
        when = int(getattr(event, "event_time_ms", 0) or 0)
        if when <= int(after_ms):
            continue
        wallet = str(getattr(event, "wallet", "") or "").strip().lower()
        if wallet not in members:
            continue
        if str(getattr(event, "market", "PERP") or "PERP").upper() != market:
            continue
        member_pid = members[wallet]
        ev_pid = str(getattr(event, "position_id", "") or "")
        ev_prev_pid = str(getattr(event, "previous_position_id", "") or "")
        if member_pid and ev_pid and ev_pid != member_pid and ev_prev_pid != member_pid:
            continue
        if not closes_direction(event, direction):
            continue
        price = float(decimal_value(getattr(event, "event_price", 0)))
        if earliest is None or when < earliest["time_ms"]:
            earliest = {
                "reason": "WALLET_EXIT",
                "wallet": wallet,
                "time_ms": when,
                "price": price,
                "event_id": str(getattr(event, "event_id", "") or ""),
            }
    return earliest


def _wallet_exit_from_positions(
    trade: Mapping[str, Any],
    position_map: Mapping[tuple[str, str, str], PositionState],
    *, now_ms: int, fallback_price: float = 0.0,
) -> dict[str, Any] | None:
    """Fallback exit detection when a member position vanished without an event."""
    asset = str(trade.get("asset") or "")
    market = str(trade.get("market") or "PERP").upper()
    direction = str(trade.get("direction") or "").upper()
    for wallet, pid in _trade_member_pairs(trade):
        if not _member_position_is_open(
                wallet, pid, asset, market, direction, position_map):
            pos = position_map.get((wallet, asset, market))
            stamp = int(getattr(pos, "updated_at_ms", 0) or 0) if pos else 0
            price = (float(decimal_value(getattr(pos, "mark_price", 0)))
                     if pos else 0.0) or float(fallback_price or 0.0)
            return {
                "reason": "WALLET_EXIT",
                "wallet": wallet,
                "time_ms": stamp if stamp > int(trade.get("created_at_ms") or 0) else now_ms,
                "price": price,
                "event_id": "POSITION_SNAPSHOT_EXIT",
            }
    return None


def _fmt_short_usd(value: float) -> str:
    val = abs(float(value or 0.0))
    if val >= 1_000_000.0:
        return f"${val / 1_000_000.0:.2f}M"
    if val >= 1_000.0:
        return f"${val / 1_000.0:.0f}K"
    return f"${val:.0f}"


def _position_notional_usd(pos: Any) -> float:
    if pos is None:
        return 0.0
    try:
        pval = abs(float(decimal_value(getattr(pos, "position_value", 0))))
        if pval > 0:
            return pval
        sz = abs(float(decimal_value(getattr(pos, "signed_size", 0))))
        px = (float(decimal_value(getattr(pos, "mark_price", 0)))
              or float(decimal_value(getattr(pos, "entry_price", 0))))
        return sz * px if sz > 0 and px > 0 else 0.0
    except Exception:
        return 0.0


def _event_closed_notional_usd(event: Any) -> float:
    try:
        prev_sz = abs(float(decimal_value(getattr(event, "previous_size", 0))))
        ev_px = float(decimal_value(getattr(event, "event_price", 0)))
        en_px = float(decimal_value(getattr(event, "entry_price", 0)))
        best = max(prev_sz * ev_px if ev_px > 0 else 0.0,
                   prev_sz * en_px if en_px > 0 else 0.0)
        if best > 0:
            return best
        return abs(float(decimal_value(getattr(event, "notional_usd", 0))))
    except Exception:
        return 0.0


def _event_opened_notional_usd(event: Any, target_direction: str) -> float:
    try:
        ev_px = float(decimal_value(getattr(event, "event_price", 0)))
        new_sz = abs(float(decimal_value(getattr(event, "new_size", 0))))
        prev_sz = abs(float(decimal_value(getattr(event, "previous_size", 0))))
        ev_type = str(getattr(getattr(event, "base_event_type", ""), "value",
                              getattr(event, "base_event_type", ""))).upper()
        if direction_of_size(getattr(event, "new_size", 0)) != target_direction:
            return 0.0
        if ev_type == "REVERSE":
            # Only the newly opened opposite leg (not the closed old leg).
            return new_sz * ev_px if (new_sz > 0 and ev_px > 0) else 0.0
        if ev_type == "OPEN":
            return max(
                new_sz * ev_px if (new_sz > 0 and ev_px > 0) else 0.0,
                abs(float(decimal_value(getattr(event, "notional_usd", 0)))),
            )
        if ev_type == "INCREASE":
            delta = max(0.0, new_sz - prev_sz)
            return max(
                delta * ev_px if (delta > 0 and ev_px > 0) else 0.0,
                abs(float(decimal_value(getattr(event, "notional_usd", 0)))),
            )
        return 0.0
    except Exception:
        return 0.0


def _trade_effective_entry(trade: Mapping[str, Any], ladder: Mapping[str, Any]) -> float:
    cand = trade.get("candidate") if isinstance(trade.get("candidate"), Mapping) else {}
    meta = cand.get("metadata") if isinstance(cand.get("metadata"), Mapping) else {}
    for raw in (
        ladder.get("effective_entry"),
        meta.get("aggregate_entry_1"),
        ladder.get("entry"),
        trade.get("planned_entry"),
    ):
        val = float(decimal_value(raw))
        if val > 0:
            return val
    return 0.0


def _position_map_mark_price(
    asset: str, market: str,
    position_map: Mapping[tuple[str, str, str], PositionState],
) -> float:
    best_ts = -1
    best_px = 0.0
    for (_, p_asset, p_market), pos in (position_map or {}).items():
        if p_asset != asset or p_market != market or not getattr(pos, "is_open", False):
            continue
        px = float(decimal_value(getattr(pos, "mark_price", 0)))
        if px <= 0:
            sz = abs(float(decimal_value(getattr(pos, "signed_size", 0))))
            pv = abs(float(decimal_value(getattr(pos, "position_value", 0))))
            px = (pv / sz) if (sz > 0 and pv > 0) else 0.0
        ts = int(getattr(pos, "updated_at_ms", 0) or 0)
        if px > 0 and ts >= best_ts:
            best_ts = ts
            best_px = px
    return best_px


def _update_member_notionals(
    trade: Mapping[str, Any],
    ladder: dict[str, Any],
    position_map: Mapping[tuple[str, str, str], PositionState],
) -> tuple[dict[str, float], bool]:
    """Load & lazily backfill per-member entry notionals inside ``ladder``."""
    raw = ladder.get("member_notionals")
    notionals: dict[str, float] = {}
    if isinstance(raw, Mapping):
        for w, v in raw.items():
            try:
                fv = float(v or 0.0)
                if fv > 0:
                    notionals[str(w).strip().lower()] = fv
            except (TypeError, ValueError):
                continue
    cand = trade.get("candidate") if isinstance(trade.get("candidate"), Mapping) else {}
    meta = cand.get("metadata") if isinstance(cand.get("metadata"), Mapping) else {}
    meta_raw = meta.get("member_notionals")
    if isinstance(meta_raw, Mapping):
        for w, v in meta_raw.items():
            wl = str(w).strip().lower()
            if wl not in notionals:
                try:
                    fv = float(v or 0.0)
                    if fv > 0:
                        notionals[wl] = fv
                except (TypeError, ValueError):
                    continue
    changed = False
    asset = str(trade.get("asset") or "")
    market = str(trade.get("market") or "PERP").upper()
    direction = str(trade.get("direction") or "").upper()
    for wallet, pid in _trade_member_pairs(trade):
        if wallet in notionals and notionals[wallet] > 0:
            continue
        if _member_position_is_open(wallet, pid, asset, market, direction, position_map):
            pos = position_map.get((wallet, asset, market))
            nv = _position_notional_usd(pos)
            if nv > 0:
                notionals[wallet] = round(nv, 2)
                changed = True
    if changed:
        ladder["member_notionals"] = dict(notionals)
    return notionals, changed


def evaluate_wallet_exit_policy(
    trade: Mapping[str, Any],
    ladder: dict[str, Any],
    *,
    events: Iterable[Any],
    position_map: Mapping[tuple[str, str, str], PositionState],
    selected_wallets: set[str] | None,
    now_ms: int,
    reference_price: float = 0.0,
    min_exit_count: int = 3,
    profit_floor_pct: float = 0.0035,
    whale_single_exit_usd: float = 3_000_000.0,
    whale_flip_opposite_usd: float = 5_000_000.0,
    whale_flip_exit_usd: float = 1_000_000.0,
    flip_window_ms: int = 1_800_000,
) -> tuple[dict[str, Any] | None, bool, bool]:
    """Apply the 4-tier WALLET_EXIT & whale-flip policy to an OPEN trade.

    Returns ``(decision_or_none, ladder_mutated, saw_new_member_exit)``.
    Precedence:
      1. ``WHALE_FLIP``: opposite open/add totaling ``> $5M`` (1+ selected
         wallets) AND simultaneous (``<= 30m``) same-direction exit ``>= $1M``
         (cohort member priority, else any selected wallet) — even at loss.
      2. ``WHALE_EXIT``: single cohort member exit ``> $3M`` — even at loss.
      3. ``WALLET_EXIT`` (consensus): ``>= 3`` cohort members exited — even at loss.
      4. ``WALLET_EXIT`` (profit): ``>= 1`` cohort member exited AND current
         price PnL vs effective entry ``>= +0.35%``.
    """
    asset = str(trade.get("asset") or "")
    market = str(trade.get("market") or "PERP").upper()
    direction = str(trade.get("direction") or "").upper()
    opp_direction = "SHORT" if direction == "LONG" else ("LONG" if direction == "SHORT" else "")
    created_at = int(trade.get("created_at_ms") or 0)
    members = dict(_trade_member_pairs(trade))
    member_set = set(members.keys())
    allowed_selected = (
        {str(w).strip().lower() for w in selected_wallets if str(w).strip()}
        if selected_wallets is not None else None
    )

    member_notionals, backfill_changed = _update_member_notionals(trade, ladder, position_map)
    # Persist legacy backfill immediately only when a whale-sized position
    # (>= 50% of flip exit threshold) is discovered; small backfills ride
    # along on the next real ladder write so quiet ticks stay write-free.
    whale_floor = max(100_000.0, float(whale_flip_exit_usd) * 0.5)
    mutated = bool(
        backfill_changed and any(v >= whale_floor for v in member_notionals.values())
    )
    exited_raw = ladder.get("exited_member_wallets")
    exited_members: dict[str, dict[str, Any]] = {}
    if isinstance(exited_raw, Mapping):
        for w, info in exited_raw.items():
            if isinstance(info, Mapping):
                exited_members[str(w).strip().lower()] = dict(info)

    flow_raw = ladder.get("recent_whale_flow")
    opp_flow: list[dict[str, Any]] = []
    exit_flow: list[dict[str, Any]] = []
    if isinstance(flow_raw, Mapping):
        opp_flow = [dict(x) for x in (flow_raw.get("opp") or ()) if isinstance(x, Mapping)]
        exit_flow = [dict(x) for x in (flow_raw.get("exit") or ()) if isinstance(x, Mapping)]

    seen_opp_ids = {str(x.get("eid") or "") for x in opp_flow if x.get("eid")}
    seen_exit_ids = {str(x.get("eid") or "") for x in exit_flow if x.get("eid")}
    new_member_exit = False
    new_exit_price = 0.0
    new_exit_time_ms = 0
    new_exit_from_event = False
    flow_mutated = False
    flow_track_floor = max(100_000.0, min(whale_flip_exit_usd * 0.25, 250_000.0))

    sorted_events = sorted(
        (events or ()),
        key=lambda e: int(getattr(e, "event_time_ms", 0) or 0),
    )
    for ev in sorted_events:
        when = int(getattr(ev, "event_time_ms", 0) or 0)
        if when <= created_at:
            continue
        if str(getattr(ev, "market", "PERP") or "PERP").upper() != market:
            continue
        ev_asset = str(getattr(ev, "asset", "") or "")
        if ev_asset and asset and ev_asset != asset:
            continue
        wallet = str(getattr(ev, "wallet", "") or "").strip().lower()
        if not wallet:
            continue
        ev_id = str(getattr(ev, "event_id", "") or f"{wallet}:{when}")
        ev_px = float(decimal_value(getattr(ev, "event_price", 0)))
        in_selected = (allowed_selected is None or wallet in allowed_selected or wallet in member_set)

        # Track same-direction exits (member + selected whale exits).
        if closes_direction(ev, direction):
            ev_notional = max(_event_closed_notional_usd(ev), member_notionals.get(wallet, 0.0))
            if wallet in members:
                member_pid = members[wallet]
                ev_pid = str(getattr(ev, "position_id", "") or "")
                ev_prev_pid = str(getattr(ev, "previous_position_id", "") or "")
                pid_ok = (not member_pid or not ev_pid
                          or ev_pid == member_pid or ev_prev_pid == member_pid)
                if pid_ok and wallet not in exited_members:
                    exited_members[wallet] = {
                        "time_ms": when,
                        "price": ev_px,
                        "notional_usd": round(ev_notional, 2),
                        "event_id": ev_id,
                    }
                    mutated = True
                    new_member_exit = True
                    if ev_px > 0 and (new_exit_time_ms == 0 or when <= new_exit_time_ms):
                        new_exit_price = ev_px
                        new_exit_time_ms = when
                        new_exit_from_event = True
            if in_selected and ev_notional >= flow_track_floor and ev_id not in seen_exit_ids:
                exit_flow.append({
                    "eid": ev_id, "w": wallet, "t": when, "p": ev_px,
                    "usd": round(ev_notional, 2), "m": wallet in member_set,
                })
                seen_exit_ids.add(ev_id)
                flow_mutated = True

        # Track opposite-direction entries/adds (1+ selected wallets).
        if opp_direction and in_selected and same_direction_entry_or_add(ev, opp_direction):
            opp_usd = _event_opened_notional_usd(ev, opp_direction)
            if opp_usd >= flow_track_floor and ev_id not in seen_opp_ids:
                opp_flow.append({
                    "eid": ev_id, "w": wallet, "t": when, "p": ev_px,
                    "usd": round(opp_usd, 2),
                })
                seen_opp_ids.add(ev_id)
                flow_mutated = True

    # Snapshot fallback for cohort members whose position disappeared without an event.
    for wallet, pid in _trade_member_pairs(trade):
        if wallet in exited_members:
            continue
        if not _member_position_is_open(wallet, pid, asset, market, direction, position_map):
            pos = position_map.get((wallet, asset, market))
            stamp = int(getattr(pos, "updated_at_ms", 0) or 0) if pos else 0
            eff_ts = stamp if stamp > created_at else int(now_ms)
            px = ((float(decimal_value(getattr(pos, "mark_price", 0))) if pos else 0.0)
                  or float(reference_price or 0.0))
            nv = float(member_notionals.get(wallet, 0.0))
            exited_members[wallet] = {
                "time_ms": eff_ts,
                "price": px,
                "notional_usd": round(nv, 2),
                "event_id": "POSITION_SNAPSHOT_EXIT",
            }
            mutated = True
            new_member_exit = True
            if not new_exit_from_event and px > 0:
                new_exit_price = px
                new_exit_time_ms = eff_ts
            snap_eid = f"snap-exit:{wallet}:{eff_ts}"
            if nv >= flow_track_floor and snap_eid not in seen_exit_ids:
                exit_flow.append({
                    "eid": snap_eid, "w": wallet, "t": eff_ts, "p": px,
                    "usd": round(nv, 2), "m": True,
                })
                seen_exit_ids.add(snap_eid)
                flow_mutated = True

    # Prune rolling whale flow to flip_window_ms (anchor to latest observed timestamp or now).
    anchor_now = max([int(now_ms)] + [int(x.get("t") or 0) for x in opp_flow]
                     + [int(x.get("t") or 0) for x in exit_flow])
    win_cutoff = max(created_at, anchor_now - int(flip_window_ms))
    pruned_opp = [x for x in opp_flow if int(x.get("t") or 0) > win_cutoff]
    pruned_exit = [x for x in exit_flow if int(x.get("t") or 0) > win_cutoff]
    if len(pruned_opp) != len(opp_flow) or len(pruned_exit) != len(exit_flow):
        flow_mutated = True
    opp_flow, exit_flow = pruned_opp, pruned_exit

    if mutated:
        ladder["exited_member_wallets"] = exited_members
    if flow_mutated:
        if opp_flow or exit_flow:
            ladder["recent_whale_flow"] = {"opp": opp_flow[-60:], "exit": exit_flow[-60:]}
        else:
            ladder.pop("recent_whale_flow", None)
        mutated = True

    # Also incorporate fresh snapshot opposite positions opened inside the flip window.
    snap_opp_items: list[dict[str, Any]] = []
    if opp_direction:
        for (w, p_asset, p_market), pos in (position_map or {}).items():
            if p_asset != asset or p_market != market or not getattr(pos, "is_open", False):
                continue
            if direction_of_size(getattr(pos, "signed_size", 0)) != opp_direction:
                continue
            if allowed_selected is not None and w not in allowed_selected and w not in member_set:
                continue
            opened = int(getattr(pos, "opened_at_ms", 0) or 0)
            if opened <= win_cutoff or opened <= created_at:
                continue
            nv = _position_notional_usd(pos)
            if nv >= flow_track_floor:
                snap_opp_items.append({
                    "eid": f"snap-opp:{w}:{opened}", "w": w, "t": opened,
                    "p": float(decimal_value(getattr(pos, "entry_price", 0))),
                    "usd": round(nv, 2),
                })

    # Tier 1: WHALE_FLIP (opposite > $5M AND simultaneous >= $1M same-dir exit).
    if opp_direction and (opp_flow or snap_opp_items) and exit_flow:
        # Eligible same-dir exits (>= $1M), member priority first, then largest USD.
        big_exits = [x for x in exit_flow if float(x.get("usd") or 0.0) >= float(whale_flip_exit_usd)]
        big_exits.sort(key=lambda x: (not bool(x.get("m")), -float(x.get("usd") or 0.0), int(x.get("t") or 0)))
        for ex in big_exits:
            ex_t = int(ex.get("t") or now_ms)
            # Sum per-wallet opposite opened notional within flip_window_ms of ex_t.
            opp_by_wallet: dict[str, float] = {}
            opp_latest_t = 0
            opp_latest_px = 0.0
            for item in opp_flow:
                it_t = int(item.get("t") or 0)
                if abs(it_t - ex_t) > int(flip_window_ms):
                    continue
                w = str(item.get("w") or "")
                opp_by_wallet[w] = opp_by_wallet.get(w, 0.0) + float(item.get("usd") or 0.0)
                if it_t >= opp_latest_t:
                    opp_latest_t = it_t
                    opp_latest_px = float(item.get("p") or 0.0) or opp_latest_px
            for item in snap_opp_items:
                it_t = int(item.get("t") or 0)
                if abs(it_t - ex_t) > int(flip_window_ms):
                    continue
                w = str(item.get("w") or "")
                opp_by_wallet[w] = max(opp_by_wallet.get(w, 0.0), float(item.get("usd") or 0.0))
                if it_t >= opp_latest_t:
                    opp_latest_t = it_t
                    opp_latest_px = float(item.get("p") or 0.0) or opp_latest_px
            opp_total = sum(opp_by_wallet.values())
            if opp_total > float(whale_flip_opposite_usd):
                flip_ts = max(ex_t, opp_latest_t)
                flip_px = (opp_latest_px or float(ex.get("p") or 0.0) or float(reference_price or 0.0))
                ex_usd = float(ex.get("usd") or 0.0)
                is_mem = bool(ex.get("m"))
                role_fa = "والت عضو" if is_mem else "والت منتخب"
                detail = (
                    f"ورود خلاف‌جهت {_fmt_short_usd(opp_total)} ({len(opp_by_wallet)} والت) "
                    f"+ خروج هم‌جهت {_fmt_short_usd(ex_usd)} ({role_fa})"
                )
                return {
                    "reason": "WHALE_FLIP",
                    "wallet": str(ex.get("w") or ""),
                    "time_ms": flip_ts,
                    "price": flip_px,
                    "event_id": str(ex.get("eid") or "WHALE_FLIP"),
                    "detail": detail,
                    "flip_opposite_direction": opp_direction,
                    "flip_opposite_wallets": opp_by_wallet,
                    "flip_opposite_usd": opp_total,
                    "flip_exit_wallet": str(ex.get("w") or ""),
                    "flip_exit_usd": ex_usd,
                    "flip_exit_is_member": is_mem,
                }, mutated, new_member_exit

    if not exited_members:
        return None, mutated, False

    ordered_exits = sorted(
        exited_members.items(),
        key=lambda kv: (int(kv[1].get("time_ms") or 0), kv[0]),
    )

    # Tier 2: WHALE_EXIT (single cohort member > $3M — even at loss).
    for w, info in ordered_exits:
        usd = float(info.get("notional_usd") or 0.0)
        if usd > float(whale_single_exit_usd):
            return {
                "reason": "WHALE_EXIT",
                "wallet": w,
                "time_ms": int(info.get("time_ms") or now_ms),
                "price": float(info.get("price") or 0.0) or float(reference_price or 0.0),
                "event_id": str(info.get("event_id") or "WHALE_EXIT"),
                "detail": f"حجم خروج نهنگ عضو {_fmt_short_usd(usd)}",
            }, mutated, new_member_exit

    # Tier 3: WALLET_EXIT consensus (>= min_exit_count cohort members — even at loss).
    req = max(1, int(min_exit_count))
    if len(ordered_exits) >= req:
        decisive_w, decisive = ordered_exits[req - 1]
        return {
            "reason": "WALLET_EXIT",
            "wallet": decisive_w,
            "time_ms": int(decisive.get("time_ms") or now_ms),
            "price": float(decisive.get("price") or 0.0) or float(reference_price or 0.0),
            "event_id": str(decisive.get("event_id") or "WALLET_EXIT"),
            "detail": f"خروج {len(ordered_exits)} والت عضو cohort",
        }, mutated, new_member_exit

    # Tier 4: WALLET_EXIT profitable (>= 1 member exited AND PnL >= +0.35%).
    eff_entry = _trade_effective_entry(trade, ladder)
    check_px = new_exit_price if (new_member_exit and new_exit_price > 0) else float(reference_price or 0.0)
    if check_px <= 0:
        check_px = float(ordered_exits[-1][1].get("price") or 0.0)
    if eff_entry > 0 and check_px > 0 and direction in {"LONG", "SHORT"}:
        pnl_frac = ((check_px - eff_entry) / eff_entry) if direction == "LONG" else ((eff_entry - check_px) / eff_entry)
        if pnl_frac >= float(profit_floor_pct):
            if new_member_exit and new_exit_from_event and new_exit_time_ms > 0:
                ts_out = new_exit_time_ms
                eid_out = str(ordered_exits[-1][1].get("event_id") or "WALLET_EXIT")
                w_out = ordered_exits[-1][0]
            else:
                ts_out = int(now_ms)
                eid_out = "POSITION_SNAPSHOT_EXIT"
                w_out = ordered_exits[-1][0]
            return {
                "reason": "WALLET_EXIT",
                "wallet": w_out,
                "time_ms": ts_out,
                "price": check_px,
                "event_id": eid_out,
                "detail": f"خروج {len(ordered_exits)} والت عضو در سود (+{pnl_frac * 100.0:.2f}٪)",
            }, mutated, new_member_exit

    return None, mutated, new_member_exit


@dataclass
class AggregateCoordinator:
    store: SqlRadarStore
    bundle_loader: Callable = fetch_smart_money_bundle
    candidate_builder: Callable = build_best_candidate
    chart_renderer: Callable = render_viva_chart
    minimum_wallets: int = MIN_COHORT_WALLETS
    charts_per_symbol_window: int = 4
    max_charts_per_window: int = 12
    poll_seconds: int = 60
    details_enabled: bool = False
    trailing_stop_enabled: bool = True
    monitor_candle_loader: Callable | None = None
    require_tiered_wallets: bool = True
    wallet_cache_seconds: float = 300.0
    opposite_move_threshold: Decimal = OPPOSITE_MOVE_THRESHOLD
    # Futures-only scope (PERP); Spot / Rent Wallets live in a separate module.
    market: str = "PERP"
    # Exclude stale/legacy holds (e.g. months-old baseline shorts far from mark)
    # from both 2-hour average entries and 3-wallet cohort signals.
    max_position_age_ms: int | None = FRESH_POSITION_MAX_AGE_MS
    max_entry_deviation: Decimal | None = FRESH_ENTRY_MAX_DEVIATION
    wallet_exit_min_count: int = 3
    wallet_exit_profit_floor_pct: float = 0.0035
    whale_single_exit_usd: float = 3_000_000.0
    whale_flip_opposite_usd: float = 5_000_000.0
    whale_flip_exit_usd: float = 1_000_000.0
    whale_flip_window_ms: int = 1_800_000
    # Anti-whipsaw guards (owner rule 2026-12-19): aggregate cards must not
    # flip short->long->short every 1-2h. An opposite-direction trade needs
    # (a) a cooldown since the last opposite-side trade's latest activity,
    # (b) >= +15% notional-weight advantage over the opposing open wallet
    # side (hysteresis), and bypasses both only when clearly escalating
    # (>= 2x the opposing notional). Entry re-anchors are rate-limited so
    # published entry/TP blocks stop jittering.
    flip_cooldown_ms: int = 14_400_000
    direction_hysteresis: float = 0.15
    flip_escalation_ratio: float = 2.0
    reanchor_min_interval_ms: int = 1_800_000
    reanchor_min_drift: float = 0.01
    last_error: str = ""
    _candidates: dict[str, AggregateCandidate] = field(default_factory=dict)
    _wallet_cache: tuple[float, set[str], set[str], dict[str, str]] | None = None
    _wallet_profiles: dict[str, dict[str, float]] = field(default_factory=dict)
    _checked_activity_windows: set[tuple[str, str, str, str, int]] = field(
        default_factory=set)

    def _wallet_context(self, now_ms: int) -> tuple[set[str], set[str], dict[str, str]]:
        """Cached lightweight wallet tiers (omits ``analytics_state_json``)."""
        now_s = now_ms / 1000.0
        if (self._wallet_cache is not None
                and self.wallet_cache_seconds > 0
                and now_s - self._wallet_cache[0] < self.wallet_cache_seconds):
            _, selected, qualified, tiers = self._wallet_cache
            return selected, qualified, tiers
        if hasattr(self.store, "list_wallet_summaries"):
            rows = self.store.list_wallet_summaries(selected_only=True)
        else:
            rows = self.store.list_wallets(selected_only=True)
        selected: set[str] = set()
        qualified: set[str] = set()
        tiers: dict[str, str] = {}
        profiles: dict[str, dict[str, float]] = {}
        for row in rows or ():
            wallet = str(row.get("wallet") or "").strip().lower()
            if not wallet:
                continue
            selected.add(wallet)
            metrics = row.get("metrics") or {}
            if isinstance(metrics, Mapping):
                try:
                    dur = float(metrics.get("average_trade_duration_hours") or 0.0)
                except (TypeError, ValueError):
                    dur = 0.0
                try:
                    lev = float(metrics.get("average_leverage") or 0.0)
                except (TypeError, ValueError):
                    lev = 0.0
                if dur > 0 or lev > 0:
                    profiles[wallet] = {
                        "average_trade_duration_hours": dur,
                        "average_leverage": lev,
                    }
            sel_tier = str(row.get("selection_tier") or "")
            wt = wallet_tier(metrics)
            if wt in (DIAMOND, GOLD, SILVER) and sel_tier in {
                    TIER_A_ALT_CORE, TIER_B_PROVEN_CRYPTO}:
                tiers[wallet] = wt
                qualified.add(wallet)
            elif not self.require_tiered_wallets:
                qualified.add(wallet)
        self._wallet_profiles = profiles
        self._wallet_cache = (now_s, selected, qualified, tiers)
        return selected, qualified, tiers

    def _load_bundle(self, asset: str, cache: dict[str, Any]):
        if asset in cache:
            return cache[asset]
        try:
            bundle = self.bundle_loader(asset)
        except Exception:
            bundle = None
        cache[asset] = bundle
        return bundle

    def _build_candidate(self, cohort: OpenCohort, bundle, *,
                         live_price: float | None = None) -> AggregateCandidate | None:
        for kwargs in (
            {"bundle": bundle, "trailing_stop_enabled": self.trailing_stop_enabled,
             "live_price": live_price, "wallet_profiles": self._wallet_profiles or None},
            {"bundle": bundle, "trailing_stop_enabled": self.trailing_stop_enabled,
             "live_price": live_price},
            {"bundle": bundle, "trailing_stop_enabled": self.trailing_stop_enabled},
            {"bundle": bundle},
        ):
            try:
                return self.candidate_builder(cohort, **kwargs)
            except TypeError:
                continue
        return None

    def _ensure_chart(self, outbox_id: str, trade: Mapping[str, Any],
                      *, bundle=None, now_ms: int,
                      tp_label: str = "", tp_price: float = 0.0,
                      exit_reason: str = "", exit_price: float = 0.0) -> None:
        if not self.details_enabled:
            return
        row = self.store.get_aggregate_outbox(outbox_id)
        if row is None or row.get("chart_generated") or row.get("chart_sent") and row.get("chart_required"):
            return
        asset = str(trade.get("asset") or "")
        window = _window_start(now_ms)
        if not self.store.reserve_chart_slot(
                asset, window, maximum=self.charts_per_symbol_window):
            self.store.disable_aggregate_chart(outbox_id, error="CHART_CAP_REACHED")
            return
        if (self.max_charts_per_window is not None
                and int(self.max_charts_per_window) >= 0
                and not self.store.reserve_chart_slot(
                    _GLOBAL_CHART_BUDGET_KEY, window,
                    maximum=int(self.max_charts_per_window))):
            self.store.disable_aggregate_chart(
                outbox_id, error="CHART_GLOBAL_CAP_REACHED")
            return
        if not self.store.prepare_aggregate_chart(outbox_id):
            return
        try:
            trade_id = str(trade.get("trade_id") or "")
            aggregate = self._candidates.get(trade_id)
            if aggregate is not None and bundle is not None:
                aggregate = _with_fields(aggregate, bundle=bundle)
            if aggregate is None or aggregate.bundle is None:
                aggregate = _reconstruct_aggregate_from_trade(trade, bundle)
            if aggregate is None:
                self.store.disable_aggregate_chart(outbox_id, error="CHART_CANDIDATE_UNAVAILABLE")
                return
            trade_ladder = trade.get("ladder")
            pub_code = trade_public_code(trade)
            if tp_label or exit_reason or isinstance(trade_ladder, Mapping) or pub_code:
                cand_copy = copy.deepcopy(aggregate.candidate)
                meta = getattr(cand_copy, "metadata", None)
                if not isinstance(meta, dict):
                    meta = {}
                    cand_copy.metadata = meta
                if pub_code:
                    meta["public_code"] = pub_code
                    meta["artifact_signal_id"] = pub_code
                if isinstance(trade_ladder, Mapping) and trade_ladder:
                    meta["target_ladder"] = copy.deepcopy(dict(trade_ladder))
                    hit_i = int(trade_ladder.get("hit_index") or 0)
                    c_sl = float(trade_ladder.get("current_sl") or 0.0)
                    o_sl = float(trade_ladder.get("original_sl") or 0.0)
                    if hit_i > 0 and c_sl > 0 and o_sl > 0 and abs(c_sl - o_sl) > max(o_sl, 1.0) * 1e-6:
                        meta["current_trailing_sl"] = c_sl
                if tp_label:
                    meta["aggregate_tp_label"] = str(tp_label)
                    if tp_price > 0:
                        meta["aggregate_tp_price"] = float(tp_price)
                if exit_reason:
                    meta["aggregate_exit_reason"] = str(exit_reason)
                    if exit_price > 0:
                        meta["aggregate_exit_price"] = float(exit_price)
                aggregate = _with_fields(aggregate, candidate=cand_copy)
            png = self.chart_renderer(aggregate)
            if png and self.store.save_aggregate_chart(outbox_id, png):
                return
            self.store.disable_aggregate_chart(outbox_id, error="CHART_RENDER_EMPTY")
        except Exception as exc:
            logger.warning("smart_money_aggregate_chart_failed outbox_id=%s error=%s",
                           outbox_id, str(exc)[:200])
            self.store.disable_aggregate_chart(outbox_id, error=f"CHART_ERROR:{exc}")

    def _fresh_live_price(
        self, asset: str, bundle, open_positions,
        *, market: str = "PERP", now_ms: int = 0,
    ) -> float:
        """Resolve freshest live price, bypassing Ourbit's 60s ticker cache."""
        lp = _resolve_live_price(
            asset, bundle, open_positions, market=market, now_ms=now_ms)
        ticker = getattr(bundle, "ticker", None) if bundle is not None else None
        if isinstance(ticker, dict) and str(ticker.get("live_price_source") or "").upper() == "OURBIT_TICKER":
            try:
                from smart_money.albrox import refresh_ourbit_live_price
                refreshed = refresh_ourbit_live_price(asset, ref_price=lp)
                if refreshed > 0:
                    ticker["live_price"] = refreshed
                    return refreshed
            except Exception:
                pass
        return lp

    def _reanchor_trade_to_live(
        self, trade: dict[str, Any], *, bundle, live_price: float, now_ms: int,
    ) -> None:
        """Re-anchor an unsent OPEN trade to the live dispatch price without rejecting it."""
        if live_price <= 0 or not isinstance(trade, dict):
            return
        if int(trade.get("root_text_message_id") or 0) > 0:
            return
        trade_id = str(trade.get("trade_id") or "")
        asset = str(trade.get("asset") or "")
        market = str(trade.get("market") or "PERP").upper()
        direction = str(trade.get("direction") or "LONG").upper()
        tf = str(trade.get("trigger_timeframe") or "4h").lower()
        old_cand = copy.deepcopy(trade.get("candidate") if isinstance(trade.get("candidate"), Mapping) else {})
        old_meta = copy.deepcopy(old_cand.get("metadata") if isinstance(old_cand.get("metadata"), Mapping) else {})
        old_ladder = copy.deepcopy(trade.get("ladder") if isinstance(trade.get("ladder"), Mapping) else {})
        if int(old_ladder.get("hit_index") or 0) > 0 or old_ladder.get("e2_filled") or old_ladder.get("closed"):
            return

        # Reconstruct cohort metadata from the persisted trade so wallet bounds stay immutable.
        wallets = tuple(str(w) for w in (trade.get("wallets") or ()))
        pids = tuple(str(p) for p in (trade.get("position_ids") or ()))
        entries = tuple(decimal_value(x) for x in (trade.get("entries") or ()) if decimal_value(x) > 0)
        if not entries:
            entries = (decimal_value(trade.get("average_entry") or trade.get("planned_entry") or live_price),)
        entry_low = decimal_value(trade.get("entry_low") or min(entries))
        entry_high = decimal_value(trade.get("entry_high") or max(entries))
        avg_entry = decimal_value(trade.get("average_entry") or live_price)
        anchor = decimal_value(trade.get("first_entry_anchor") or entry_low)
        tc_raw = trade.get("tier_counts") if isinstance(trade.get("tier_counts"), Mapping) else {}
        tc_tuple = tuple(sorted((str(k), int(v)) for k, v in tc_raw.items()))
        cohort = OpenCohort(
            asset=asset, market=market, direction=direction,
            wallets=wallets, position_ids=pids, entries=entries,
            entry_low=entry_low, entry_high=entry_high,
            planned_entry=(entry_low + entry_high) / Decimal(2),
            first_entry_anchor=anchor,
            first_entry_ms=int(trade.get("first_entry_ms") or now_ms),
            signature=str(trade.get("cohort_signature") or trade_id.replace("smagg-", "")),
            total_notional_usd=decimal_value(trade.get("total_notional_usd") or 0),
            average_entry=avg_entry,
            tier_counts=tc_tuple,
        )
        rebuilt_agg = None
        try:
            from smart_money.albrox import adapt_candidate
            base_agg = self._candidates.get(trade_id)
            if base_agg is None:
                base_agg = _reconstruct_aggregate_from_trade(trade, bundle)
            if base_agg is not None and bundle is not None:
                rebuilt_agg = adapt_candidate(
                    copy.deepcopy(base_agg.candidate), cohort, bundle=bundle,
                    trailing_stop_enabled=self.trailing_stop_enabled,
                    live_price=live_price,
                    cohort_style=str(old_meta.get("aggregate_style") or old_cand.get("style") or ""),
                    cohort_style_meta=(old_meta.get("aggregate_style_meta")
                                       if isinstance(old_meta.get("aggregate_style_meta"), Mapping) else None),
                )
        except Exception:
            rebuilt_agg = None

        updates: dict[str, Any] = {}
        if rebuilt_agg is not None:
            new_ladder = copy.deepcopy(rebuilt_agg.ladder or {})
            if not self.trailing_stop_enabled:
                new_ladder = _freeze_ladder_stop(new_ladder)
            new_meta = getattr(rebuilt_agg.candidate, "metadata", None)
            if not isinstance(new_meta, dict):
                new_meta = {}
                rebuilt_agg.candidate.metadata = new_meta
            for keep_key in ("public_code", "artifact_signal_id", "member_notionals",
                             "whale_flip_from", "whale_flip_opposite_usd",
                             "whale_flip_source_trade_id", "albrox_pattern_detected",
                             "aggregate_selected_trigger_tf", "aggregate_timeframe_candidates"):
                if keep_key in old_meta and keep_key not in new_meta:
                    new_meta[keep_key] = copy.deepcopy(old_meta[keep_key])
            if old_ladder.get("member_notionals"):
                new_ladder["member_notionals"] = copy.deepcopy(old_ladder["member_notionals"])
            pub_code = trade_public_code(trade)
            if pub_code:
                new_meta["public_code"] = pub_code
                new_meta["artifact_signal_id"] = pub_code
                new_ladder["public_code"] = pub_code
            new_meta["aggregate_published_at_ms"] = int(now_ms)
            new_meta["aggregate_reanchored_from"] = float(decimal_value(trade.get("planned_entry") or 0))
            new_ladder["last_reanchor_at_ms"] = int(now_ms)
            if isinstance(new_meta.get("target_ladder"), dict):
                new_meta["target_ladder"] = copy.deepcopy(new_ladder)
            actual_entry = decimal_value(getattr(rebuilt_agg.candidate, "planned_entry", None) or live_price)
            if actual_entry <= 0:
                actual_entry = decimal_value(live_price)
            snap = _candidate_snapshot(rebuilt_agg)
            updates = {
                "planned_entry": str(actual_entry),
                "stop_price": str(rebuilt_agg.stop_price),
                "targets": [str(x) for x in rebuilt_agg.targets],
                "candidate": snap,
                "ladder": new_ladder,
            }
            if bundle is not None:
                lc = _latest_closed_ms(bundle, tf, now_ms=now_ms)
                if lc > int(trade.get("last_candle_ms") or 0):
                    updates["last_candle_ms"] = lc
            self._candidates[trade_id] = _with_fields(rebuilt_agg, bundle=None)
        else:
            # Never reject an already-confirmed pattern on fallback; only shift
            # Entry 1 to live_price when SL and TP1 remain on the valid sides.
            stop_px = float(decimal_value(old_ladder.get("original_sl") or trade.get("stop_price")))
            tgts = [float(decimal_value(t)) for t in (old_ladder.get("targets") or trade.get("targets") or ())]
            side_ok = (
                stop_px > 0 and len(tgts) >= 1
                and ((stop_px < live_price < tgts[0]) if direction == "LONG"
                     else (tgts[0] < live_price < stop_px))
            )
            old_meta["aggregate_published_at_ms"] = int(now_ms)
            if side_ok:
                from smart_money.aggregate import cohort_tier_label, compute_smart_money_mm
                old_meta["aggregate_reanchored_from"] = float(decimal_value(trade.get("planned_entry") or 0))
                old_meta["aggregate_entry_1"] = float(live_price)
                old_meta["aggregate_planned_entry"] = float(live_price)
                old_meta["aggregate_live_price"] = float(live_price)
                old_meta["aggregate_live_anchored"] = True
                old_ladder["entry"] = float(live_price)
                old_ladder["entry_1"] = float(live_price)
                old_ladder["effective_entry"] = float(live_price)
                e2_val = old_meta.get("aggregate_entry_2")
                ew_val = old_meta.get("aggregate_entry_weights") or old_ladder.get("entry_weights") or ()
                old_meta["smart_money_mm"] = compute_smart_money_mm(
                    entry=float(live_price), stop=stop_px, direction=direction,
                    targets=tgts, exit_weights=old_ladder.get("weights") or (50.0, 25.0, 25.0),
                    entry_weights=ew_val, has_entry_2=bool(e2_val and float(e2_val) > 0),
                    entry_2=(float(e2_val) if e2_val and float(e2_val) > 0 else None),
                    tier_label=cohort_tier_label(trade.get("tier_counts")), timeframe=tf,
                )
                old_cand["planned_entry"] = float(live_price)
                updates["planned_entry"] = str(live_price)
                old_ladder["last_reanchor_at_ms"] = int(now_ms)
                updates["ladder"] = old_ladder
                self._candidates.pop(trade_id, None)
            old_cand["metadata"] = old_meta
            updates["candidate"] = old_cand
        if updates:
            try:
                self.store.update_aggregate_trade(trade_id, **updates)
                trade.update(updates)
            except Exception as exc:
                logger.warning("smart_money_reanchor_failed trade_id=%s error=%s",
                               trade_id, str(exc)[:160])

    def _enqueue_entry(self, trade: Mapping[str, Any], *, bundle,
                       now_ms: int) -> None:
        trade_id = str(trade.get("trade_id") or "")
        created_at = int(trade.get("created_at_ms") or now_ms)
        render_trade = trade
        if now_ms > created_at + 60_000:
            cand = trade.get("candidate")
            meta = cand.get("metadata") if isinstance(cand, Mapping) else None
            if not (isinstance(meta, Mapping) and meta.get("aggregate_published_at_ms")):
                render_trade = copy.deepcopy(dict(trade))
                rc = render_trade.get("candidate") if isinstance(render_trade.get("candidate"), dict) else {}
                rm = rc.get("metadata") if isinstance(rc.get("metadata"), dict) else {}
                rm["aggregate_published_at_ms"] = int(now_ms)
                rc["metadata"] = rm
                render_trade["candidate"] = rc
        text = format_aggregate_trade_fa(render_trade)
        created, outbox_id = self.store.create_aggregate_outbox(
            kind="AGGREGATE", trade_id=trade_id,
            asset=str(trade.get("asset") or ""),
            market=str(trade.get("market") or "PERP"),
            direction=str(trade.get("direction") or ""),
            # Keyed to the trade's immutable creation timestamp so each trade
            # emits at most ONE initial entry message + ALBROX chart (never
            # reposted on subsequent 2-hour windows).
            window_start_ms=created_at,
            payload_text=text,
            payload={"trade_id": trade_id, "kind": "AGGREGATE"},
            destination="PRIMARY",
            initial_status="PREPARING" if self.details_enabled else "PENDING",
            now_ms=now_ms,
        )
        if not created:
            return
        try:
            self._ensure_chart(outbox_id, trade, bundle=bundle, now_ms=now_ms)
        finally:
            self.store.release_aggregate_outbox(outbox_id)

    def _entry_zone_quiet(self, trade: Mapping[str, Any],
                          current_price: float) -> bool:
        """Entry-1/3 quiet window: while price stays inside the weighted-entry
        zone, state updates are SILENT (persist/edit only — never a new post).
        Once price leaves the zone, updates may announce again (2026-12-19)."""
        lo = float(trade.get("entry_low") or trade.get("planned_entry") or 0)
        hi = float(trade.get("entry_high") or trade.get("planned_entry") or 0)
        px = float(current_price or 0)
        if px <= 0:
            return False
        if lo > 0 and hi >= lo and lo <= px <= hi:
            return True
        mid = float(trade.get("planned_entry") or 0)
        return bool(mid > 0 and abs(px - mid) / mid <= 0.015)

    def _apply_user_flip_if_requested(self, trade: dict[str, Any],
                                      *, now_ms: int) -> bool:
        """Apply the «تغییر جهت» button request in place: mirror the ladder's
        SL/TP prices around the weighted entry and flip the direction. Silent
        by design — the entry card is edited by auto-edit; no new card posts."""
        try:
            ladder = dict(trade.get("ladder") or {})
            req_ts = int(ladder.get("flip_requested_ts_ms") or 0)
            req_dir = str(ladder.get("flip_requested_direction") or "").upper()
            trade_id = str(trade.get("trade_id") or "")
            if req_ts <= 0 or req_dir not in {"LONG", "SHORT"}:
                return False
            ladder.pop("flip_requested_ts_ms", None)
            ladder.pop("flip_requested_direction", None)
            cur = str(trade.get("direction") or "").upper()
            if req_dir == cur:
                trade["ladder"] = ladder
                self.store.update_aggregate_trade(trade_id, ladder=ladder)
                return False
            entry = float(trade.get("planned_entry")
                          or trade.get("entry_price") or 0.0)

            def _mirror(value):
                try:
                    p = float(value or 0.0)
                except (TypeError, ValueError):
                    return value
                if entry <= 0 or p <= 0:
                    return value
                return 2.0 * entry - p

            changes: dict[str, Any] = {}
            stop = trade.get("stop_price")
            if stop not in (None, "", 0, 0.0):
                changes["stop_price"] = _mirror(stop)
            for key in ("targets", "trail_stops"):
                seq = list(ladder.get(key) or ())
                if seq:
                    ladder[key] = [_mirror(v) for v in seq]
            for key in ("original_sl", "current_sl"):
                if ladder.get(key):
                    ladder[key] = _mirror(ladder.get(key))
            ladder["flip_override_ts_ms"] = int(now_ms)
            ladder["flip_override_direction"] = req_dir
            ladder["user_flip_count"] = int(ladder.get("user_flip_count") or 0) + 1
            changes["ladder"] = ladder
            changes["direction"] = req_dir
            self.store.update_aggregate_trade(trade_id, **changes)
            trade.update(changes)
            logger.info("sm_user_flip_applied trade=%s %s->%s", trade_id, cur, req_dir)
            return True
        except Exception:
            logger.exception("sm_user_flip_failed trade=%s",
                             str(trade.get("trade_id") or ""))
            return False

    def _has_entry_outbox(self, trade: Mapping[str, Any]) -> bool:
        if int(trade.get("root_text_message_id") or 0) > 0:
            return True
        return self.store.has_aggregate_outbox(
            kind="AGGREGATE",
            asset=str(trade.get("asset") or ""),
            market=str(trade.get("market") or "PERP"),
            direction=str(trade.get("direction") or ""),
            window_start_ms=int(trade.get("created_at_ms") or 0),
        )

    def _enqueue_tp_hit(self, trade: Mapping[str, Any], *, tp_index: int,
                        price: float, hit_time_ms: int, now_ms: int,
                        bundle=None) -> None:
        if tp_index not in (1, 2):
            return
        if not self._has_entry_outbox(trade):
            return
        label = f"TP{tp_index}"
        trade_id = str(trade.get("trade_id") or "")
        text = format_tp_hit_fa(
            trade, tp_label=label, price=price,
            trailing_stop_enabled=self.trailing_stop_enabled,
            hit_time_ms=hit_time_ms)
        created, outbox_id = self.store.create_aggregate_outbox(
            kind=f"AGGREGATE_{label}",
            trade_id=trade_id,
            asset=str(trade.get("asset") or ""),
            market=str(trade.get("market") or "PERP"),
            direction=str(trade.get("direction") or ""),
            window_start_ms=int(trade.get("created_at_ms") or hit_time_ms or now_ms),
            reply_to_message_id=int(trade.get("root_text_message_id") or 0),
            payload_text=text,
            payload={"trade_id": trade_id, "tp": label, "price": price},
            destination="PRIMARY",
            initial_status="PREPARING" if self.details_enabled else "PENDING",
            now_ms=now_ms,
        )
        if not created:
            return
        # Hits carry NO chart (domino text-only, 2026-12-19): release the row
        # straight to PENDING without chart preparation.
        try:
            self.store.mark_aggregate_chart_sent(outbox_id, 0)
        finally:
            self.store.release_aggregate_outbox(outbox_id)

    def _enqueue_exit(self, trade: Mapping[str, Any], *, reason: str,
                      price: float, exit_time_ms: int, hit_tps: int,
                      bundle, now_ms: int,
                      pattern_fa: str = "", pattern_code: str = "",
                      monitor_tf: str = "", exit_detail: str = "") -> None:
        if not self._has_entry_outbox(trade):
            return
        trade_id = str(trade.get("trade_id") or "")
        wallet_count = len({str(w).lower() for w in trade.get("wallets") or ()})
        text = format_exit_fa(
            trade, reason=reason, price=price,
            wallet_count=wallet_count, hit_tps=hit_tps,
            pattern_fa=pattern_fa, pattern_code=pattern_code,
            monitor_tf=monitor_tf, exit_time_ms=exit_time_ms,
            exit_detail=exit_detail)
        created, outbox_id = self.store.create_aggregate_outbox(
            kind="AGGREGATE_EXIT",
            trade_id=trade_id,
            asset=str(trade.get("asset") or ""),
            market=str(trade.get("market") or "PERP"),
            direction=str(trade.get("direction") or ""),
            window_start_ms=int(trade.get("created_at_ms") or exit_time_ms or now_ms),
            reply_to_message_id=int(trade.get("root_text_message_id") or 0),
            payload_text=text,
            payload={"trade_id": trade_id, "reason": reason,
                     "price": price, "hit_tps": int(hit_tps)},
            destination="PRIMARY",
            initial_status="PREPARING" if self.details_enabled else "PENDING",
            now_ms=now_ms,
        )
        if not created:
            return
        try:
            self._ensure_chart(
                outbox_id, trade, bundle=bundle, now_ms=now_ms,
                exit_reason=reason, exit_price=price)
        finally:
            self.store.release_aggregate_outbox(outbox_id)

    def _direction_gate_ok(
        self, *, asset: str, market: str, direction: str,
        cohort_notional: Decimal, position_map: Mapping,
        now_ms: int,
    ) -> tuple[bool, str]:
        """Anti-whipsaw gate for opening ``direction`` on one symbol.

        Blocks an opposite-direction flip while the flip cooldown is active
        or while the new side's wallet-notional weight does not beat the
        opposing open side by ``direction_hysteresis`` (owner rule: a real
        direction change needs a clear >= 15% weight advantage, not every
        small wallet shuffle). A clearly escalating cohort (>= 2x the
        opposing notional) bypasses both checks.
        """
        direction = str(direction or "").upper()
        if direction not in {"LONG", "SHORT"}:
            return True, ""
        # User «تغییر جهت» override: after a manual flip the trade's direction
        # is the owner's decision — suppress ALL auto flips for 8h.
        opp_side = "SHORT" if direction == "LONG" else "LONG"
        for t in self.store.list_aggregate_trades(
                statuses=("OPEN", "EXITED_WAITING_COHORT_FLAT"),
                asset=asset, market=market):
            t_ladder = t.get("ladder") or {}
            ov_ts = int(t_ladder.get("flip_override_ts_ms") or 0)
            if ov_ts > 0 and now_ms - ov_ts <= 8 * 3_600_000:
                return False, "USER_FLIP_OVERRIDE"
        opp = opp_side
        opp_weight = Decimal("0")
        own_weight = Decimal("0")
        for (_w, pos_asset, pos_market), pos in (position_map or {}).items():
            if str(pos_asset) != asset or str(pos_market).upper() != market:
                continue
            if not getattr(pos, "is_open", False):
                continue
            side = direction_of_size(getattr(pos, "signed_size", 0))
            val = decimal_value(_position_notional_usd(pos))
            if side == opp:
                opp_weight += val
            elif side == direction:
                own_weight += val
        notional = max(decimal_value(cohort_notional), Decimal("0"))
        recent = self.store.list_aggregate_trades(
            statuses=("OPEN", "EXITED_WAITING_COHORT_FLAT", "CLOSED"),
            asset=asset, market=market)
        last_opp_ms = 0
        last_opp_notional = Decimal("0")
        for t in recent:
            if str(t.get("direction") or "").upper() != opp:
                continue
            ts = max(int(t.get("exit_time_ms") or 0),
                     int(t.get("updated_at_ms") or 0),
                     int(t.get("created_at_ms") or 0))
            if ts >= last_opp_ms:
                last_opp_ms = ts
                last_opp_notional = decimal_value(t.get("total_notional_usd") or 0)
        escalation_ref = max(opp_weight, last_opp_notional)
        if (escalation_ref > 0 and self.flip_escalation_ratio > 0
                and notional >= Decimal(str(self.flip_escalation_ratio)) * escalation_ref):
            return True, ""
        if last_opp_ms > 0 and self.flip_cooldown_ms > 0:
            if now_ms - last_opp_ms < int(self.flip_cooldown_ms):
                return False, "FLIP_COOLDOWN"
        if opp_weight > 0 and self.direction_hysteresis > 0:
            need = opp_weight * (Decimal("1") + Decimal(str(self.direction_hysteresis)))
            if own_weight < need:
                return False, "DIRECTION_HYSTERESIS"
        return True, ""

    def _blocked_by_existing(
        self, cohort: OpenCohort, active_trades: Iterable[Mapping[str, Any]],
        *, current_price: float,
    ) -> bool:
        for trade in active_trades:
            if (str(trade.get("asset") or "") != cohort.asset
                    or str(trade.get("market") or "PERP").upper() != cohort.market):
                continue
            status = str(trade.get("status") or "").upper()
            side = str(trade.get("direction") or "").upper()
            if side == cohort.direction:
                if status in {"OPEN", "EXITED_WAITING_COHORT_FLAT"}:
                    return True
                continue
            # Opposite side: only an actively OPEN opposite trade applies the
            # 3% favorable-direction gate; an already-exited trade never blocks
            # a new cohort on the opposite side.
            if status != "OPEN":
                continue
            anchor = trade.get("planned_entry") or trade.get("first_entry_anchor")
            if not reversal_move_reached(
                    side, anchor, current_price,
                    threshold=self.opposite_move_threshold):
                return True
        return False

    def _monitor_trade(
        self, trade: dict[str, Any],
        position_map: Mapping[tuple[str, str, str], PositionState],
        *, qualified_wallets: set[str],
        selected_wallets: set[str] | None = None,
        bundle_cache: dict[str, Any],
        publication_ready: bool,
        now_ms: int,
    ) -> dict[str, Any] | None:
        trade_id = str(trade["trade_id"])
        status = str(trade.get("status") or "").upper()
        asset = str(trade.get("asset") or "")
        market = str(trade.get("market") or "PERP").upper()
        timeframe = str(trade.get("trigger_timeframe") or "4h").lower()
        created_at = int(trade.get("created_at_ms") or 0)

        if status == "EXITED_WAITING_COHORT_FLAT":
            still_open, fresh_open = _cohort_still_open_counts(
                trade, position_map,
                qualified_wallets=(qualified_wallets if self.require_tiered_wallets else None))
            if still_open == 0 or fresh_open >= self.minimum_wallets:
                self.store.update_aggregate_trade(trade_id, status="CLOSED")
                trade["status"] = "CLOSED"
                self._candidates.pop(trade_id, None)
            return None

        if status != "OPEN":
            return None

        # 1. Inspect wallet events since last cursor (with 1s overlap).
        cursor_ms = int(trade.get("last_event_check_ms") or created_at)
        since_ms = max(created_at, cursor_ms - 1000) if cursor_ms > 0 else 0
        events = list(self.store.events_for_asset_since(
            asset, since_ms=since_ms, end_ms=now_ms) or ())

        # 2. Check whether a new closed candle is due before fetching OHLCV.
        # On 1h/4h trades this skips ~98–99% of redundant 60s bundle fetches.
        tf_dur_ms = {"15m": 900_000, "30m": 1_800_000, "1h": 3_600_000,
                     "4h": 14_400_000, "1d": 86_400_000}.get(str(timeframe or "").lower(), 3_600_000)
        last_candle_ms = int(trade.get("last_candle_ms") or 0)
        if last_candle_ms <= 0 or now_ms <= 0:
            candle_due = True
        elif (last_candle_ms % tf_dur_ms) == 0:
            candle_due = now_ms >= (last_candle_ms + 2 * tf_dur_ms)
        else:
            candle_due = now_ms >= (last_candle_ms + tf_dur_ms)

        ladder = copy.deepcopy(trade.get("ladder") or {})
        if not self.trailing_stop_enabled:
            ladder = _freeze_ladder_stop(ladder)

        # Evaluate 4-tier WALLET_EXIT & whale-flip policy with zero extra OHLCV
        # calls unless a bundle is actually needed for candle advance or price.
        mark_ref = _position_map_mark_price(asset, market, position_map)
        wallet_exit, policy_mutated, new_member_exit = evaluate_wallet_exit_policy(
            trade, ladder,
            events=events,
            position_map=position_map,
            selected_wallets=selected_wallets,
            now_ms=now_ms,
            reference_price=mark_ref,
            min_exit_count=self.wallet_exit_min_count,
            profit_floor_pct=self.wallet_exit_profit_floor_pct,
            whale_single_exit_usd=self.whale_single_exit_usd,
            whale_flip_opposite_usd=self.whale_flip_opposite_usd,
            whale_flip_exit_usd=self.whale_flip_exit_usd,
            flip_window_ms=self.whale_flip_window_ms,
        )
        need_bundle = (
            candle_due
            or wallet_exit is not None
            or (new_member_exit and mark_ref <= 0)
        )
        bundle = self._load_bundle(asset, bundle_cache) if need_bundle else None
        last_price = _bundle_price(bundle)
        if wallet_exit is None and last_price > 0 and ladder.get("exited_member_wallets"):
            # Re-check profit floor using the fresh bundle close if mark was absent/stale.
            wallet_exit, policy_mutated_2, _ = evaluate_wallet_exit_policy(
                trade, ladder,
                events=(),
                position_map=position_map,
                selected_wallets=selected_wallets,
                now_ms=now_ms,
                reference_price=last_price,
                min_exit_count=self.wallet_exit_min_count,
                profit_floor_pct=self.wallet_exit_profit_floor_pct,
                whale_single_exit_usd=self.whale_single_exit_usd,
                whale_flip_opposite_usd=self.whale_flip_opposite_usd,
                whale_flip_exit_usd=self.whale_flip_exit_usd,
                flip_window_ms=self.whale_flip_window_ms,
            )
            policy_mutated = policy_mutated or policy_mutated_2
        if wallet_exit is not None and float(wallet_exit.get("price") or 0.0) <= 0 and last_price > 0:
            wallet_exit["price"] = last_price

        candles = (
            _closed_candles_after(bundle, timeframe, last_candle_ms, now_ms=now_ms)
            if (bundle is not None and candle_due) else []
        )

        own_exit: dict[str, Any] | None = None
        new_tp_hits: list[tuple[int, float, int]] = []
        new_last_candle_ms = last_candle_ms
        ladder_changed = bool(policy_mutated)

        # Only inspect candles whose open timestamp is at/before a confirmed
        # wallet exit; candles strictly after a wallet exit cannot alter
        # the already-exited trade's ladder state or hit_index.
        if wallet_exit is not None and wallet_exit.get("event_id") != "POSITION_SNAPSHOT_EXIT":
            candles = [c for c in candles if int(c["timestamp_ms"]) <= int(wallet_exit["time_ms"])]

        is_v3_ladder = str(ladder.get("schema") or "") == "SM_SD_LADDER_V3"
        direction_u = str(trade.get("direction") or ladder.get("direction") or "LONG").upper()
        sign_dir = 1.0 if direction_u == "LONG" else -1.0

        if candles and ladder:
            from analysis.trade_management import advance_ladder
            targets = [float(x) for x in (ladder.get("targets") or ())]
            for candle in candles:
                stamp = int(candle["timestamp_ms"])
                new_last_candle_ms = max(new_last_candle_ms, stamp)
                candle_close_ms = stamp + tf_dur_ms
                display_ts_ms = (
                    max(created_at, candle_close_ms) if created_at > 0 else candle_close_ms
                )
                eval_high = float(candle["high"])
                eval_low = float(candle["low"])
                # When a trade opened mid-candle (e.g. 23:43 inside a 20:00-00:00 4H bar),
                # never count wicks from BEFORE created_at_ms as E2/TP/SL touches.
                if created_at > 0 and stamp < created_at < candle_close_ms:
                    sub_bars = (
                        _closed_candles_after(bundle, "1h", created_at - 1, now_ms=candle_close_ms)
                        if (bundle is not None and tf_dur_ms > 3_600_000) else []
                    )
                    sub_bars = [
                        sb for sb in sub_bars
                        if int(sb["timestamp_ms"]) >= created_at
                        and int(sb["timestamp_ms"]) < candle_close_ms
                    ]
                    if sub_bars:
                        eval_high = max(max(float(sb["high"]) for sb in sub_bars), float(candle["close"]))
                        eval_low = min(min(float(sb["low"]) for sb in sub_bars), float(candle["close"]))
                    else:
                        eval_high = float(candle["close"])
                        eval_low = float(candle["close"])
                # Track E2 limit-order fill strictly BEFORE TP1 hits (V3).
                if (is_v3_ladder and int(ladder.get("hit_index") or 0) == 0
                        and not ladder.get("e2_filled")
                        and not ladder.get("e2_canceled")):
                    e2_px = float(ladder.get("entry_2") or 0.0)
                    if e2_px > 0:
                        filled = (eval_low <= e2_px) if direction_u == "LONG" else (eval_high >= e2_px)
                        if filled:
                            e1_px = float(ladder.get("entry_1") or ladder.get("entry") or 0.0)
                            ew = list(ladder.get("entry_weights") or (50.0, 50.0))
                            w1 = float(ew[0]) if len(ew) >= 1 and float(ew[0]) > 0 else 50.0
                            w2 = float(ew[1]) if len(ew) >= 2 and float(ew[1]) > 0 else 50.0
                            eff = ((w1 * e1_px + w2 * e2_px) / (w1 + w2)) if e1_px > 0 else e2_px
                            ladder["e2_filled"] = True
                            ladder["effective_entry"] = float(eff)
                            ladder["filled_weight_frac"] = 1.0
                            if self.trailing_stop_enabled:
                                be_buf = float(ladder.get("be_buffer_pct") or SM_BE_BUFFER_PCT)
                                t_stops = list(ladder.get("trail_stops") or [])
                                if t_stops:
                                    t_stops[0] = float(eff * (1.0 + sign_dir * be_buf))
                                    ladder["trail_stops"] = t_stops
                            ladder_changed = True
                if not self.trailing_stop_enabled:
                    ladder = _freeze_ladder_stop(ladder)
                step_out = advance_ladder(
                    ladder, eval_high, eval_low)
                updated = step_out.get("state") or ladder
                ev_list = list(step_out.get("events") or ())
                if updated != ladder or ev_list:
                    ladder_changed = True
                ladder = updated
                if not self.trailing_stop_enabled:
                    ladder = _freeze_ladder_stop(ladder)
                for ev in ev_list:
                    ev_name = str(ev.get("event") or "").upper()
                    if ev_name in {"TP1", "TP2"}:
                        tp_num = int(ev_name[2:])
                        if tp_num == 1 and is_v3_ladder:
                            ladder["tp1_hit_ms"] = stamp
                            e2_px = float(ladder.get("entry_2") or 0.0)
                            e1_px = float(ladder.get("entry_1") or ladder.get("entry") or 0.0)
                            if e2_px > 0 and not ladder.get("e2_filled"):
                                ew = list(ladder.get("entry_weights") or (50.0, 50.0))
                                w1 = float(ew[0]) if len(ew) >= 1 and float(ew[0]) > 0 else 50.0
                                w2 = float(ew[1]) if len(ew) >= 2 and float(ew[1]) > 0 else 50.0
                                ladder["e2_canceled"] = True
                                ladder["filled_weight_frac"] = float(w1 / (w1 + w2))
                                ladder["effective_entry"] = float(e1_px)
                                if self.trailing_stop_enabled and e1_px > 0:
                                    be_buf = float(ladder.get("be_buffer_pct") or SM_BE_BUFFER_PCT)
                                    be_sl = float(e1_px * (1.0 + sign_dir * be_buf))
                                    t_stops = list(ladder.get("trail_stops") or [])
                                    if t_stops:
                                        t_stops[0] = be_sl
                                        ladder["trail_stops"] = t_stops
                                    if int(ladder.get("hit_index") or 0) == 1:
                                        ladder["current_sl"] = be_sl
                            else:
                                ladder["filled_weight_frac"] = 1.0
                            ladder_changed = True
                        tp_price = float(ev.get("target") or (
                            targets[tp_num - 1] if tp_num <= len(targets)
                            else candle["close"]))
                        new_tp_hits.append((tp_num, tp_price, display_ts_ms))
                    elif ev_name in {"STOP", "TRAIL_STOP"}:
                        exit_px = float(ev.get("stop")
                                        or ladder.get("current_sl")
                                        or ladder.get("original_sl")
                                        or candle["close"])
                        norm_reason = (
                            "TRAIL_STOP"
                            if self.trailing_stop_enabled and ev_name == "TRAIL_STOP"
                            else "STOP")
                        own_exit = {
                            "reason": norm_reason,
                            "time_ms": display_ts_ms,
                            "price": exit_px,
                        }
                    elif ev_name == "LADDER_COMPLETE":
                        exit_px = float(targets[-1] if targets else candle["close"])
                        norm_reason = (
                            "TP3" if int(ladder.get("hit_index") or 0) >= 3
                            else "LADDER_COMPLETE")
                        own_exit = {
                            "reason": norm_reason,
                            "time_ms": display_ts_ms,
                            "price": exit_px,
                        }
                if ladder.get("closed"):
                    if own_exit is None:
                        own_exit = {
                            "reason": "LADDER_COMPLETE",
                            "time_ms": display_ts_ms,
                            "price": float(targets[-1] if targets else candle["close"]),
                        }
                    break

        # 2b. Post-TP1 / pre-TP2 closed-candle reversal exit (V3 only).
        # Fetched lazily ONLY for open trades currently sitting between TP1 and TP2.
        if (own_exit is None and ladder and not ladder.get("closed")
                and is_v3_ladder and self.trailing_stop_enabled
                and int(ladder.get("hit_index") or 0) == 1):
            mon_tf = str(ladder.get("reversal_monitor_tf")
                         or SM_REVERSAL_MONITOR_TF.get(str(timeframe or "").lower(), "15m")).lower()
            tp1_open_ms = int(ladder.get("tp1_hit_ms") or new_last_candle_ms or 0)
            tp1_close_ms = (tp1_open_ms + tf_dur_ms - 1) if tp1_open_ms > 0 else 0
            last_rev_ms = int(ladder.get("last_reversal_check_ms") or 0)
            after_ms = max(tp1_close_ms, last_rev_ms)
            mon_tf_ms = {"15m": 900_000, "30m": 1_800_000, "1h": 3_600_000,
                         "4h": 14_400_000, "1d": 86_400_000}.get(mon_tf, 900_000)
            mon_due = (
                last_rev_ms <= 0 or now_ms <= 0
                or (now_ms >= last_rev_ms + (2 * mon_tf_ms if (last_rev_ms % mon_tf_ms) == 0 else mon_tf_ms))
            )
            mon_frame = None
            if mon_due:
                loader = self.monitor_candle_loader or fetch_monitor_candles
                try:
                    try:
                        mon_frame = loader(asset, mon_tf, now_ms=now_ms)
                    except TypeError:
                        mon_frame = loader(asset, mon_tf)
                except Exception:
                    mon_frame = None
            if mon_frame is not None and len(mon_frame) >= 22:
                targets_l = [float(x) for x in (ladder.get("targets") or ())]
                tp1_px = targets_l[0] if targets_l else 0.0
                curr_sl_px = float(ladder.get("current_sl") or 0.0)
                rev = detect_reversal_candle(
                    mon_frame, direction_u, after_ms=after_ms, now_ms=now_ms,
                    timeframe=mon_tf, tp1=tp1_px, current_sl=curr_sl_px)
                if "timestamp" in getattr(mon_frame, "columns", ()):
                    try:
                        import pandas as pd
                        latest_mon_ms = 0
                        for raw_ts in mon_frame["timestamp"].tail(5).tolist():
                            ts_v = pd.Timestamp(raw_ts)
                            ts_v = ts_v.tz_localize("UTC") if ts_v.tzinfo is None else ts_v.tz_convert("UTC")
                            ms_v = int(ts_v.timestamp() * 1000)
                            if (ms_v + mon_tf_ms) <= now_ms:
                                latest_mon_ms = max(latest_mon_ms, ms_v)
                        if latest_mon_ms > int(ladder.get("last_reversal_check_ms") or 0):
                            ladder["last_reversal_check_ms"] = latest_mon_ms
                            ladder_changed = True
                    except Exception:
                        pass
                if rev is not None:
                    rev_ms = int(rev["timestamp_ms"]) + mon_tf_ms
                    # Do not fire after an earlier confirmed wallet exit.
                    if wallet_exit is None or rev_ms <= int(wallet_exit["time_ms"]):
                        own_exit = {
                            "reason": "CANDLE_REVERSAL",
                            "time_ms": rev_ms,
                            "price": float(rev["close"]),
                            "pattern": str(rev["pattern"]),
                            "pattern_fa": str(rev["pattern_fa"]),
                            "monitor_tf": mon_tf,
                        }
                        ladder["closed"] = True
                        ladder["exit_pattern"] = str(rev["pattern"])
                        ladder["exit_pattern_fa"] = str(rev["pattern_fa"])
                        ladder["exit_monitor_tf"] = mon_tf
                        ladder_changed = True

        # 3. Resolve exit precedence: wallet exit wins when earlier or equal.
        chosen_exit: dict[str, Any] | None = None
        if wallet_exit and own_exit:
            chosen_exit = (wallet_exit
                           if wallet_exit["time_ms"] <= own_exit["time_ms"]
                           else own_exit)
        else:
            chosen_exit = wallet_exit or own_exit

        updates: dict[str, Any] = {}
        # Persist last_event_check_ms only when state actually changed, events
        # were seen, or the 10-minute heartbeat elapsed (cuts ~90% of writes).
        state_dirty = bool(
            events or new_last_candle_ms > last_candle_ms
            or ladder_changed or chosen_exit is not None)
        if now_ms > cursor_ms and (state_dirty or (now_ms - cursor_ms) >= 600_000):
            updates["last_event_check_ms"] = now_ms
        if new_last_candle_ms > last_candle_ms:
            updates["last_candle_ms"] = new_last_candle_ms
        if ladder_changed:
            updates["ladder"] = ladder
            trade["ladder"] = ladder

        # Emit TP1/TP2 replies (paired with charts) for hits strictly before any exit.
        exit_cutoff = chosen_exit["time_ms"] if chosen_exit else None
        if publication_ready:
            for tp_idx, tp_px, tp_ms in new_tp_hits:
                if exit_cutoff is None or tp_ms < exit_cutoff:
                    self._enqueue_tp_hit(
                        trade, tp_index=tp_idx, price=tp_px,
                        hit_time_ms=tp_ms, now_ms=now_ms, bundle=bundle)

        if chosen_exit is not None:
            still_open, fresh_open = _cohort_still_open_counts(
                trade, position_map,
                qualified_wallets=(qualified_wallets if self.require_tiered_wallets else None))
            next_status = ("CLOSED"
                           if (still_open == 0 or fresh_open >= self.minimum_wallets)
                           else "EXITED_WAITING_COHORT_FLAT")
            exit_detail = str(chosen_exit.get("detail") or "").strip()
            if exit_detail:
                ladder["exit_detail"] = exit_detail
                updates["ladder"] = ladder
                trade["ladder"] = ladder
            updates.update({
                "status": next_status,
                "exit_reason": chosen_exit["reason"],
                "exit_price": str(chosen_exit["price"] or ""),
                "exit_time_ms": int(chosen_exit["time_ms"] or now_ms),
            })
            self.store.update_aggregate_trade(trade_id, **updates)
            trade.update(updates)
            hit_tps = int(ladder.get("hit_index") or 0)
            if publication_ready:
                if bundle is None:
                    bundle = self._load_bundle(asset, bundle_cache)
                self._enqueue_exit(
                    trade, reason=chosen_exit["reason"],
                    price=float(chosen_exit["price"] or 0.0),
                    exit_time_ms=int(chosen_exit["time_ms"] or now_ms),
                    hit_tps=hit_tps, bundle=bundle, now_ms=now_ms,
                    pattern_fa=str(chosen_exit.get("pattern_fa") or ""),
                    pattern_code=str(chosen_exit.get("pattern") or ""),
                    monitor_tf=str(chosen_exit.get("monitor_tf") or ""),
                    exit_detail=exit_detail)
            if next_status == "CLOSED":
                self._candidates.pop(trade_id, None)
            if (str(chosen_exit.get("reason") or "").upper() == "WHALE_FLIP"
                    and chosen_exit.get("flip_opposite_direction") in {"LONG", "SHORT"}):
                return {
                    "source_trade_id": trade_id,
                    "source_public_code": trade_public_code(trade) or trade_id,
                    "asset": asset,
                    "market": market,
                    "direction": str(chosen_exit["flip_opposite_direction"]),
                    "opposite_wallets": dict(chosen_exit.get("flip_opposite_wallets") or {}),
                    "opposite_usd": float(chosen_exit.get("flip_opposite_usd") or 0.0),
                    "exit_wallet": str(chosen_exit.get("flip_exit_wallet") or ""),
                    "exit_usd": float(chosen_exit.get("flip_exit_usd") or 0.0),
                    "price": float(chosen_exit.get("price") or 0.0),
                    "time_ms": int(chosen_exit.get("time_ms") or now_ms),
                }
            return None
        elif updates:
            self.store.update_aggregate_trade(trade_id, **updates)
            trade.update(updates)
        return None

    def _publish_symbol_continuations(
        self, open_trades: Iterable[Mapping[str, Any]], *,
        qualified_wallets: set[str], now_ms: int,
    ) -> None:
        current_start = _window_start(now_ms)
        prev_start = current_start - ACTIVITY_WINDOW_MS
        if prev_start < 0:
            return
        label = _window_label(prev_start, current_start)
        for trade in open_trades:
            if str(trade.get("status") or "").upper() != "OPEN":
                continue
            created_at = int(trade.get("created_at_ms") or 0)
            if current_start <= created_at:
                continue
            if not self._has_entry_outbox(trade):
                continue
            asset = str(trade.get("asset") or "")
            market = str(trade.get("market") or "PERP").upper()
            direction = str(trade.get("direction") or "").upper()
            key = ("SYMBOL_ACTIVITY", asset, market, direction, prev_start)
            if key in self._checked_activity_windows:
                continue
            if self.store.has_aggregate_outbox(
                    kind="SYMBOL_ACTIVITY", asset=asset, market=market,
                    direction=direction, window_start_ms=prev_start):
                self._checked_activity_windows.add(key)
                continue
            events = self.store.events_for_asset_since(
                asset, since_ms=max(prev_start, created_at),
                end_ms=current_start - 1)
            summary = symbol_continuation_summary(
                events, asset=asset, market=market, direction=direction,
                start_ms=prev_start, end_ms=current_start,
                allowed_wallets=(qualified_wallets if self.require_tiered_wallets else None),
                after_ms=created_at + 1,
            )
            self._checked_activity_windows.add(key)
            if summary is None:
                continue
            # Owner rule (2026-12-24): a symbol continuation is part of the
            # 2h report flow — only when same-direction window volume > $200k.
            try:
                cont_vol = float(summary.get("total_notional_usd") or 0.0)
            except (TypeError, ValueError):
                cont_vol = 0.0
            if cont_vol <= REPORT_MIN_SYMBOL_USD:
                continue
            text = format_symbol_activity_fa(
                summary, window_label=label,
                trade_id=str(trade.get("trade_id") or ""),
                public_code=trade_public_code(trade))
            self.store.create_aggregate_outbox(
                kind="SYMBOL_ACTIVITY",
                trade_id=str(trade.get("trade_id") or ""),
                asset=asset, market=market, direction=direction,
                window_start_ms=prev_start,
                reply_to_message_id=int(trade.get("root_text_message_id") or 0),
                payload_text=text,
                payload=summary,
                destination="PRIMARY",
                initial_status="PENDING",
                now_ms=now_ms,
            )

    def _publish_global_activity(
        self, open_positions: Iterable[PositionState], *,
        selected_wallets: set[str], wallet_tiers: Mapping[str, str],
        now_ms: int,
    ) -> None:
        if not self.details_enabled:
            return
        current_start = _window_start(now_ms)
        prev_start = current_start - ACTIVITY_WINDOW_MS
        if prev_start < 0:
            return
        key = ("ACTIVITY", "", "", "", prev_start)
        if key in self._checked_activity_windows:
            return
        if self.store.has_aggregate_outbox(
                kind="ACTIVITY", asset="", market="", direction="",
                window_start_ms=prev_start):
            self._checked_activity_windows.add(key)
            return
        target_market = str(self.market or "PERP").strip().upper()
        open_list = [
            pos for pos in (open_positions or ())
            if str(getattr(pos, "market", "PERP") or "PERP").upper() == target_market
        ]
        events = [
            ev for ev in self.store.events_between(start_ms=prev_start, end_ms=current_start)
            if str(getattr(ev, "market", "PERP") or "PERP").upper() == target_market
        ]
        allowed = selected_wallets or None
        ref_map = (reference_prices(open_list)
                   if self.max_entry_deviation is not None else {})
        rows = activity_summary(
            events, start_ms=prev_start, end_ms=current_start,
            open_positions=open_list,
            wallet_tiers=wallet_tiers,
            allowed_wallets=allowed,
            market=target_market,
            max_position_age_ms=self.max_position_age_ms,
            max_entry_deviation=self.max_entry_deviation,
            ref_prices=ref_map,
        )
        self._checked_activity_windows.add(key)
        # Owner rules (2026-12-24, «قوانین جدید» + Q4 answer):
        #   • ONE general report per STANDARD/GLOBAL (UTC) day — the first
        #     window after the UTC day boundary is titled as the daily
        #     report and recaps the previous full UTC day (owner: «بهصورت
        #     استاندارد و جهانی — فرقی نمی‌کنه کدوم ساعت در تهران باشه»;
        #     the Tehran +3:30 boundary is dropped);
        #   • every other window may only list symbols whose same-direction
        #     window volume exceeds $200,000;
        #   • a window with nothing meaningful gets ONE short "no significant
        #     long/short volume" card instead of an empty/dust report.
        day_offset = int(prev_start) % 86_400_000
        is_general = day_offset < 2 * 3_600_000
        if is_general:
            # Previous FULL UTC day recap: re-read events since the
            # previous UTC midnight.  The window-scoped ``events`` list
            # above stays untouched so the active-2h counters remain
            # window-true.
            day_start_ms = int(prev_start) - day_offset - 86_400_000
            day_events = [
                ev for ev in self.store.events_between(
                    start_ms=day_start_ms, end_ms=int(prev_start))
                if str(getattr(ev, "market", "PERP") or "PERP").upper()
                == target_market
            ]
            rows = activity_summary(
                day_events, start_ms=day_start_ms, end_ms=int(prev_start),
                open_positions=open_list, wallet_tiers=wallet_tiers,
                allowed_wallets=allowed, market=target_market,
                max_position_age_ms=self.max_position_age_ms,
                max_entry_deviation=self.max_entry_deviation,
                ref_prices=ref_map,
            )
        rows = [
            row for row in rows
            if max(float(row.get("long_window_usd") or 0.0),
                   float(row.get("short_window_usd") or 0.0))
            > REPORT_MIN_SYMBOL_USD
        ]
        if not rows:
            self.store.create_aggregate_outbox(
                kind="ACTIVITY", trade_id="", asset="", market="",
                direction="", window_start_ms=prev_start,
                payload_text=format_activity_quiet_fa(
                    _window_label(prev_start, current_start),
                    period=("در ۲۴ ساعت گذشته" if is_general
                            else "در ۲ ساعت اخیر")),
                destination="DETAILS", initial_status="PENDING",
                now_ms=now_ms)
            return
        active_2h_wallets = len({
            str(getattr(ev, "wallet", "") or "").strip().lower()
            for ev in events
            if prev_start <= int(getattr(ev, "event_time_ms", 0) or 0) < current_start
            and str(getattr(ev, "wallet", "") or "").strip()
            and (allowed is None or str(getattr(ev, "wallet", "") or "").strip().lower() in allowed)
            and str(getattr(getattr(ev, "base_event_type", ""), "value",
                            getattr(ev, "base_event_type", ""))).upper()
            in {"OPEN", "REVERSE", "INCREASE", "REDUCE", "CLOSE", "LIQUIDATION"}
        })
        open_wallets = len({
            str(getattr(pos, "wallet", "") or "").strip().lower()
            for pos in open_list
            if getattr(pos, "is_open", False)
            and str(getattr(pos, "wallet", "") or "").strip()
            and (allowed is None or str(getattr(pos, "wallet", "") or "").strip().lower() in allowed)
            and is_fresh_position(
                pos,
                ref_price=ref_map.get(
                    (str(getattr(pos, "asset", "") or "").strip(), target_market),
                    Decimal("0")),
                now_ms=current_start,
                max_age_ms=self.max_position_age_ms,
                max_deviation=self.max_entry_deviation,
            )
        })
        total_gold = sum(1 for t in wallet_tiers.values() if t in (GOLD, DIAMOND))
        fresh_hours = (int(self.max_position_age_ms // 3_600_000)
                       if self.max_position_age_ms else 0)
        fresh_dev_pct = (int(round(float(self.max_entry_deviation) * 100))
                         if self.max_entry_deviation else 0)
        pages = format_global_activity_pages_fa(
            rows, window_label=_window_label(prev_start, current_start),
            report_title=("📊 <b>VIVA-HYPERMONEY-SIGNALS · گزارش کلی روز</b>"
                          if is_general else None),
            total_gold_wallets=total_gold,
            active_wallet_count=active_2h_wallets,
            open_wallet_count=open_wallets,
            tracked_wallet_count=len(selected_wallets),
            generated_at_ms=current_start,
            fresh_window_hours=fresh_hours,
            fresh_deviation_pct=fresh_dev_pct,
        )
        for page_idx, text in enumerate(pages, start=1):
            self.store.create_aggregate_outbox(
                kind="ACTIVITY",
                asset="" if page_idx == 1 else f"PAGE:{page_idx}",
                market="", direction="",
                window_start_ms=prev_start,
                payload_text=text,
                payload={"rows": rows if page_idx == 1 else [],
                         "total_gold_wallets": total_gold,
                         "active_wallet_count": active_2h_wallets,
                         "open_wallet_count": open_wallets,
                         "tracked_wallet_count": len(selected_wallets),
                         "page": page_idx, "total_pages": len(pages)},
                destination="DETAILS",
                initial_status="PENDING",
                now_ms=now_ms + page_idx - 1,
            )

    def _trim_window_cache(self, now_ms: int) -> None:
        cutoff = _window_start(now_ms) - 4 * ACTIVITY_WINDOW_MS
        if len(self._checked_activity_windows) > 256:
            self._checked_activity_windows = {
                item for item in self._checked_activity_windows
                if item[4] >= cutoff
            }

    def _open_trade_from_cohort(
        self, cohort: OpenCohort, *, bundle, live_price: float,
        active_trades: list[dict[str, Any]],
        position_map: Mapping[tuple[str, str, str], PositionState],
        now_ms: int, publication_ready: bool,
        extra_meta: Mapping[str, Any] | None = None,
    ) -> bool:
        aggregate = self._build_candidate(
            cohort, bundle, live_price=(live_price if live_price > 0 else None))
        if aggregate is None:
            return False
        ladder = copy.deepcopy(aggregate.ladder or {})
        if not self.trailing_stop_enabled:
            ladder = _freeze_ladder_stop(ladder)
        trade_id = f"smagg-{cohort.signature}"
        existing_trade = self.store.get_aggregate_trade(trade_id)
        public_code = (
            trade_public_code(existing_trade)
            if existing_trade is not None
            else self.store.next_public_code(cohort.market)
        )
        # Persist per-member entry notionals so >$3M single-whale exits and
        # >=$1M flip exits remain accurate even on snapshot disappearance.
        member_notionals: dict[str, float] = {}
        for w, val in getattr(cohort, "member_notionals", ()) or ():
            fv = float(decimal_value(val))
            if w and fv > 0:
                member_notionals[str(w).strip().lower()] = round(fv, 2)
        for w in cohort.wallets:
            wl = str(w).strip().lower()
            if wl not in member_notionals:
                pos = position_map.get((wl, cohort.asset, cohort.market))
                nv = _position_notional_usd(pos)
                if nv > 0:
                    member_notionals[wl] = round(nv, 2)
        cand_meta = getattr(aggregate.candidate, "metadata", None)
        if not isinstance(cand_meta, dict):
            cand_meta = {}
            aggregate.candidate.metadata = cand_meta
        cand_meta["public_code"] = public_code
        cand_meta["artifact_signal_id"] = public_code
        if member_notionals:
            cand_meta["member_notionals"] = dict(member_notionals)
            ladder["member_notionals"] = dict(member_notionals)
        if extra_meta:
            for mk, mv in extra_meta.items():
                cand_meta[str(mk)] = mv
        ladder["public_code"] = public_code
        last_candle = _latest_closed_ms(
            bundle or aggregate.bundle, aggregate.trigger_timeframe, now_ms=now_ms)
        actual_entry = decimal_value(
            getattr(aggregate.candidate, "planned_entry", None)
            or cohort.planned_entry)
        if actual_entry <= 0:
            actual_entry = cohort.planned_entry
        record = {
            "trade_id": trade_id,
            "public_code": public_code,
            "asset": cohort.asset,
            "market": cohort.market,
            "direction": cohort.direction,
            "status": "OPEN",
            "cohort_signature": cohort.signature,
            "wallets": list(cohort.wallets),
            "position_ids": list(cohort.position_ids),
            "entries": [format(x, "f") for x in cohort.entries],
            "tier_counts": cohort.tier_counts_dict(),
            "total_notional_usd": format(cohort.total_notional_usd, "f"),
            "average_entry": format(cohort.average_entry, "f"),
            "entry_low": format(cohort.entry_low, "f"),
            "entry_high": format(cohort.entry_high, "f"),
            "planned_entry": format(actual_entry, "f"),
            "first_entry_anchor": format(cohort.first_entry_anchor, "f"),
            "first_entry_ms": int(cohort.first_entry_ms),
            "trigger_timeframe": aggregate.trigger_timeframe,
            "pattern_name": aggregate.pattern_name,
            "stop_price": str(aggregate.stop_price),
            "targets": [str(x) for x in aggregate.targets],
            "candidate": _candidate_snapshot(aggregate),
            "ladder": ladder,
            "last_candle_ms": last_candle,
            "last_event_check_ms": now_ms,
            "created_at_ms": now_ms,
            "updated_at_ms": now_ms,
        }
        if not self.store.create_aggregate_trade(record):
            return False
        # Do not pin full OHLCV DataFrames in RAM across hours; fresh
        # bundles are injected on entry/TP/exit chart rendering.
        self._candidates[trade_id] = _with_fields(aggregate, bundle=None)
        active_trades.append(record)
        if publication_ready:
            self._enqueue_entry(
                record, bundle=(bundle or aggregate.bundle), now_ms=now_ms)
        return True

    def _build_flip_cohort(
        self, flip: Mapping[str, Any], *,
        position_map: Mapping[tuple[str, str, str], PositionState],
        wallet_tiers: Mapping[str, str],
        fallback_price: float,
    ) -> OpenCohort | None:
        asset = str(flip.get("asset") or "")
        market = str(flip.get("market") or "PERP").upper()
        opp_dir = str(flip.get("direction") or "").upper()
        if not asset or opp_dir not in {"LONG", "SHORT"}:
            return None
        opp_map = flip.get("opposite_wallets") or {}
        if not opp_map:
            return None
        ordered = sorted(opp_map.items(), key=lambda kv: (-float(kv[1] or 0.0), str(kv[0])))
        wallets: list[str] = []
        pids: list[str] = []
        entries: list[Decimal] = []
        m_notionals: list[tuple[str, Decimal]] = []
        t_counts: dict[str, int] = {}
        first_ms = int(flip.get("time_ms") or _now_ms())
        fb_dec = decimal_value(fallback_price)
        for raw_w, raw_usd in ordered:
            w = str(raw_w).strip().lower()
            if not w:
                continue
            pos = position_map.get((w, asset, market))
            pos_ok = (pos is not None and getattr(pos, "is_open", False)
                      and direction_of_size(getattr(pos, "signed_size", 0)) == opp_dir)
            entry_dec = decimal_value(getattr(pos, "entry_price", 0)) if pos_ok else Decimal("0")
            if entry_dec <= 0:
                entry_dec = fb_dec
            if entry_dec <= 0:
                continue
            pid = _effective_position_id(pos) if pos_ok else f"flip:{w}:{first_ms}"
            if pos_ok and int(getattr(pos, "opened_at_ms", 0) or 0) > 0:
                first_ms = min(first_ms, int(getattr(pos, "opened_at_ms", 0)))
            usd_dec = max(decimal_value(raw_usd),
                          decimal_value(_position_notional_usd(pos)) if pos_ok else Decimal("0"))
            wallets.append(w)
            pids.append(pid)
            entries.append(entry_dec)
            m_notionals.append((w, usd_dec))
            wt = str(wallet_tiers.get(w) or "").strip().upper()
            if wt:
                t_counts[wt] = t_counts.get(wt, 0) + 1
        if not wallets:
            return None
        low, high = min(entries), max(entries)
        mid = (low + high) / Decimal(2)
        avg = sum(entries, Decimal("0")) / Decimal(len(entries))
        total_usd = max(sum((v for _, v in m_notionals), Decimal("0")),
                        decimal_value(flip.get("opposite_usd")))
        sig = hashlib.sha256(
            f"FLIP|{flip.get('source_trade_id')}|{opp_dir}".encode("utf-8")
        ).hexdigest()[:24]
        return OpenCohort(
            asset=asset, market=market, direction=opp_dir,
            wallets=tuple(wallets), position_ids=tuple(pids), entries=tuple(entries),
            entry_low=low, entry_high=high, planned_entry=mid,
            first_entry_anchor=entries[0], first_entry_ms=first_ms,
            signature=sig, total_notional_usd=total_usd, average_entry=avg,
            tier_counts=tuple((k, t_counts[k]) for k in (DIAMOND, GOLD, SILVER) if t_counts.get(k)),
            member_notionals=tuple(m_notionals),
        )

    def step(self, *, now_ms: int | None = None,
             publication_ready: bool = False) -> dict[str, int]:
        """Run one durable monitoring + outbox-scheduling pass."""
        now = int(now_ms or _now_ms())
        self._trim_window_cache(now)
        selected_wallets, qualified_wallets, wallet_tiers = self._wallet_context(now)
        open_positions = self.store.list_positions(open_only=True)
        position_map: dict[tuple[str, str, str], PositionState] = {}
        for pos in open_positions:
            w = str(getattr(pos, "wallet", "") or "").strip().lower()
            a = str(getattr(pos, "asset", "") or "").strip()
            m = str(getattr(pos, "market", "PERP") or "PERP").upper()
            if w and a:
                position_map[(w, a, m)] = pos

        bundle_cache: dict[str, Any] = {}
        active_trades = self.store.list_aggregate_trades(
            statuses=("OPEN", "EXITED_WAITING_COHORT_FLAT"))
        pending_flips: list[dict[str, Any]] = []
        sel_filter = selected_wallets or None
        for trade in active_trades:
            self._apply_user_flip_if_requested(trade, now_ms=now)
            flip_req = self._monitor_trade(
                trade, position_map,
                qualified_wallets=qualified_wallets,
                selected_wallets=sel_filter,
                bundle_cache=bundle_cache,
                publication_ready=publication_ready,
                now_ms=now,
            )
            if flip_req is not None:
                pending_flips.append(flip_req)

        # Reload active list after monitoring (exits/closures may have freed a side).
        active_trades = self.store.list_aggregate_trades(
            statuses=("OPEN", "EXITED_WAITING_COHORT_FLAT"))
        created_count = 0

        # Enter opposite-direction trades triggered by WHALE_FLIP immediately
        # (bypasses the 3-wallet count gate because >$5M opposite + >=$1M exit).
        for flip in pending_flips:
            f_asset = str(flip.get("asset") or "")
            f_market = str(flip.get("market") or "PERP").upper()
            f_dir = str(flip.get("direction") or "").upper()
            if any(
                str(t.get("asset") or "") == f_asset
                and str(t.get("market") or "PERP").upper() == f_market
                and str(t.get("direction") or "").upper() == f_dir
                and str(t.get("status") or "").upper() in {"OPEN", "EXITED_WAITING_COHORT_FLAT"}
                for t in active_trades
            ):
                continue
            bundle = self._load_bundle(f_asset, bundle_cache)
            live_price = _resolve_live_price(
                f_asset, bundle, open_positions, market=f_market, now_ms=now)
            fb_px = live_price or float(flip.get("price") or 0.0)
            flip_cohort = self._build_flip_cohort(
                flip, position_map=position_map, wallet_tiers=wallet_tiers,
                fallback_price=fb_px)
            if flip_cohort is None:
                continue
            gate_ok, _gate_why = self._direction_gate_ok(
                asset=f_asset, market=f_market, direction=f_dir,
                cohort_notional=flip_cohort.total_notional_usd,
                position_map=position_map, now_ms=now)
            if not gate_ok:
                continue
            if self._open_trade_from_cohort(
                flip_cohort, bundle=bundle, live_price=fb_px,
                active_trades=active_trades, position_map=position_map,
                now_ms=now, publication_ready=publication_ready,
                extra_meta={
                    "whale_flip_from": str(flip.get("source_public_code") or ""),
                    "whale_flip_source_trade_id": str(flip.get("source_trade_id") or ""),
                    "whale_flip_opposite_usd": round(float(flip.get("opposite_usd") or 0.0), 2),
                    "whale_flip_exit_usd": round(float(flip.get("exit_usd") or 0.0), 2),
                },
            ):
                created_count += 1

        cohort_wallet_filter: set[str] | None
        if self.require_tiered_wallets:
            cohort_wallet_filter = qualified_wallets
        else:
            cohort_wallet_filter = selected_wallets or None

        cohorts = open_cohorts(
            open_positions,
            selected_wallets=cohort_wallet_filter,
            wallet_tiers=wallet_tiers,
            minimum_wallets=self.minimum_wallets,
            market=str(self.market or "PERP").strip().upper(),
            now_ms=now,
            max_position_age_ms=self.max_position_age_ms,
            max_entry_deviation=self.max_entry_deviation,
        )
        for cohort in cohorts:
            # Owner rule (2026-12-24): dust cohorts are never trades — a
            # cohort needs ≥3 wallets & > $1M cumulative, or ≥2 wallets &
            # cumulative ≥ the asset floor (BTC $1M / ETH $500k / alts $300k).
            if not cohort_value_qualifies(
                    cohort.asset, cohort.wallet_count,
                    cohort.total_notional_usd):
                continue
            # Skip candle loading/copying when an active same-direction trade
            # already blocks this cohort (reduces Railway CPU/RAM on every tick).
            if any(
                str(t.get("asset") or "") == cohort.asset
                and str(t.get("market") or "PERP").upper() == cohort.market
                and str(t.get("direction") or "").upper() == cohort.direction
                and str(t.get("status") or "").upper() in {"OPEN", "EXITED_WAITING_COHORT_FLAT"}
                for t in active_trades
            ):
                continue
            bundle = self._load_bundle(cohort.asset, bundle_cache)
            live_price = (
                self._fresh_live_price(
                    cohort.asset, bundle, open_positions,
                    market=cohort.market, now_ms=now)
                if publication_ready else _resolve_live_price(
                    cohort.asset, bundle, open_positions,
                    market=cohort.market, now_ms=now)
            )
            current_price = live_price or float(cohort.planned_entry)
            if self._blocked_by_existing(
                    cohort, active_trades, current_price=current_price):
                continue
            gate_ok, _gate_why = self._direction_gate_ok(
                asset=cohort.asset, market=cohort.market,
                direction=cohort.direction,
                cohort_notional=cohort.total_notional_usd,
                position_map=position_map, now_ms=now)
            if not gate_ok:
                continue
            if self._open_trade_from_cohort(
                cohort, bundle=bundle, live_price=(live_price if live_price > 0 else 0.0),
                active_trades=active_trades, position_map=position_map,
                now_ms=now, publication_ready=publication_ready,
            ):
                created_count += 1

        open_trades = [t for t in active_trades
                       if str(t.get("status") or "").upper() == "OPEN"]
        if publication_ready:
            for trade in open_trades:
                if not self._has_entry_outbox(trade):
                    bundle = self._load_bundle(str(trade["asset"]), bundle_cache)
                    if bundle is not None and isinstance(trade, dict):
                        fresh_lp = self._fresh_live_price(
                            str(trade["asset"]), bundle, open_positions,
                            market=str(trade.get("market") or "PERP"), now_ms=now)
                    old_entry = float(decimal_value(trade.get("planned_entry") or 0))
                    age_ms = now - int(trade.get("created_at_ms") or now)
                    drifted = (
                        fresh_lp > 0 and old_entry > 0
                        and abs(fresh_lp - old_entry) / old_entry > self.reanchor_min_drift
                    )
                    ladder_map = trade.get("ladder") if isinstance(trade.get("ladder"), Mapping) else {}
                    last_reanchor_ms = int(ladder_map.get("last_reanchor_at_ms") or 0)
                    first_anchor = last_reanchor_ms <= 0
                    anchor_allowed = (
                        (first_anchor and (age_ms > 90_000 or drifted))
                        or (drifted and (now - last_reanchor_ms) >= self.reanchor_min_interval_ms)
                    )
                    if fresh_lp > 0 and anchor_allowed:
                        self._reanchor_trade_to_live(
                            trade, bundle=bundle, live_price=fresh_lp, now_ms=now)
                    self._enqueue_entry(trade, bundle=bundle, now_ms=now)
            self._publish_symbol_continuations(
                open_trades, qualified_wallets=qualified_wallets, now_ms=now)
            self._publish_global_activity(
                open_positions, selected_wallets=selected_wallets,
                wallet_tiers=wallet_tiers, now_ms=now)

        return {
            "open_trades": len(open_trades),
            "active_trades": len(active_trades),
            "created_trades": created_count,
            "cohorts": len(cohorts),
        }


@dataclass
class AggregateOutboxWorker:
    store: SqlRadarStore
    publisher: Any
    details: Any = None
    max_attempts: int = 8
    separator: Any = None
    activity_reports: Any = None

    def _resolve_reply_to(self, row: Mapping[str, Any]) -> int:
        kind = str(row.get("kind") or "").upper()
        if kind not in _REPLY_KINDS:
            return 0
        trade_id = str(row.get("trade_id") or "")
        # Domino design (2026-12-19): AGGREGATE hit/exit texts reply to the
        # PREVIOUS message of their thread (entry card → hit1 → hit2 …).
        if trade_id and kind.startswith("AGGREGATE"):
            trade = self.store.get_aggregate_trade(trade_id)
            if trade:
                ladder = trade.get("ladder") or {}
                chain_tail = int(ladder.get("last_msg_id") or 0)
                if chain_tail > 0:
                    return chain_tail
                return int(trade.get("root_text_message_id") or 0)
        reply_to = int(row.get("reply_to_message_id") or 0)
        if reply_to > 0:
            return reply_to
        if trade_id:
            trade = self.store.get_aggregate_trade(trade_id)
            if trade:
                return int(trade.get("root_text_message_id") or 0)
        return 0

    def _root_chart_message_id(self, row: Mapping[str, Any]) -> int:
        trade_id = str(row.get("trade_id") or "")
        if not trade_id:
            return 0
        lookup = getattr(self.store, "root_chart_message_id", None)
        if callable(lookup):
            return int(lookup(trade_id) or 0)
        return 0

    def _resolve_chart_reply_to(self, row: Mapping[str, Any]) -> int:
        kind = str(row.get("kind") or "").upper()
        if kind not in _CHART_REPLY_KINDS:
            return 0
        trade_id = str(row.get("trade_id") or "")
        if trade_id and kind.startswith("AGGREGATE"):
            trade = self.store.get_aggregate_trade(trade_id)
            if trade:
                ladder = trade.get("ladder") or {}
                chart_tail = int(ladder.get("last_chart_msg_id") or 0)
                if chart_tail > 0:
                    return chart_tail
        return self._root_chart_message_id(row)

    def _remember_chain(self, trade_id: str, *, text_id: int = 0,
                        chart_id: int = 0) -> None:
        """Track the domino thread tails (owner rule 2026-12-19): hits reply
        to the previous message and the result chart replies to the last hit
        or the last chart before it."""
        if not trade_id or (int(text_id or 0) <= 0 and int(chart_id or 0) <= 0):
            return
        try:
            trade = self.store.get_aggregate_trade(trade_id)
            if not trade:
                return
            ladder = dict(trade.get("ladder") or {})
            if int(text_id or 0) > 0:
                ladder["last_msg_id"] = int(text_id)
            if int(chart_id or 0) > 0:
                ladder["last_chart_msg_id"] = int(chart_id)
            self.store.update_aggregate_trade(trade_id, ladder=ladder)
        except Exception:
            logger.warning("sm_chain_track_failed trade=%s", trade_id,
                           exc_info=True)

    @staticmethod
    def _message_link(sender: Any, message_id: int) -> str:
        if sender is None or int(message_id or 0) <= 0:
            return ""
        fn = getattr(sender, "message_link", None)
        if callable(fn):
            try:
                return str(fn(int(message_id)) or "")
            except Exception:
                return ""
        return ""

    @staticmethod
    def _link_keyboard(label: str, url: str) -> dict[str, Any] | None:
        if not url:
            return None
        return {"inline_keyboard": [[{"text": label, "url": url}]]}

    def _call_primary_send(self, text: str, *, reply_to: int,
                           reply_markup: dict[str, Any] | None) -> int:
        kwargs: dict[str, Any] = {}
        if reply_to > 0:
            kwargs["reply_to_message_id"] = int(reply_to)
        if reply_markup:
            kwargs["reply_markup"] = reply_markup
        if not kwargs:
            return int(self.publisher.send(text) or 0)
        try:
            return int(self.publisher.send(text, **kwargs) or 0)
        except TypeError:
            if "reply_markup" in kwargs:
                kwargs.pop("reply_markup", None)
                if kwargs:
                    try:
                        return int(self.publisher.send(text, **kwargs) or 0)
                    except TypeError:
                        return int(self.publisher.send(text) or 0)
            return int(self.publisher.send(text) or 0)

    def _send_primary_text(self, text: str, *, reply_to: int,
                           reply_markup: dict[str, Any] | None = None) -> int:
        if reply_to > 0:
            try:
                return self._call_primary_send(
                    text, reply_to=reply_to, reply_markup=reply_markup)
            except Exception as exc:
                msg = str(exc).lower()
                if "repl" in msg and ("not found" in msg or "deleted" in msg or "message" in msg):
                    return self._call_primary_send(
                        text, reply_to=0, reply_markup=reply_markup)
                raise
        return self._call_primary_send(text, reply_to=0, reply_markup=reply_markup)

    def _send_details_chart(self, chart: bytes, caption: str, *,
                            reply_to: int = 0,
                            reply_markup: dict[str, Any] | None = None) -> int:
        kwargs: dict[str, Any] = {}
        if reply_to > 0:
            kwargs["reply_to_message_id"] = int(reply_to)
        if reply_markup:
            kwargs["reply_markup"] = reply_markup
        if not kwargs:
            return int(self.details.send_chart(chart, caption) or 0)
        try:
            return int(self.details.send_chart(chart, caption, **kwargs) or 0)
        except TypeError:
            return int(self.details.send_chart(chart, caption) or 0)

    def _flip_keyboard(self, trade_id: str) -> dict[str, Any] | None:
        """«تغییر جهت» button (owner design 2026-12-19): pressing it flips the
        trade's direction in place via the sm-runtime's user-flip machinery."""
        if not trade_id:
            return None
        return {"inline_keyboard": [[{
            "text": "🔄 تغییر جهت",
            "callback_data": f"sm_flip:{trade_id}",
        }]]}

    def _attach_primary_chart_link(self, text_message_id: int,
                                   chart_message_id: int,
                                   *, trade_id: str = "") -> None:
        if int(text_message_id or 0) <= 0 or int(chart_message_id or 0) <= 0:
            return
        editor = getattr(self.publisher, "edit_reply_markup", None)
        if not callable(editor):
            return
        url = self._message_link(self.details, int(chart_message_id))
        markup = self._link_keyboard(_LINK_TO_CHART_LABEL, url)
        if not markup:
            return
        flip = self._flip_keyboard(str(trade_id or ""))
        if flip:
            rows = list(markup.get("inline_keyboard") or [])
            rows.extend(flip.get("inline_keyboard") or [])
            markup = {"inline_keyboard": rows}
        try:
            editor(int(text_message_id), markup)
        except Exception as exc:
            logger.warning(
                "smart_money_cross_link_edit_failed message_id=%s error=%s",
                int(text_message_id), str(exc)[:200])

    def deliver_once(self, *, now_ms: int | None = None) -> bool:
        now = int(now_ms or _now_ms())
        row = self.store.claim_next_aggregate_outbox(now_ms=now)
        if row is None:
            return False
        outbox_id = str(row["outbox_id"])
        destination = str(row.get("destination") or "PRIMARY").upper()
        kind = str(row.get("kind") or "").upper()
        text = str(row.get("payload_text") or "")
        text_message_id = int(row.get("text_message_id") or 0)
        sep_group = (
            f"ACTIVITY:{int(row.get('window_start_ms') or 0)}"
            if kind == "ACTIVITY" else outbox_id
        )
        try:
            if not row.get("text_sent"):
                if destination == "DETAILS":
                    target = (
                        self.activity_reports
                        if (kind == "ACTIVITY" and self.activity_reports is not None)
                        else self.details
                    )
                    if target is None:
                        self.store.mark_aggregate_outbox_retry(
                            outbox_id, error="DETAILS_CHANNEL_NOT_CONFIGURED",
                            next_attempt_ms=now, terminal=True)
                        return True
                    target_chat_id = str(getattr(target, "chat_id", "") or "")
                    if self.separator is not None:
                        self.separator.maybe_send_before(
                            target,
                            chat_id=target_chat_id,
                            group_key=sep_group)
                    send_fn = getattr(target, "send_text", None) or target.send
                    sent_id = send_fn(text)
                    text_message_id = int(sent_id or 0)
                    self.store.mark_aggregate_text_sent(outbox_id, text_message_id)
                    if self.separator is not None:
                        self.separator.mark_posted(
                            target_chat_id,
                            group_key=sep_group)
                else:
                    reply_to = self._resolve_reply_to(row)
                    initial_markup = None
                    if not row.get("chart_required") and kind in _REPLY_KINDS:
                        root_chart = self._root_chart_message_id(row)
                        initial_markup = self._link_keyboard(
                            _LINK_TO_CHART_LABEL,
                            self._message_link(self.details, root_chart))
                    if kind == "AGGREGATE":
                        # Entry card carries the «تغییر جهت» button (kept after
                        # the chart link arrives via _attach_primary_chart_link).
                        flip_markup = self._flip_keyboard(
                            str(row.get("trade_id") or ""))
                        if flip_markup:
                            rows = list((initial_markup or {}).get("inline_keyboard") or [])
                            rows.extend(flip_markup.get("inline_keyboard") or [])
                            initial_markup = {"inline_keyboard": rows}
                    if self.separator is not None:
                        self.separator.maybe_send_before(
                            self.publisher,
                            chat_id=str(getattr(self.publisher, "chat_id", "") or ""),
                            group_key=sep_group)
                    text_message_id = self._send_primary_text(
                        text, reply_to=reply_to, reply_markup=initial_markup)
                    self.store.mark_aggregate_text_sent(outbox_id, text_message_id)
                    if kind.startswith("AGGREGATE"):
                        self._remember_chain(
                            str(row.get("trade_id") or ""),
                            text_id=int(text_message_id or 0))
                    if self.separator is not None:
                        self.separator.mark_posted(
                            str(getattr(self.publisher, "chat_id", "") or ""),
                            group_key=sep_group)
            if row.get("chart_required") and not row.get("chart_sent"):
                chart = bytes(row.get("chart_bytes") or b"")
                if not chart or self.details is None:
                    self.store.mark_aggregate_chart_sent(outbox_id, 0)
                else:
                    caption = format_chart_caption(text, limit=1024)
                    chart_reply_to = self._resolve_chart_reply_to(row)
                    signal_url = self._message_link(self.publisher, text_message_id)
                    chart_markup = self._link_keyboard(
                        _LINK_TO_SIGNAL_LABEL, signal_url)
                    if self.separator is not None:
                        self.separator.maybe_send_before(
                            self.details,
                            chat_id=str(getattr(self.details, "chat_id", "") or ""),
                            group_key=f"CHART:{outbox_id}")
                    chart_id = self._send_details_chart(
                        chart, caption, reply_to=chart_reply_to,
                        reply_markup=chart_markup)
                    self.store.mark_aggregate_chart_sent(
                        outbox_id, int(chart_id or 0))
                    if kind.startswith("AGGREGATE") and int(chart_id or 0) > 0:
                        self._remember_chain(
                            str(row.get("trade_id") or ""),
                            chart_id=int(chart_id))
                    if self.separator is not None:
                        self.separator.mark_posted(
                            str(getattr(self.details, "chat_id", "") or ""),
                            group_key=f"CHART:{outbox_id}")
                    if destination == "PRIMARY":
                        self._attach_primary_chart_link(
                            text_message_id, chart_id,
                            trade_id=str(row.get("trade_id") or ""))
            self.store.finish_aggregate_outbox(outbox_id, delivered_at_ms=now)
            return True
        except Exception as exc:
            attempts = int(row.get("delivery_attempts") or 1)
            retryable = getattr(exc, "retryable", True)
            retry_after = int(getattr(exc, "retry_after_seconds", 0) or 0)
            delay_s = max(retry_after, min(900, 15 * (2 ** min(attempts, 6))))
            terminal = (not retryable) or attempts >= max(1, int(self.max_attempts))
            self.store.mark_aggregate_outbox_retry(
                outbox_id, error=str(exc)[:300],
                next_attempt_ms=now + delay_s * 1000, terminal=terminal)
            logger.warning("smart_money_aggregate_delivery_failed outbox_id=%s error=%s",
                           outbox_id, str(exc)[:200])
            return True

    def run(self, stop_event: threading.Event, *,
            ready: Callable[[], bool] | None = None,
            poll_seconds: float = 2.0) -> None:
        while not stop_event.is_set():
            if ready is not None and not ready():
                stop_event.wait(max(0.5, float(poll_seconds)))
                continue
            try:
                worked = self.deliver_once()
            except Exception:
                logger.exception("smart_money_aggregate_outbox_deliver_failed")
                stop_event.wait(max(3.0, float(poll_seconds)))
                continue
            if not worked:
                stop_event.wait(max(0.5, float(poll_seconds)))
