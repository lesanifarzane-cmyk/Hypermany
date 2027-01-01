"""VIVA live dashboard (owner 2026-12-27).

Read-only web view over the data the system ALREADY produces -- futures
position states + spot cooldown states in ``bot_kv`` and the durable
``sm_outcome_events`` log.  No venue calls, no background loops, no new
service: the routes ride on the Flask/waitress app that already serves
/health in the same Railway container, and they only run while the
owner's browser tab is open (5s poll, paused when the tab is hidden).

Activation is deliberate and costs nothing until then:
``VIVA_WEB_ENABLED=1`` AND ``VIVA_WEB_TOKEN`` set in the environment.
With either missing the installer registers nothing (production
behavior is byte-identical to before).

Surfaces:
  GET  /viva            dashboard page (login form when unauthenticated)
  POST /viva/login      key -> httponly cookie
  POST /viva/logout     clear the cookie
  GET  /viva/api/state  JSON snapshot: open futures/spot cards with
                        per-TP ticks, live price + move %, recent
                        closes, anchored + 24h lane stats (same cohort
                        numbers as the bot).  ?price=0 skips the live
                        price enrichment.
  GET  /viva/manifest.webmanifest, /viva/sw.js, /viva/logo.png,
       /viva/icon-192.png, /viva/icon-512.png, /viva/apple-touch-icon.png,
       /viva/favicon.png
                        PWA shell assets (owner 2026-12-27): installable
                        app with the VIVA-MON.labs brand; the service
                        worker caches ONLY these static files, every
                        API/page request stays network-live.
"""
from __future__ import annotations

import hmac
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

_logger = logging.getLogger(__name__)

_ENABLED_VALUES = {"1", "true", "yes", "on"}
_COOKIE = "viva_key"
# RLock: _state_cached builds under the lock and _price_map re-enters it
# on the same thread (a plain Lock deadlocked the state endpoint).
_CACHE_LOCK = threading.RLock()
_CACHE: dict[str, Any] = {"at": 0.0, "data": None}

_ANCHOR_LABEL = "۲۶ دسامبر ۲۰۲۶ · ۰۴:۳۰ تهران"


def _tehran_tz():
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo("Asia/Tehran")
    except Exception:
        from datetime import timedelta

        return timezone(timedelta(hours=3, minutes=30))


def _anchor_ms() -> int:
    """Overall stats anchor (owner 2026-12-28): the system start —
    2026-12-26 04:30 Asia/Tehran = 01:00 UTC, the same anchor the
    Telegram bot uses.  The dashboard's OVERALL numbers count every
    position from here; per-day quality is reviewed through the
    rolling 06:00-Tehran calendar windows below."""
    try:
        return int(datetime(2026, 12, 26, 4, 30,
                            tzinfo=_tehran_tz()).timestamp() * 1000)
    except Exception:
        return int(datetime(2026, 12, 26, 1, 0,
                            tzinfo=timezone.utc).timestamp() * 1000)


_DAILY_MIN_DAY = "2026-12-26"


def _daily_window(day_key: str | None = None, *,
                  now_ms: int | None = None) -> tuple[str, int, int]:
    """(day_key, start_ms, end_ms) of a 06:00-Tehran calendar day window
    (owner 2026-12-28): each results day runs 06:00 Tehran → next 06:00.
    ``day_key`` is the Tehran date the window STARTS on; without it, the
    window containing ``now_ms``.  Clamped to [_DAILY_MIN_DAY, today]."""
    from datetime import timedelta

    tz = _tehran_tz()
    now = int(now_ms or time.time() * 1000)
    today_dt = datetime.fromtimestamp(now / 1000.0, tz=tz)
    today_key = today_dt.date().isoformat()
    if day_key:
        try:
            y, m, d = (int(x) for x in str(day_key)[:10].split("-"))
            start_date = datetime(y, m, d).date()
        except Exception:
            start_date = today_dt.date()
        if (today_dt.hour, today_dt.minute, today_dt.second) < (6, 0, 0):
            today_key = (today_dt.date() - timedelta(days=1)).isoformat()
        key = start_date.isoformat()
        if key < _DAILY_MIN_DAY:
            key = _DAILY_MIN_DAY
        elif key > today_key:
            key = today_key
        y, m, d = (int(x) for x in key.split("-"))
    else:
        d0 = today_dt.date()
        if (today_dt.hour, today_dt.minute, today_dt.second) < (6, 0, 0):
            d0 = d0 - timedelta(days=1)
        y, m, d = d0.year, d0.month, d0.day
        key = d0.isoformat()
        today_key = key if (today_dt.hour, today_dt.minute,
                            today_dt.second) >= (6, 0, 0) else today_key
        # current window == the day containing now; "today" for navigation
        # is that same day key.
        today_key = key
    start_dt = datetime(y, m, d, 6, 0, tzinfo=tz)
    end_dt = start_dt + timedelta(days=1)
    return key, int(start_dt.timestamp() * 1000), int(end_dt.timestamp() * 1000)


def _daily_rows(rows, start_ms: int, end_ms: int):
    """Rows belonging to positions OPENED inside [start_ms, end_ms):
    the OPEN row plus its FIFO-matched CLOSE (whenever it closed).
    STRICT attribution (owner 2026-12-28): a CLOSE whose OPEN is not
    in this window NEVER appears here -- the daily page shows only
    positions confirmed inside its own 06:00→05:59 Tehran day.
    Repeat-OPEN continuations never re-attribute."""
    ordered = sorted((r for r in (rows or ()) if isinstance(r, Mapping)),
                     key=lambda r: int(r.get("ts_ms") or 0))
    pending: dict[str, list[bool]] = {}
    out = []
    for r in ordered:
        code = str(r.get("code") or "")
        if not code:
            continue
        ev = str(r.get("event") or "").upper()
        ts = int(r.get("ts_ms") or 0)
        if ev == "OPEN":
            extra = r.get("extra") if isinstance(r.get("extra"), Mapping) else {}
            if (extra or {}).get("repeat"):
                continue
            inside = start_ms <= ts < end_ms
            pending.setdefault(code, []).append(inside)
            if inside:
                out.append(r)
        elif ev == "CLOSE":
            queue = pending.get(code)
            if queue and queue.pop(0):
                out.append(r)
            # orphan CLOSE (its OPEN sits in an earlier day): excluded --
            # it belongs to that earlier day, never to this window.
    return out


def _combined_stats(a: Mapping[str, Any], b: Mapping[str, Any]) -> dict[str, Any]:
    """Additive merge of two cohort_stats dicts (combined daily card)."""
    keys = ("total", "closed", "open", "wins", "losses",
            "gross_profit", "gross_loss", "net")
    merged = {k: float((a or {}).get(k) or 0.0) + float((b or {}).get(k) or 0.0)
              for k in keys}
    closed = merged["closed"]
    merged["winrate"] = (merged["wins"] / closed * 100.0) if closed else 0.0
    return merged


def _enabled() -> bool:
    return str(os.getenv("VIVA_WEB_ENABLED") or "").strip().lower() in _ENABLED_VALUES


def _token() -> str:
    return str(os.getenv("VIVA_WEB_TOKEN") or "").strip()


def _cache_seconds() -> int:
    try:
        return max(2, min(30, int(os.getenv("VIVA_WEB_CACHE_SECONDS", "5") or 5)))
    except Exception:
        return 5


def _hit_labels(raw: Any) -> list[str]:
    out: list[str] = []
    for h in raw or ():
        if isinstance(h, (list, tuple)) and h:
            out.append(str(h[0]).upper())
        elif isinstance(h, str):
            out.append(h.upper())
        elif isinstance(h, Mapping):
            lbl = h.get("label") or h.get("tp") or ""
            if lbl:
                out.append(str(lbl).upper())
    return out


def _base_of(symbol: str) -> str:
    """BTCUSDT -> BTC (VIP symbol matching)."""
    sym = str(symbol or "").strip().upper()
    return sym[:-4] if sym.endswith("USDT") else sym


def _recent_card(r: Mapping[str, Any]) -> dict[str, Any]:
    extra = r.get("extra") if isinstance(r.get("extra"), Mapping) else {}
    return {
        "code": str(r.get("code") or ""),
        "lane": str(r.get("lane") or ""),
        "symbol": str(r.get("symbol") or ""),
        "direction": str(r.get("direction") or ""),
        "reason": str(r.get("reason") or ""),
        "pnl_usd": _num((extra or {}).get("pnl_usd")),
        "pnl_pct": _num(r.get("pnl_pct")),
        "hits": [str(h).upper() for h in ((extra or {}).get("hits") or ())],
        "ts_ms": int(r.get("ts_ms") or 0),
    }


def _num(v: Any) -> float:
    try:
        return float(v or 0.0)
    except Exception:
        return 0.0


def _open_futures(get_json) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    try:
        codes = get_json("sm_flow:pos_index", []) or []
    except Exception:
        codes = []
    # Ghost guard (owner 2026-12-30): outcome_log is source of truth;
    # a code that already has a CLOSE must never show LIVE even if
    # its KV state is still OPEN (deploy crash between close+index-remove).
    _closed_codes: set[str] = set()
    try:
        from smart_money.outcome_log import load_outcomes
        for _r in load_outcomes(since_ms=_anchor_ms()) or ():
            if str((_r or {}).get("event") or "").upper() == "CLOSE":
                _c = str((_r or {}).get("code") or "")
                if _c:
                    _closed_codes.add(_c)
    except Exception:
        pass
    for code in list(codes):
        _sc = str(code or "")
        if _sc in _closed_codes:
            continue
        try:
            st = get_json(f"sm_flow:pos:{code}", {}) or {}
        except Exception:
            continue
        _st_status = str((st or {}).get("status") or "")
        # Extra safety: if outcome says CLOSE but KV still OPEN, hide it (deploy gap)
        if _st_status != "OPEN":
            # also clean ghost from display even if still in index — will be healed by reconcile
            continue
        if _sc in _closed_codes:
            continue
        cards.append({
            "code": str(st.get("code") or code),
            "symbol": str(st.get("symbol") or ""),
            "direction": str(st.get("direction") or ""),
            "lane": str(st.get("lane") or "scorer"),
            "entry": _num(st.get("entry")), "sl": _num(st.get("sl")),
            "tp1": _num(st.get("tp1")), "tp2": _num(st.get("tp2")),
            "tp3": _num(st.get("tp3")),
            "hits": _hit_labels(st.get("hits")),
            "vip": bool(st.get("vip")),
            "opened_ms": int(st.get("opened_at_ms") or 0),
            "chat_id": str(st.get("chat_id") or ""),
            "msg_id": int(st.get("text_msg_id") or st.get("root_id") or 0),
        })
    cards.sort(key=lambda c: -c["opened_ms"])
    return cards


def _open_spot(get_json) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    try:
        state = get_json("sm_spot_hunter:state_v1", {}) or {}
    except Exception:
        state = {}
    # Guard spot ghosts same as futures: ignore CLOSED in outcome_log
    _closed_spot: set[str] = set()
    try:
        from smart_money.outcome_log import load_outcomes
        for _r in load_outcomes(since_ms=_anchor_ms()) or ():
            if str((_r or {}).get("event") or "").upper() == "CLOSE":
                _c = str((_r or {}).get("code") or "")
                if _c:
                    _closed_spot.add(_c)
    except Exception:
        pass
    cds = (state.get("cooldowns") or {}) if isinstance(state, Mapping) else {}
    if isinstance(cds, Mapping):
        for base, c in cds.items():
            if not isinstance(c, Mapping):
                continue
            if str(c.get("status") or "OPEN").upper() == "CLOSED":
                continue
            if str(c.get("code") or "") in _closed_spot:
                continue
            cards.append({
                "code": str(c.get("code") or ""),
                "symbol": f"{str(base).upper()}USDT",
                "direction": "LONG", "lane": "spot",
                "entry": _num(c.get("entry") or c.get("price")),
                "sl": _num(c.get("sl")),
                "tp1": _num(c.get("tp1")), "tp2": _num(c.get("tp2")),
                "tp3": _num(c.get("tp3")),
                "hits": _hit_labels(c.get("hits")),
                "vip": bool(c.get("vip")),
                "opened_ms": int(c.get("ts") or c.get("first_ts") or 0),
                "chat_id": str(c.get("chat_id") or ""),
                "msg_id": int(c.get("msg_id") or c.get("last_msg_id") or 0),
            })
    cards.sort(key=lambda c: -c["opened_ms"])
    return cards


_PRICE_CACHE: dict[str, Any] = {"at": 0.0, "map": {}}


def _price_map(symbols: list[str]) -> dict[str, float]:
    """Latest venue price per symbol (owner 2026-12-27 live-price chips).

    Bound by the same 5s cache window as the state itself and by
    card_text's own venue caches (8s positive / negative), so viewing
    the dashboard costs at most one cached lookup per open symbol per
    window -- no new loops, no venue hammering.  Unknown symbols are
    simply absent (the page shows '—').
    """
    wanted = [str(x or "") for x in symbols if str(x or "")]
    if not wanted:
        return {}
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = dict(_PRICE_CACHE.get("map") or {})
        fresh = now - float(_PRICE_CACHE.get("at") or 0.0) < _cache_seconds()
    if fresh and all(sym in cached for sym in wanted):
        return cached
    try:
        from smart_money.card_text import fetch_live_price
    except Exception:
        return cached
    out = dict(cached)
    for sym in wanted:
        try:
            px = float(fetch_live_price(sym) or 0.0)
        except Exception:
            px = 0.0
        if px > 0:
            out[sym] = px
    with _CACHE_LOCK:
        _PRICE_CACHE.update({"at": now, "map": out})
    return out


def _attach_live_prices(cards: list[dict[str, Any]],
                        prices: Mapping[str, float]) -> None:
    for c in cards:
        px = float(prices.get(str(c.get("symbol") or ""), 0.0) or 0.0)
        c["price"] = px
        entry = _num(c.get("entry"))
        if px > 0 and entry > 0:
            sgn = 1.0 if str(c.get("direction") or "LONG").upper() == "LONG" else -1.0
            c["move_pct"] = round(sgn * (px - entry) / entry * 100.0, 3)
        else:
            c["move_pct"] = None


def _build_state(*, live: bool = True, day: str | None = None) -> dict[str, Any]:
    from database.bot_kv import get_json
    from smart_money.outcome_log import (VSMS_LANES, VSM_LANES, cohort_stats,
                                         load_outcomes)

    now = int(time.time() * 1000)
    anchor = _anchor_ms()
    rows_anchor = load_outcomes(since_ms=anchor)
    rows_24h = load_outcomes(since_ms=now - 24 * 3_600_000)
    closes = [r for r in rows_anchor
              if str(r.get("event") or "").upper() == "CLOSE"]
    closes.sort(key=lambda r: -int(r.get("ts_ms") or 0))
    recent = [_recent_card(r) for r in closes[:40]]
    # VIP lane (owner 2026-12-27 list, supplied 2026-12-29).
    try:
        from smart_money.vip_symbols import vip_set as _vip_set

        _vip = _vip_set()
    except Exception:
        _vip = set()

    # Owner VIP separation (2026-12-29 evening clarification):
    # TAG-based, never symbol-based.  Only positions OPENED as VIP
    # (outcome OPEN ``extra.vip`` / tracked-state vip flag) belong to
    # the VIP sections and stats.  Pre-existing normal-lane positions
    # on VIP symbols stay in the normal sections until they close,
    # and their results NEVER enter VIP stats; new VIP-tagged
    # positions never appear in the normal sections.
    def _row_code(r: Mapping[str, Any]) -> str:
        return str((r or {}).get("code") or "")

    _vip_codes: set[str] = set()
    for _r in list(rows_anchor) + list(rows_24h):
        if not isinstance(_r, Mapping):
            continue
        if str(_r.get("event") or "").upper() != "OPEN":
            continue
        _ex = _r.get("extra")
        if isinstance(_ex, Mapping) and _ex.get("vip"):
            _c = _row_code(_r)
            if _c:
                _vip_codes.add(_c)

    def _is_vip_row(r: Mapping[str, Any]) -> bool:
        return _row_code(r) in _vip_codes

    rows_anchor_vip = [r for r in rows_anchor if _is_vip_row(r)]
    rows_24h_vip = [r for r in rows_24h if _is_vip_row(r)]
    closes_vip = [r for r in closes if _is_vip_row(r)]
    rows_anchor_reg = [r for r in rows_anchor if not _is_vip_row(r)]
    rows_24h_reg = [r for r in rows_24h if not _is_vip_row(r)]
    # Annotate recent-feed cards so the lane tables can route VIP
    # closes to the VIP sections (the home combined feed stays mixed).
    for _rc in recent:
        if _row_code(_rc) in _vip_codes:
            _rc["vip"] = True
    # Daily calendar window (owner 2026-12-28): 06:00 Tehran → next 06:00,
    # positions attributed to the day they OPENED (strict: a CLOSE
    # lands on its OPEN's day page, never the close day's).  Regular
    # daily/overall stats exclude VIP-tagged positions (separate VIP
    # stats); both read the one durable log so numbers stay auditable.
    _today_key, _cur_start, _cur_end = _daily_window(None, now_ms=now)
    _day_key, _day_start, _day_end = _daily_window(day, now_ms=now)
    # Isolated (owner 2026-12-28 freeze audit): a daily-block failure
    # must degrade to an empty day, never freeze the whole dashboard.
    _empty_stats = {"total": 0, "closed": 0, "open": 0, "wins": 0,
                    "losses": 0, "winrate": 0.0, "gross_profit": 0.0,
                    "gross_loss": 0.0, "net": 0.0}
    _dv = _ds = dict(_empty_stats)
    _dvip = dict(_empty_stats)
    _dsvip = dict(_empty_stats)
    _daily_closes = []
    try:
        _daily_all = _daily_rows(rows_anchor_reg, _day_start, _day_end)
        _dv = cohort_stats(_daily_all, lanes=VSM_LANES,
                           margin=100.0, leverage=20)
        _ds = cohort_stats(_daily_all, lanes=VSMS_LANES,
                           margin=100.0, leverage=1)
        # Owner 2026-12-30: EVERY result of the day must list -- the old
        # [:100] cap hid 23 of Dec-27's 123 closes while stats counted
        # them all.  1000 is payload headroom, never a display limit.
        _daily_closes = sorted(
            (r for r in _daily_all
             if str(r.get("event") or "").upper() == "CLOSE"),
            key=lambda r: -int(r.get("ts_ms") or 0))[:1000]
    except Exception:
        _logger.warning("viva_daily_block_failed day=%s", _day_key,
                        exc_info=True)
    # VIP daily in its OWN guard: a VIP-block failure must never
    # empty the main daily page (owner 2026-12-29 freeze report).
    try:
        if _vip_codes:
            _daily_vip = _daily_rows(rows_anchor_vip, _day_start, _day_end)
            _dvip = cohort_stats(_daily_vip, lanes=VSM_LANES,
                                 margin=100.0, leverage=20)
            _dsvip = cohort_stats(_daily_vip, lanes=VSMS_LANES,
                                  margin=100.0, leverage=1)
    except Exception:
        _logger.warning("viva_daily_vip_block_failed day=%s", _day_key,
                        exc_info=True)
    fut_cards = _open_futures(get_json)
    spo_cards = _open_spot(get_json)
    if live:
        _prices = _price_map([c["symbol"] for c in fut_cards + spo_cards])
    else:
        _prices = {}
    _attach_live_prices(fut_cards, _prices)
    _attach_live_prices(spo_cards, _prices)
    # Owner VIP separation (2026-12-29 evening): TAG-based split.
    # VIP-tagged cards leave BOTH regular lists and surface only in
    # the VIP blocks; untagged legacy positions on VIP symbols stay
    # in the regular lists until they close.  Guarded: a split
    # failure degrades to the unsplit lists, never a failed build.
    def _card_is_vip(c: Mapping[str, Any]) -> bool:
        return bool(c.get("vip"))

    fut_vip_cards: list[dict[str, Any]] = []
    spo_vip_cards: list[dict[str, Any]] = []
    try:
        _fut_v = [c for c in fut_cards if _card_is_vip(c)]
        _fut_r = [c for c in fut_cards if not _card_is_vip(c)]
        _spo_v = [c for c in spo_cards if _card_is_vip(c)]
        _spo_r = [c for c in spo_cards if not _card_is_vip(c)]
        fut_vip_cards, spo_vip_cards = _fut_v, _spo_v
        fut_cards, spo_cards = _fut_r, _spo_r
    except Exception:
        _logger.warning("viva_vip_card_split_failed", exc_info=True)
    closes_spot_vip = [r for r in closes_vip
                       if str(r.get("lane") or "") in VSMS_LANES]
    return {
        "now_ms": now,
        "anchor_ms": anchor,
        "anchor_label": _ANCHOR_LABEL,
        "open_futures": fut_cards,
        "open_spot": spo_cards,
        "recent_closed": recent,
        "stats_anchor": {
            "vsm": cohort_stats(rows_anchor_reg, lanes=VSM_LANES,
                                margin=100.0, leverage=20),
            "vsms": cohort_stats(rows_anchor_reg, lanes=VSMS_LANES,
                                 margin=100.0, leverage=1),
        },
        "stats_24h": {
            "vsm": cohort_stats(rows_24h_reg, lanes=VSM_LANES,
                                margin=100.0, leverage=20),
            "vsms": cohort_stats(rows_24h_reg, lanes=VSMS_LANES,
                                 margin=100.0, leverage=1),
        },
        # ── VIP VSM (tag-based: only positions opened as VIP) ──
        "vip_symbols": sorted(_vip),
        "open_vip": fut_vip_cards,
        "recent_vip_closed": [_recent_card(r) for r in closes_vip[:20]],
        "stats_anchor_vip": (
            cohort_stats(rows_anchor_vip, lanes=VSM_LANES,
                         margin=100.0, leverage=20) if _vip else None),
        "stats_24h_vip": (
            cohort_stats(rows_24h_vip, lanes=VSM_LANES,
                         margin=100.0, leverage=20) if _vip else None),
        "stats_daily_vip": (_dvip if _vip else None),
        # ── VIP spot (tag-based; only positions opened as VIP) ──
        "open_spot_vip": spo_vip_cards,
        "recent_spot_vip_closed": [_recent_card(r)
                                   for r in closes_spot_vip[:20]],
        "stats_anchor_spot_vip": (
            cohort_stats(rows_anchor_vip, lanes=VSMS_LANES,
                         margin=100.0, leverage=1) if _vip else None),
        "stats_24h_spot_vip": (
            cohort_stats(rows_24h_vip, lanes=VSMS_LANES,
                         margin=100.0, leverage=1) if _vip else None),
        "stats_daily_spot_vip": (_dsvip if _vip else None),
        # ── daily 06:00-Tehran calendar window (owner 2026-12-28) ──
        "daily": {
            "day": _day_key,
            "today": _today_key,
            "min_day": _DAILY_MIN_DAY,
            "start_ms": _day_start,
            "end_ms": _day_end,
            "is_today": _day_key == _today_key,
            "vsm": _dv,
            "vsms": _ds,
            "combined": _combined_stats(_dv, _ds),
            "closes": [_recent_card(r) for r in _daily_closes],
            "opens": [c for c in (fut_cards + spo_cards) if _day_start <= int((c or {}).get("opened_ms") or 0) < _day_end],
            "opens_vip": [c for c in (fut_vip_cards + spo_vip_cards) if _day_start <= int((c or {}).get("opened_ms") or 0) < _day_end],
        },
    }


def _state_cached(*, live: bool = True, day: str | None = None) -> dict[str, Any]:
    """Cache slots per (priced/static × daily-window): priced builds and
    price-less builds never mix (a ?price=0 poll must not receive priced
    cards and vice versa), and each requested day caches separately.
    The current-day slot key rolls at the 06:00 Tehran boundary."""
    now = time.monotonic()
    day_key, _, _ = _daily_window(day)
    slot = f"{'live' if live else 'static'}:{day_key}"
    with _CACHE_LOCK:
        data = _CACHE.get(f"{slot}_data")
        if data is not None and \
                now - float(_CACHE.get(f"{slot}_at") or 0.0) < _cache_seconds():
            return data
    # Build OUTSIDE the lock (owner 2026-12-28 freeze at 11:47, then a
    # jump at 14:54): a slow/hung build (price fetch, DB) must not block
    # every other slot/request behind it.  Concurrent duplicate builds
    # are harmless here (idempotent reads); last write wins.
    try:
        fresh = _build_state(live=live, day=day_key)
    except Exception:
        # Stale-while-error: serve the last good payload for this slot
        # instead of failing the poll (the SPA then keeps showing data
        # and recovers on the next successful build).
        with _CACHE_LOCK:
            stale = _CACHE.get(f"{slot}_data")
        if stale is not None:
            _logger.warning("viva_state_build_failed_serving_stale slot=%s",
                            slot, exc_info=True)
            return stale
        raise
    with _CACHE_LOCK:
        _CACHE.update({f"{slot}_at": time.monotonic(),
                       f"{slot}_data": fresh})
    return fresh


_PAGE = r"""<!doctype html>
<html lang="fa" dir="rtl" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#0b0f17">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="VIVA-MON">
<link rel="manifest" href="/viva/manifest.webmanifest">
<link rel="icon" type="image/png" href="/viva/favicon.png">
<link rel="apple-touch-icon" href="/viva/apple-touch-icon.png">
<title>VIVA-MON.labs · داشبورد لایو معاملات</title>
<style>
:root{--bg:#0b0f17;--panel:#131a29;--panel2:#0f1626;--line:#22304d;--txt:#e8eefc;
--mut:#8ea3c8;--grn:#22c55e;--red:#ef4444;--amb:#f59e0b;--blu:#38bdf8;--pur:#a78bfa;
--gold:#d4af37;--gold2:#f3d27a;--cardin:#0a1220;--shadow:0 10px 30px rgba(0,0,0,.35)}
html[data-theme="light"]{--bg:#eef2f8;--panel:#ffffff;--panel2:#f2f6fc;--line:#ccd9ee;
--txt:#13203a;--mut:#5c6f92;--cardin:#f7faff;--shadow:0 10px 30px rgba(30,50,90,.12)}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(1200px 600px at 80% -10%,#16233d 0%,var(--bg) 55%);
color:var(--txt);font-family:Tahoma,'Segoe UI',sans-serif;padding-bottom:78px}
html[data-theme="light"] body{background:radial-gradient(1200px 600px at 80% -10%,#dbe7fa 0%,var(--bg) 60%)}
header#appbar{position:sticky;top:0;z-index:40;display:flex;flex-direction:column;gap:8px;
padding:10px 16px;background:color-mix(in srgb,var(--bg) 82%,transparent);
backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
.hrow{display:flex;align-items:center;gap:12px}
.brand{display:flex;align-items:center;gap:11px;min-width:0}
.brand img{height:46px;width:46px;object-fit:contain;filter:drop-shadow(0 2px 8px rgba(212,175,55,.35))}
.brand-name{font-size:19px;font-weight:900;letter-spacing:.5px;line-height:1.1;white-space:nowrap}
.brand-name .labs{color:var(--blu)}
.brand-by{font-size:10.5px;letter-spacing:2.5px;color:var(--gold);font-weight:700;direction:ltr;text-align:left}
#burger{width:42px;height:42px;border-radius:12px;border:1px solid var(--line);background:var(--panel);
color:var(--txt);font-size:20px;cursor:pointer;flex:none}
.pills{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.pill{display:inline-flex;align-items:center;gap:7px;background:var(--panel);border:1px solid var(--line);
border-radius:999px;padding:6px 12px;font-size:12px;color:var(--mut);white-space:nowrap}
.dot{width:9px;height:9px;border-radius:50%;background:var(--grn);animation:blink 1.1s infinite;flex:none}
.dot.red{background:var(--red);animation-name:blinkr}
@keyframes blink{0%,100%{opacity:1;box-shadow:0 0 0 0 rgba(34,197,94,.5)}50%{opacity:.25;box-shadow:0 0 0 6px rgba(34,197,94,0)}}
@keyframes blinkr{0%,100%{opacity:1;box-shadow:0 0 0 0 rgba(239,68,68,.5)}50%{opacity:.25;box-shadow:0 0 0 6px rgba(239,68,68,0)}}
main{padding:14px 16px 34px;max-width:1100px;margin:0 auto}
h2{font-size:16px;margin:20px 0 10px}h2 .n{color:var(--mut);font-size:12px;font-weight:400}
h3{font-size:14px;margin:20px 0 10px;color:var(--mut)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px}
.daykeys{display:flex;gap:6px;overflow-x:auto;padding:2px 0 12px;scrollbar-width:thin}
.daykeys button{flex:0 0 auto;width:52px;padding:7px 0 5px;border:1px solid var(--line);border-radius:10px;
 background:linear-gradient(180deg,var(--panel),var(--panel2));color:var(--txt);cursor:pointer;text-align:center}
.daykeys button .dn{display:block;font-size:16px;font-weight:800;line-height:1.15}
.daykeys button .dm{display:block;font-size:9px;color:var(--mut)}
.daykeys button.on{border-color:var(--gold);color:var(--gold)}
.daykeys button:disabled{opacity:.35;cursor:default}
.kpi{background:linear-gradient(180deg,var(--panel),var(--panel2));border:1px solid var(--line);
border-radius:14px;padding:12px 14px}
.kpi .t{color:var(--mut);font-size:12px;margin-bottom:6px}
.kpi .v{font-size:20px;font-weight:700;direction:ltr;text-align:right;font-family:Consolas,monospace}
.pos{color:var(--grn)}.neg{color:var(--red)}
.bar{height:8px;background:var(--cardin);border:1px solid var(--line);border-radius:99px;overflow:hidden;margin-top:8px}
.bar i{display:block;height:100%;background:linear-gradient(90deg,var(--grn),#4ade80)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:12px}
.card{background:linear-gradient(180deg,var(--panel),var(--panel2));border:1px solid var(--line);
border-radius:16px;padding:14px;box-shadow:var(--shadow)}
.card .top{display:flex;align-items:center;justify-content:space-between;gap:8px}
.sym{font-size:17px;font-weight:800;direction:ltr}
.chip{font-size:11px;padding:2px 9px;border-radius:99px;border:1px solid var(--line);color:var(--mut)}
.chip.long{color:#052e16;background:var(--grn);border-color:transparent;font-weight:700}
.chip.short{color:#fff;background:var(--red);border-color:transparent;font-weight:700}
.chip.vsm{color:var(--blu)}.chip.vsms{color:var(--pur)}
.live{display:inline-flex;align-items:center;gap:6px;color:var(--grn);font-size:11px;font-weight:700}
.code{color:var(--mut);font-size:11px;font-family:Consolas,monospace;direction:ltr;text-align:right;margin:6px 0 10px}
.lv{display:flex;justify-content:space-between;align-items:center;padding:6px 10px;border:1px solid var(--line);
border-radius:10px;margin-top:6px;background:var(--cardin);font-family:Consolas,monospace;direction:ltr}
.lv .lb{font-size:12px;color:var(--mut);font-family:Tahoma,sans-serif}
.lv .pr{font-weight:700}
.lv.hit{border-color:#14532d;background:#052e16}
html[data-theme="light"] .lv.hit{background:#e3f7ea}
.lv.hit .pr{color:var(--grn)}
.lv .tk{color:var(--grn);font-weight:900;margin-left:6px}
.lv.sl-hit{border-color:#7f1d1d;background:#2a0a0a}.lv.sl-hit .pr{color:var(--red)}
.lv.livepx{border-color:var(--gold)}
.meta{display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;color:var(--mut);font-size:11px;margin-top:10px}
table{width:100%;border-collapse:collapse;background:var(--panel);border:1px solid var(--line);
border-radius:14px;overflow:hidden;font-size:13px}
th,td{padding:9px 10px;border-bottom:1px solid var(--line);text-align:right}
th{color:var(--mut);font-size:12px;background:var(--panel2)}
td.num,th.num{direction:ltr;text-align:right;font-family:Consolas,monospace}
.badge{font-size:11px;padding:2px 8px;border-radius:99px;font-weight:700}
.b-win{background:#052e16;color:var(--grn)}.b-lose{background:#2a0a0a;color:var(--red)}
html[data-theme="light"] .b-win{background:#e3f7ea}html[data-theme="light"] .b-lose{background:#fde8e8}
.empty{color:var(--mut);border:1px dashed var(--line);border-radius:14px;padding:22px;text-align:center}
/* position chips (two-sided keys) */
.chips{display:grid;grid-template-columns:1fr 1fr;gap:9px;margin:12px 0}
.pchip{display:flex;align-items:center;justify-content:center;gap:8px;padding:10px 8px;border-radius:14px;cursor:pointer;min-height:64px;min-width:0;
border:1px solid var(--line);background:linear-gradient(180deg,var(--panel),var(--panel2));
color:var(--txt);font-family:inherit;font-size:14px;box-shadow:var(--shadow)}
.pchip.on{outline:2px solid var(--gold);outline-offset:1px}
.pchip .s{font-weight:800;direction:ltr;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pchip .d{font-size:11px;font-weight:800}
.pchip .d.long{color:var(--grn)}.pchip .d.short{color:var(--red)}
.pchip .px{font-family:Consolas,monospace;font-size:12px;color:var(--mut);direction:ltr}
.pchip .mv{font-family:Consolas,monospace;font-size:12px;font-weight:700;direction:ltr}
/* macro data keys (main page = calendar + keys only) */
.mkeys{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:12px}
.mkey{text-align:right;padding:14px;border-radius:16px;cursor:pointer;border:1px solid var(--line);
background:linear-gradient(180deg,var(--panel),var(--panel2));color:var(--txt);font-family:inherit;
box-shadow:var(--shadow);min-width:0}
.mkey .nm{font-size:15px;font-weight:800;line-height:1.7}
.mkey .nx{font-size:11.5px;color:var(--mut);margin-top:5px;line-height:1.9}
/* bottom navigation */
nav#bottomnav{position:fixed;bottom:0;left:0;right:0;z-index:50;display:flex;
background:color-mix(in srgb,var(--panel) 92%,transparent);backdrop-filter:blur(12px);
border-top:1px solid var(--line);padding:6px 8px calc(6px + env(safe-area-inset-bottom))}
nav#bottomnav button{flex:1;background:none;border:0;color:var(--mut);cursor:pointer;font-family:inherit;
font-size:11px;padding:6px 2px;border-radius:12px;display:flex;flex-direction:column;align-items:center;gap:2px}
nav#bottomnav button .ic{font-size:20px;line-height:1}
nav#bottomnav button.on{color:var(--gold);background:var(--panel2);font-weight:700}
/* drawer */
#scrim{position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:60;opacity:0;pointer-events:none;transition:opacity .25s}
#scrim.on{opacity:1;pointer-events:auto}
#drawer{position:fixed;top:0;bottom:0;inset-inline-start:0;width:min(300px,84vw);z-index:61;
background:var(--panel);border-inline-end:1px solid var(--line);box-shadow:var(--shadow);
transform:translateX(105%);transition:transform .28s ease;padding:18px 16px;overflow:auto}
#drawer.on{transform:translateX(0)}
#drawer .dbrand{display:flex;align-items:center;gap:10px;margin-bottom:16px}
#drawer .dbrand img{height:52px;width:52px;object-fit:contain}
#drawer button.mitem{display:flex;align-items:center;gap:11px;width:100%;text-align:right;background:none;
border:0;border-bottom:1px solid var(--line);color:var(--txt);font-family:inherit;font-size:15px;
padding:13px 4px;cursor:pointer}
#drawer button.mitem .ic{font-size:19px;width:26px;text-align:center}
#drawer button.mitem.on{color:var(--gold);font-weight:700}
/* sessions */
.clockwrap{display:flex;flex-direction:column;align-items:center;gap:6px;margin-top:8px}
#clocksvg{width:min(300px,78vw);height:auto;filter:drop-shadow(0 14px 34px rgba(0,0,0,.4))}
.sesschips{display:flex;justify-content:center;flex-wrap:wrap;gap:9px;margin:16px 0 4px}
.sesschips button{padding:9px 16px;border-radius:999px;border:1px solid var(--line);cursor:pointer;
background:var(--panel);color:var(--txt);font-family:inherit;font-size:13px}
.sesschips button.on{background:linear-gradient(135deg,var(--gold),#9a7b24);color:#141003;font-weight:800;border-color:transparent}
.sessinfo{max-width:680px;margin:16px auto 0;background:linear-gradient(180deg,var(--panel),var(--panel2));
border:1px solid var(--gold);border-radius:18px;padding:18px;box-shadow:var(--shadow)}
.sessinfo h3{margin:0 0 8px;color:var(--gold);font-size:15px}
.sessinfo ul{margin:8px 0;padding-inline-start:20px;color:var(--mut);font-size:13px;line-height:2}
.sessinfo .tip{background:var(--cardin);border:1px solid var(--line);border-radius:12px;padding:12px 14px;font-size:13px;line-height:1.9}
/* settings */
.setrow{display:flex;align-items:center;justify-content:space-between;gap:14px;background:linear-gradient(180deg,var(--panel),var(--panel2));
border:1px solid var(--line);border-radius:14px;padding:14px 16px;margin-top:10px}
.setrow .tt{font-weight:700;font-size:14px}
.setrow .ds{color:var(--mut);font-size:12px;margin-top:4px;line-height:1.8}
.switch{position:relative;width:52px;height:30px;flex:none;cursor:pointer}
.switch input{display:none}
.switch .tr{position:absolute;inset:0;border-radius:99px;background:var(--line);transition:.2s}
.switch .tr:after{content:"";position:absolute;top:3px;inset-inline-start:3px;width:24px;height:24px;border-radius:50%;background:#fff;transition:.2s}
.switch input:checked + .tr{background:var(--grn)}
.switch input:checked + .tr:after{transform:translateX(-22px)}
select{background:var(--cardin);color:var(--txt);border:1px solid var(--line);border-radius:10px;padding:8px 10px;font-family:inherit}
.btn{display:inline-block;padding:11px 20px;border:0;border-radius:12px;background:linear-gradient(135deg,var(--gold),#9a7b24);
color:#141003;font-weight:800;cursor:pointer;font-family:inherit;font-size:14px}
.btn.ghost{background:var(--panel2);color:var(--txt);border:1px solid var(--line)}
/* bio */
.biocard{max-width:520px;margin:26px auto 0;text-align:center;background:linear-gradient(180deg,var(--panel),var(--panel2));
border:1px solid var(--gold);border-radius:22px;padding:34px 24px;box-shadow:var(--shadow)}
.biocard img{height:118px;width:118px;object-fit:contain}
.biocard .bname{font-size:24px;font-weight:900;margin-top:14px;letter-spacing:.5px}
.biocard .bname .labs{color:var(--blu)}
.biocard .bby{letter-spacing:3px;color:var(--gold);font-weight:700;margin-top:6px;direction:ltr}
.biocard .bsoon{color:var(--mut);font-size:13px;line-height:2;margin-top:14px}
.login{max-width:380px;margin:10vh auto;background:var(--panel);border:1px solid var(--line);
border-radius:20px;padding:30px 26px;text-align:center;box-shadow:var(--shadow)}
.login img{height:92px;width:92px;object-fit:contain}
.login input{width:100%;padding:12px;border-radius:11px;border:1px solid var(--line);
background:var(--cardin);color:var(--txt);margin:16px 0 10px;text-align:center;font-size:15px}
.login button{width:100%;padding:12px;border:0;border-radius:11px;background:var(--grn);
color:#052e16;font-weight:800;cursor:pointer;font-size:15px;font-family:inherit}
footer{color:var(--mut);font-size:11px;text-align:center;padding:6px 12px 14px;line-height:1.9}
footer .fb{color:var(--gold);letter-spacing:2px;font-weight:700}
[hidden]{display:none !important}
</style>
</head>
<body>
<div id="login-view">
  <form class="login" method="post" action="/viva/login">
    <img src="/viva/logo.png" alt="VIVA-MON">
    <div style="font-size:22px;font-weight:900;letter-spacing:.5px">VIVA-MON<span style="color:var(--blu)">.labs</span></div>
    <div style="letter-spacing:3px;color:var(--gold);font-size:11px;font-weight:700;margin-top:3px">By: VAHID LESANI</div>
    <div style="color:var(--mut);font-size:12px;margin-top:10px">کلید ورود داشبورد معاملات</div>
    <input type="password" name="key" placeholder="VIVA_WEB_TOKEN" autocomplete="current-password">
    <button type="submit">ورود</button>
  </form>
</div>

<div id="dash" hidden>
<header id="appbar">
  <div class="hrow">
    <button id="burger" aria-label="منو">☰</button>
    <div class="brand">
      <img src="/viva/logo.png" alt="VIVA-MON.labs">
      <div>
        <div class="brand-name">VIVA-MON<span class="labs">.labs</span></div>
        <div class="brand-by">By: VAHID LESANI</div>
      </div>
    </div>
  </div>
  <div class="pills">
    <span class="pill"><span class="dot"></span> LIVE</span>
    <span class="pill" id="clock">—</span>
    <span class="pill" id="anchor">—</span>
  </div>
</header>

<div id="scrim"></div>
<aside id="drawer">
  <div class="dbrand">
    <img src="/viva/logo.png" alt="VIVA-MON">
    <div>
      <div class="brand-name">VIVA-MON<span class="labs">.labs</span></div>
      <div class="brand-by">By: VAHID LESANI</div>
    </div>
  </div>
  <button class="mitem" data-go="home"><span class="ic">🏠</span> صفحه اصلی</button>
  <button class="mitem" data-go="home" data-anchor="results"><span class="ic">📊</span> نتایج کلی</button>
  <button class="mitem" data-go="daily"><span class="ic">📅</span> نتایج روزانه (۲۴ ساعته)</button>
  <button class="mitem" data-go="futures"><span class="ic">⚡</span> فیوچرز VSM</button>
  <button class="mitem" data-go="spot"><span class="ic">💎</span> اسپات VSMS</button>
  <button class="mitem" data-go="vip"><span class="ic">👑</span> VIP · VSM+VSMS</button>
  <button class="mitem" data-go="macro"><span class="ic">🌍</span> اقتصاد کلان</button>
  <button class="mitem" data-go="sessions"><span class="ic">🕐</span> سشن‌ها</button>
  <button class="mitem" data-go="settings"><span class="ic">⚙️</span> تنظیمات</button>
  <button class="mitem" data-go="bio"><span class="ic">👤</span> بیوگرافی سازنده</button>
  <button class="mitem" id="drawer-install"><span class="ic">📲</span> نصب اپلیکیشن</button>
  <form method="post" action="/viva/logout" style="margin:0">
    <button class="mitem" type="submit"><span class="ic">🚪</span> خروج از حساب</button>
  </form>
  <div style="color:var(--mut);font-size:11px;line-height:2;margin-top:16px">
    داشبورد لایو روی دیتای واقعی سیستم است؛ بدون نویز اضافی روی سرور.<br>
    <span style="color:var(--gold);letter-spacing:1.5px;font-weight:700">VIVA-MON.labs · VAHID LESANI</span>
  </div>
</aside>

<main>
  <!-- HOME: overall results -->
  <section data-view="home">
    <div id="results">
      <h2>⚡ نتایج کلی فیوچرز VSM <span class="n">از <span class="anchorlab">—</span></span></h2>
      <div class="kpis" id="home-vsm"></div>
      <h2>💎 نتایج کلی اسپات VSMS <span class="n">از <span class="anchorlab">—</span></span></h2>
      <div class="kpis" id="home-vsms"></div>
      <h2>📅 نتایج امروز <span class="n" id="daily-range">هر ۲۴ ساعت از ۶ صبح تهران</span></h2>
      <div class="kpis" id="home-daily"></div>
      <button class="btn" id="daily-open" style="margin:4px 0 14px">📊 نتایج کامل این ۲۴ ساعت ←</button>
    </div>
    <h2>🏁 بسته‌شده‌های اخیر <span class="n">(از پنجره‌ی لنگر)</span></h2>
    <div style="overflow-x:auto"><table>
      <thead><tr><th>نماد</th><th>لاین</th><th>کد</th><th>نتیجه</th><th class="num">PnL $</th><th class="num">PnL %</th><th>زمان بسته‌شدن</th></tr></thead>
      <tbody id="closed"></tbody>
    </table></div>
  </section>

  <!-- FUTURES -->
  <section data-view="futures" hidden>
    <h2>⚡ فیوچرز VSM <span class="n" id="nf"></span></h2>
    <div class="kpis" id="fut-stats"></div>
    <div class="chips" id="fut-chips"></div>
    <div id="fut-detail"></div>
    <h3>🏁 بسته‌شده‌های اخیر فیوچرز</h3>
    <div style="overflow-x:auto"><table>
      <thead><tr><th>نماد</th><th>کد</th><th>نتیجه</th><th class="num">PnL $</th><th>جهت</th></tr></thead>
      <tbody id="fut-closed"></tbody>
    </table></div>
  </section>

  <!-- SPOT -->
  <section data-view="spot" hidden>
    <h2>💎 اسپات VSMS <span class="n" id="ns"></span></h2>
    <div class="kpis" id="spo-stats"></div>
    <div class="chips" id="spo-chips"></div>
    <div id="spo-detail"></div>
    <h3>🏁 بسته‌شده‌های اخیر اسپات</h3>
    <div style="overflow-x:auto"><table>
      <thead><tr><th>نماد</th><th>کد</th><th>نتیجه</th><th class="num">PnL $</th><th>جهت</th></tr></thead>
      <tbody id="spo-closed"></tbody>
    </table></div>
  </section>

  <!-- VIP -->
  <section data-view="vip" hidden>
    <h2>👑 VIP VSM <span class="n" id="nv"></span></h2>
    <div id="vip-empty" class="empty">👑 لیست نمادهای VIP هنوز تعیین نشده است.<br>به‌محض ارسال لیست توسط مالک، پوزیشن‌ها و آمار این بخش کاملاً جدا از VSM این‌جا نمایش داده می‌شود (قوانین تحلیل دقیقاً مثل VSM).</div>
    <div id="vip-body" hidden>
      <div class="kpis" id="vip-stats"></div>
      <div class="chips" id="vip-chips"></div>
      <h3>🏁 بسته‌شده‌های اخیر VIP فیوچرز</h3>
      <div style="overflow-x:auto"><table>
        <thead><tr><th>نماد</th><th>کد</th><th>نتیجه</th><th class="num">PnL $</th><th>جهت</th></tr></thead>
        <tbody id="vip-closed"></tbody>
      </table></div>
      <h2 style="margin-top:26px">👑 اسپات VIP VSMS <span class="n" id="nv-spot"></span></h2>
      <div class="kpis" id="vip-spot-stats"></div>
      <div class="chips" id="vip-spot-chips"></div>
      <h3>🏁 بسته‌شده‌های اخیر اسپات VIP</h3>
      <div style="overflow-x:auto"><table>
        <thead><tr><th>نماد</th><th>کد</th><th>نتیجه</th><th class="num">PnL $</th><th>جهت</th></tr></thead>
        <tbody id="vip-spot-closed"></tbody>
      </table></div>
    </div>
  </section>

  <!-- POSITION DETAIL -->
  <section data-view="position" hidden>
    <button class="btn ghost" id="pos-back">← برگشت</button>
    <h2 id="pos-title">—</h2>
    <div id="pos-detail"></div>
  </section>

  <!-- DAILY 24H RESULTS (06:00 Tehran calendar windows) -->
  <section data-view="daily" hidden>
    <button class="btn ghost" id="daily-back">← برگشت به صفحه اصلی</button>
    <h2>📅 نتایج ۲۴ ساعت <span class="n" id="daily-title">—</span></h2>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px">
      <button class="btn ghost" id="daily-prev">‹ روز قبل</button>
      <button class="btn ghost" id="daily-today">امروز</button>
      <button class="btn ghost" id="daily-next">روز بعد ›</button>
    </div>
    <div class="daykeys" id="daily-keys"></div>
    <div class="kpis" id="daily-stats"></div>
    <h3>🔓 سیگنال‌های بازِ این روز <span class="n">(کلیک = جزئیات کارت)</span></h3>
    <div id="daily-opens" style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:14px"></div>
    <h3>🏁 بسته‌شده‌های این روز <span class="n">(بر اساس روزِ بازشدن پوزیشن)</span></h3>
    <div style="overflow-x:auto"><table>
      <thead><tr><th>نماد</th><th>لاین</th><th>کد</th><th>نتیجه</th><th class="num">PnL $</th><th class="num">PnL %</th><th>زمان بسته‌شدن</th></tr></thead>
      <tbody id="daily-closed"></tbody>
    </table></div>
  </section>

  <!-- MACRO (main: calendar + data keys only) -->
  <section data-view="macro" hidden>
    <h2>🌍 اقتصاد کلان <span class="n">تقویم فدرال رزرو و شاخص‌های کلیدی اقتصاد آمریکا</span></h2>
    <div id="macro-body"><div class="empty">در حال بارگذاری تقویم اقتصادی…</div></div>
  </section>

  <!-- MACRO ITEM DETAIL (one dedicated page per data item) -->
  <section data-view="macro-item" hidden>
    <button class="btn ghost" id="macro-back">← برگشت به تقویم</button>
    <h2 id="macro-item-title">—</h2>
    <div id="macro-item-body"><div class="empty">در حال بارگذاری…</div></div>
  </section>

  <!-- SESSIONS -->
  <section data-view="sessions" hidden>
    <h2>🕐 سشن‌های معاملاتی <span class="n">ساعت هر سشن به وقت خودش</span></h2>
    <div class="clockwrap">
      <svg id="clocksvg" viewBox="0 0 300 300" role="img" aria-label="ساعت سشن">
        <defs>
          <radialGradient id="face" cx="50%" cy="42%" r="65%">
            <stop offset="0%" stop-color="#1b2740"/><stop offset="70%" stop-color="#101828"/><stop offset="100%" stop-color="#0a0f1c"/>
          </radialGradient>
          <linearGradient id="goldg" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="#f3d27a"/><stop offset="55%" stop-color="#d4af37"/><stop offset="100%" stop-color="#8a6d1d"/>
          </linearGradient>
        </defs>
        <circle cx="150" cy="150" r="146" fill="url(#face)" stroke="url(#goldg)" stroke-width="5"/>
        <circle cx="150" cy="150" r="126" fill="none" stroke="#2a3a5c" stroke-width="1.5"/>
        <g id="ticks"></g>
        <g id="handH"><line x1="150" y1="150" x2="150" y2="88" stroke="#e8eefc" stroke-width="8" stroke-linecap="round"/></g>
        <g id="handM"><line x1="150" y1="150" x2="150" y2="58" stroke="#e8eefc" stroke-width="5" stroke-linecap="round"/></g>
        <g id="handS"><line x1="150" y1="172" x2="150" y2="50" stroke="#d4af37" stroke-width="2.5" stroke-linecap="round"/></g>
        <circle cx="150" cy="150" r="9" fill="url(#goldg)" stroke="#0a0f1c" stroke-width="2"/>
        <text id="clockcity" x="150" y="205" text-anchor="middle" fill="#f3d27a" font-size="17" font-weight="bold" font-family="Tahoma,sans-serif">—</text>
        <text id="clockdigi" x="150" y="230" text-anchor="middle" fill="#8ea3c8" font-size="16" font-family="Consolas,monospace">--:--:--</text>
      </svg>
    </div>
    <div class="sesschips" id="sesschips"></div>
    <div class="sessinfo" id="sessinfo"></div>
  </section>

  <!-- SETTINGS -->
  <section data-view="settings" hidden>
    <h2>⚙️ تنظیمات</h2>
    <div class="setrow">
      <div><div class="tt">🌗 تم روشن / تیره</div>
      <div class="ds">ظاهر داشبورد (انتخاب شما روی همین گوشی ذخیره می‌شود)</div></div>
      <label class="switch"><input type="checkbox" id="set-theme"><span class="tr"></span></label>
    </div>
    <div class="setrow">
      <div><div class="tt">🔔 نوتیفیکیشن</div>
      <div class="ds">با روشن کردن، هنگام تاچ TP یا بسته‌شدن پوزیشن (تا وقتی اپ باز است) هشدار روی گوشی می‌آید</div></div>
      <label class="switch"><input type="checkbox" id="set-notify"><span class="tr"></span></label>
    </div>
    <div class="setrow">
      <div><div class="tt">💲 قیمت لحظه‌ای</div>
      <div class="ds">نمایش قیمت زنده کنار هر پوزیشن (فقط هنگام باز بودن این صفحه؛ هزینه‌ی اضافه روی سرور ندارد)</div></div>
      <label class="switch"><input type="checkbox" id="set-livepx" checked><span class="tr"></span></label>
    </div>
    <div class="setrow">
      <div><div class="tt">⏱ نرخ تازه‌سازی</div>
      <div class="ds">هر چند ثانیه داده‌ی جدید از سرور خوانده شود</div></div>
      <select id="set-poll">
        <option value="5000">۵ ثانیه</option>
        <option value="15000">۱۵ ثانیه</option>
        <option value="30000">۳۰ ثانیه</option>
      </select>
    </div>
    <div class="setrow">
      <div><div class="tt">📲 نصب اپلیکیشن</div>
      <div class="ds">VIVA-MON با لوگوی شما روی صفحه‌ی اصلی گوشی نصب می‌شود (از منوی مرورگر هم: Add to Home screen)</div></div>
      <button class="btn" id="set-install">نصب</button>
    </div>
    <div class="setrow">
      <div><div class="tt">ℹ️ درباره</div>
      <div class="ds">VIVA-MON.labs · By VAHID LESANI — داشبورد فقط‌خواندنی روی دیتای واقعی پوزیشن‌ها، بدون مصرف اضافه روی Railway.</div></div>
    </div>
  </section>

  <!-- BIO -->
  <section data-view="bio" hidden>
    <div class="biocard">
      <img src="/viva/logo.png" alt="VIVA-MON.labs">
      <div class="bname">VIVA-MON<span class="labs">.labs</span></div>
      <div class="bby">By: VAHID LESANI</div>
      <div class="bsoon">👤 بیوگرافی طراح و سازنده<br>مشخصات کامل به‌زودی در همین صفحه منتشر می‌شود.<br>طراحی و توسعه: <b style="color:var(--gold)">VAHID LESANI</b></div>
    </div>
  </section>
</main>

<nav id="bottomnav">
  <button data-go="home"><span class="ic">🏠</span>خانه</button>
  <button data-go="futures"><span class="ic">⚡</span>فیوچرز VSM</button>
  <button data-go="spot"><span class="ic">💎</span>اسپات VSMS</button>
  <button data-go="vip"><span class="ic">👑</span>VIP</button>
  <button data-go="macro"><span class="ic">🌍</span>اقتصاد کلان</button>
</nav>

<footer>
  VIVA-MON.labs · read-only از دیتای واقعی (KV + sm_outcome_events)<br>
  <span class="fb">By: VAHID LESANI</span>
</footer>
</div>

<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmtP=v=>{v=+v||0; if(!v) return '—'; const a=Math.abs(v);
  return a>=1000? v.toLocaleString('en-US',{maximumFractionDigits:2})
       : a>=1? v.toLocaleString('en-US',{maximumFractionDigits:4})
       : v.toPrecision(4);};
const fmt$=v=>{v=+v||0; return (v>0?'+':v<0?'-':'')+'$'+Math.abs(v).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});};
const dur=ms=>{ms=Math.max(0,ms); const s=Math.floor(ms/1000),m=Math.floor(s/60),h=Math.floor(m/60),d=Math.floor(h/24);
  if(d>0) return d+' روز و '+(h%24)+' ساعت'; if(h>0) return h+' ساعت و '+(m%60)+' دقیقه';
  if(m>0) return m+' دقیقه'; return 'کمتر از یک دقیقه';};
const tstr=ms=>{try{return new Date(+ms).toLocaleString('fa-IR',{hour12:false});}catch(e){return '—';}};
const cls=v=>v>0?'pos':v<0?'neg':'';

/* ── settings (localStorage) ── */
const SET={theme:localStorage.getItem('viva_theme')||'dark',
  notify:localStorage.getItem('viva_notify')==='1',
  livepx:localStorage.getItem('viva_livepx')!=='0',
  poll:+localStorage.getItem('viva_poll')||5000};
function applyTheme(){document.documentElement.dataset.theme=SET.theme;
  $('set-theme').checked=(SET.theme==='light');
  document.querySelector('meta[name="theme-color"]').setAttribute('content',SET.theme==='light'?'#eef2f8':'#0b0f17');}
$('set-theme').addEventListener('change',e=>{SET.theme=e.target.checked?'light':'dark';
  localStorage.setItem('viva_theme',SET.theme);applyTheme();});
$('set-notify').checked=SET.notify;
$('set-notify').addEventListener('change',async e=>{
  if(e.target.checked){
    if(!('Notification' in window)){e.target.checked=false;return;}
    const p=await Notification.requestPermission().catch(()=> 'denied');
    if(p!=='granted'){e.target.checked=false;SET.notify=false;return;}
  }
  SET.notify=e.target.checked; localStorage.setItem('viva_notify',SET.notify?'1':'0');});
$('set-livepx').checked=SET.livepx;
$('set-livepx').addEventListener('change',e=>{SET.livepx=e.target.checked;
  localStorage.setItem('viva_livepx',SET.livepx?'1':'0');poll();});
$('set-poll').value=String(SET.poll);
$('set-poll').addEventListener('change',e=>{SET.poll=+e.target.value;
  localStorage.setItem('viva_poll',String(SET.poll));restartPoll();poll();});
applyTheme();

/* ── PWA install ── */
let deferredPrompt=null;
window.addEventListener('beforeinstallprompt',e=>{e.preventDefault();deferredPrompt=e;});
async function doInstall(){
  if(deferredPrompt){deferredPrompt.prompt();await deferredPrompt.userChoice.catch(()=>{});
    deferredPrompt=null;return;}
  alert('برای نصب: در مرورگر کروم روی ⋮ بزنید و «Add to Home screen / نصب برنامه» را انتخاب کنید.');
}
$('set-install').addEventListener('click',doInstall);
$('drawer-install').addEventListener('click',()=>{closeDrawer();doInstall();});
if('serviceWorker' in navigator){navigator.serviceWorker.register('/viva/sw.js',{scope:'/viva/'}).catch(()=>{});}

/* ── navigation: views + hash routing ── */
let CUR='home';
let POS_LANE='futures';
function showView(v,anchor){
  CUR=v;
  document.querySelectorAll('[data-view]').forEach(s=>{s.hidden=(s.dataset.view!==v);});
  const navKey=(v==='position')?POS_LANE:(v==='macro-item'?'macro':(v==='daily'?'home':v));
  document.querySelectorAll('#bottomnav button').forEach(b=>b.classList.toggle('on',b.dataset.go===navKey));
  document.querySelectorAll('#drawer .mitem[data-go]').forEach(b=>b.classList.toggle('on',b.dataset.go===navKey&&!b.dataset.anchor));
  try{history.replaceState(null,'','#/'+v);}catch(e){}
  window.scrollTo({top:0,behavior:'smooth'});
  if(anchor==='results'){const el=$('results');if(el)el.scrollIntoView({behavior:'smooth'});}
  if(v==='futures'||v==='spot'||v==='vip'||v==='position')poll();
  if(v==='macro')loadMacro();
  if(v==='macro-item'){loadMacro();renderMacroItem();}
  if(v==='position')renderPos();
  if(v==='daily')loadDaily(DAILY_FOLLOW?'':(DAILY_DAY||null));
}
function openPosition(lane,code){
  POS_LANE=lane;
  if(lane==='spot')selS=code; else if(lane==='vip')selV=code; else if(lane==='vipspot')selVS=code; else selF=code;
  showView('position');
}
document.querySelectorAll('[data-go]').forEach(b=>b.addEventListener('click',()=>{
  closeDrawer();showView(b.dataset.go,b.dataset.anchor);}));
function openDrawer(){$('drawer').classList.add('on');$('scrim').classList.add('on');}
function closeDrawer(){$('drawer').classList.remove('on');$('scrim').classList.remove('on');}
$('burger').addEventListener('click',openDrawer);
$('scrim').addEventListener('click',closeDrawer);
(function(){const h=(location.hash||'').replace('#/','').split('/')[0];
  if(['home','futures','spot','vip','macro','macro-item','position','sessions','settings','bio','daily'].includes(h))CUR=h;})();

/* ── KPI + card renderers (same visuals as before, split by lane) ── */
function kpiCard(s,title){
  const wr=(+s.winrate||0).toFixed(1);
  return `<div class="kpi"><div class="t">${title}</div>
  <div class="v">${s.total||0} <span style="font-size:12px;color:var(--mut)">پوزیشن</span></div>
  <div style="display:flex;justify-content:space-between;margin-top:8px;font-size:12px;color:var(--mut)">
    <span>بسته: <b style="color:var(--txt)">${s.closed||0}</b></span>
    <span>باز: <b style="color:var(--txt)">${s.open||0}</b></span>
    <span>برد/باخت: <b style="color:var(--txt)">${s.wins||0}/${s.losses||0}</b></span></div>
  <div style="display:flex;justify-content:space-between;margin-top:6px;font-size:13px">
    <span>وین‌ریت <b class="pos" style="direction:ltr">${wr}%</b></span>
    <span class="${cls(s.net)}" style="font-weight:800;direction:ltr">${fmt$(s.net)}</span></div>
  <div class="bar"><i style="width:${Math.min(100,Math.max(0,+s.winrate||0))}%"></i></div>
  <div style="display:flex;justify-content:space-between;margin-top:6px;font-size:11px;color:var(--mut)">
    <span>سود ناخالص <span class="pos" style="direction:ltr">${fmt$(s.gross_profit)}</span></span>
    <span>ضرر ناخالص <span class="neg" style="direction:ltr">${fmt$(s.gross_loss)}</span></span></div>
  </div>`;
}
function card(c,now){
  const hits=new Set((c.hits||[]).map(x=>String(x).toUpperCase()));
  const lv=(lb,pr,key)=>{const hit=hits.has(key);
    return `<div class="lv${hit?' hit':''}"><span class="lb">${lb}${hit?'<span class="tk">✓</span>':''}</span><span class="pr">${fmtP(pr)}</span></div>`;};
  const dir=c.direction==='SHORT'
    ? '<span class="chip short">SHORT 🔴</span>' : '<span class="chip long">LONG 🟢</span>';
  const laneChip=c.lane==='spot' ? '<span class="chip vsms">VSMS اسپات</span>'
    : (c.lane==='ignite_vsm' ? '<span class="chip vsm">VSM · Ignite</span>' : '<span class="chip vsm">VSM</span>');
  const px=(+c.price>0&&SET.livepx)?`<div class="lv livepx"><span class="lb">💲 قیمت لحظه‌ای</span><span class="pr">${fmtP(c.price)}${c.move_pct!=null?` <span class="${cls(c.move_pct)}">(${c.move_pct>0?'+':''}${(+c.move_pct).toFixed(2)}%)</span>`:''}</span></div>`:'';
  return `<div class="card">
    <div class="top"><span class="sym">${esc(c.symbol)}</span>
      <span style="display:flex;gap:6px;align-items:center">${laneChip}${dir}</span></div>
    <div class="code">${esc(c.code||'—')}</div>
    ${px}
    <div class="lv"><span class="lb">🎯 Entry</span><span class="pr">${fmtP(c.entry)}</span></div>
    <div class="lv"><span class="lb">⭕ SL</span><span class="pr" style="color:var(--red)">${fmtP(c.sl)}</span></div>
    ${lv('TP1',c.tp1,'TP1')}${lv('TP2',c.tp2,'TP2')}${lv('TP3',c.tp3,'TP3')}
    <div class="meta"><span class="live"><span class="dot${c.direction==='SHORT'?' red':''}"></span> LIVE · در حال مانیتور</span>
    <span>⏱ ${dur(now-(+c.opened_ms||now))} · از ${tstr(c.opened_ms)}</span></div>
  </div>`;
}
function chips(el,cards,sel,onclick){
  /* Owner 2026-12-27: chips show ONLY symbol + direction (live price and
     % move live on the full position card) -- equal 2-column keys that
     can never overflow a narrow phone. */
  if(!el)return;
  el.innerHTML=(cards||[]).map(c=>{
    const isL=c.direction!=='SHORT';
    return `<button class="pchip${c.code===sel?' on':''}" data-code="${esc(c.code)}">
      <span class="dot${isL?'':' red'}"></span><span class="s">${esc(c.symbol)}</span>
      <span class="d ${isL?'long':'short'}">${isL?'LONG':'SHORT'}</span></button>`;
  }).join('')||'<div class="empty">پوزیشن بازی در این لاین نیست</div>';
  el.querySelectorAll('.pchip').forEach(b=>b.addEventListener('click',()=>onclick(b.dataset.code)));
}
function closedRows(rows,full){
  return (rows||[]).map(r=>{
    const win=(+r.pnl_usd)>0 || /TP3|TRAIL|WIN/.test(r.reason||'');
    const htxt=(r.hits&&r.hits.length)? ' · '+r.hits.join('،') : '';
    const dir=r.direction==='SHORT'?'<span class="neg">SHORT</span>':'<span class="pos">LONG</span>';
    if(full)return `<tr><td style="direction:ltr;text-align:right;font-weight:700">${esc(r.symbol)}</td>
      <td>${esc(r.lane)}</td><td style="direction:ltr;text-align:right;font-family:Consolas,monospace;font-size:11px">${esc(r.code)}</td>
      <td><span class="badge ${win?'b-win':'b-lose'}">${win?'برد ✓':'باخت'}${htxt}</span></td>
      <td class="num ${cls(r.pnl_usd)}" style="font-weight:800">${fmt$(r.pnl_usd)}</td>
      <td class="num ${cls(r.pnl_pct)}">${(+(r.pnl_pct||0)).toFixed(2)}%</td>
      <td>${tstr(r.ts_ms)}</td></tr>`;
    return `<tr><td style="direction:ltr;text-align:right;font-weight:700">${esc(r.symbol)}</td>
      <td style="direction:ltr;text-align:right;font-family:Consolas,monospace;font-size:11px">${esc(r.code)}</td>
      <td><span class="badge ${win?'b-win':'b-lose'}">${win?'برد ✓':'باخت'}${htxt}</span></td>
      <td class="num ${cls(r.pnl_usd)}" style="font-weight:800">${fmt$(r.pnl_usd)}</td>
      <td>${dir}</td></tr>`;
  }).join('');
}

/* ── state + render ── */
let S=null, selF='', selS='', selV='', selVS='', prevHits={}, prevClosedTs=0;
function render(d){
  S=d;
  $('dash').hidden=false; $('login-view').style.display='none';
  document.querySelectorAll('.anchorlab').forEach(e=>e.textContent=d.anchor_label);
  const now=+d.now_ms||Date.now();
  const fut=d.open_futures||[], spo=d.open_spot||[];
  kpisHome(d);
  if(!fut.some(c=>c.code===selF))selF=fut.length?fut[0].code:'';
  if(!spo.some(c=>c.code===selS))selS=spo.length?spo[0].code:'';
  $('nf').textContent='('+fut.length+' باز)';
  $('ns').textContent='('+spo.length+' باز)';
  $('fut-stats').innerHTML=kpiCard(d.daily.vsm,'امروز از ۶ صبح تهران · ⚡ VSM')
    +kpiCard(d.stats_anchor.vsm,'از ۲۶ دسامبر ۰۴:۳۰ · ⚡ VSM کلی');
  $('spo-stats').innerHTML=kpiCard(d.daily.vsms,'امروز از ۶ صبح تهران · 💎 VSMS')
    +kpiCard(d.stats_anchor.vsms,'از ۲۶ دسامبر ۰۴:۳۰ · 💎 VSMS کلی');
  chips($('fut-chips'),fut,selF,code=>openPosition('futures',code));
  chips($('spo-chips'),spo,selS,code=>openPosition('spot',code));
  const cf=fut.find(c=>c.code===selF), cs=spo.find(c=>c.code===selS);
  $('fut-detail').innerHTML=cf?card(cf,now):'<div class="empty">برای دیدن کارت، یک پوزیشن فیوچرز را انتخاب کنید</div>';
  $('spo-detail').innerHTML=cs?card(cs,now):'<div class="empty">برای دیدن کارت، یک پوزیشن اسپات را انتخاب کنید</div>';
  const rc=d.recent_closed||[];
  $('closed').innerHTML=closedRows(rc,true)||'<tr><td colspan="7" style="text-align:center;color:var(--mut)">بسته‌شده‌ای در پنجره‌ی لنگر ثبت نشده است</td></tr>';
  // VIP-tagged closes route to the VIP tables only (owner 2026-12-29
  // evening tag separation); legacy untagged closes stay here.
  $('fut-closed').innerHTML=closedRows(rc.filter(r=>!r.vip&&r.lane!=='spot'&&r.lane!=='spot_hunter'&&r.lane!=='ignite_spot'),false)
    ||'<tr><td colspan="5" style="text-align:center;color:var(--mut)">—</td></tr>';
  $('spo-closed').innerHTML=closedRows(rc.filter(r=>!r.vip&&(r.lane==='spot'||r.lane==='spot_hunter'||r.lane==='ignite_spot')),false)
    ||'<tr><td colspan="5" style="text-align:center;color:var(--mut)">—</td></tr>';
  $('clock').textContent=tstr(now)+' تهران';
  if($('anchor'))$('anchor').textContent='لنگر آمار: '+d.anchor_label;
  // Section isolation (owner 2026-12-29 daily-freeze report): a throw
  // in one section must NEVER freeze the others -- each tail render
  // runs in its own guard so the daily page always stays live.
  try{renderVip(d);}catch(e){}
  try{if(CUR==='daily'&&d.daily&&(DAILY_FOLLOW||d.daily.day===DAILY_DAY))renderDaily(d);}catch(e){}
  try{if(CUR==='position')renderPos();}catch(e){}
  try{notifyDiff(d,fut,spo);}catch(e){}
}
function renderVip(d){
  const vip=d.open_vip||[], syms=d.vip_symbols||[];
  const configured=syms.length>0;
  $('vip-empty').hidden=configured;
  $('vip-body').hidden=!configured;
  $('nv').textContent=configured?('('+syms.length+' نماد VIP · '+vip.length+' باز)'):'';  
  if(!configured)return;
  $('vip-stats').innerHTML=(d.stats_anchor_vip?kpiCard(d.stats_anchor_vip,'از ۲۶ دسامبر ۰۴:۳۰ · 👑 VIP کلی'):'')
    +(d.stats_daily_vip?kpiCard(d.stats_daily_vip,'امروز از ۶ صبح · 👑 VIP'):'');
  if(!vip.some(c=>c.code===selV))selV=vip.length?vip[0].code:'';
  chips($('vip-chips'),vip,selV,code=>openPosition('vip',code));
  $('vip-closed').innerHTML=closedRows(d.recent_vip_closed||[],false)
    ||'<tr><td colspan="5" style="text-align:center;color:var(--mut)">—</td></tr>';
  // ── VIP spot block (owner 2026-12-29) ──
  // Null-guarded: a stale cached DOM (old app shell) must never throw
  // here and freeze the daily page (owner 2026-12-29 freeze report).
  if(!$('nv-spot'))return;
  const vspot=d.open_spot_vip||[];
  $('nv-spot').textContent='('+vspot.length+' باز)';
  $('vip-spot-stats').innerHTML=(d.stats_anchor_spot_vip?kpiCard(d.stats_anchor_spot_vip,'از ۲۶ دسامبر ۰۴:۳۰ · 👑 اسپات VIP کلی'):'')
    +(d.stats_daily_spot_vip?kpiCard(d.stats_daily_spot_vip,'امروز از ۶ صبح · 👑 اسپات VIP'):'');
  if(!vspot.some(c=>c.code===selVS))selVS=vspot.length?vspot[0].code:'';
  chips($('vip-spot-chips'),vspot,selVS,code=>openPosition('vipspot',code));
  $('vip-spot-closed').innerHTML=closedRows(d.recent_spot_vip_closed||[],false)
    ||'<tr><td colspan="5" style="text-align:center;color:var(--mut)">—</td></tr>';
}
function renderPos(){
  if(!S)return;
  const all=(S.open_futures||[]).concat(S.open_spot||[]).concat(S.open_vip||[]).concat(S.open_spot_vip||[]);
  const code=POS_LANE==='spot'?selS:POS_LANE==='vip'?selV:POS_LANE==='vipspot'?selVS:selF;
  const c=all.find(x=>x.code===code);
  $('pos-title').innerHTML=c?esc(c.symbol)+' · '+(c.direction==='SHORT'?'شورت 🔴':'لانگ 🟢')
    +(POS_LANE==='vip'?' · 👑 VIP':POS_LANE==='vipspot'?' · 👑 اسپات VIP':''):'پوزیشن';
  $('pos-detail').innerHTML=c?card(c,+S.now_ms||Date.now())
    :'<div class="empty">این پوزیشن دیگر باز نیست؛ به لیست برگردید</div>';
}
$('pos-back').addEventListener('click',()=>showView(POS_LANE==='vipspot'?'vip':POS_LANE));
$('macro-back').addEventListener('click',()=>showView('macro'));
function kpisHome(d){
  $('home-vsm').innerHTML=kpiCard(d.stats_anchor.vsm,'از ۲۶ دسامبر ۰۴:۳۰ · ⚡ VSM کلی')
    +kpiCard(d.daily.vsm,'امروز از ۶ صبح تهران · ⚡ VSM');
  $('home-vsms').innerHTML=kpiCard(d.stats_anchor.vsms,'از ۲۶ دسامبر ۰۴:۳۰ · 💎 VSMS کلی')
    +kpiCard(d.daily.vsms,'امروز از ۶ صبح تهران · 💎 VSMS');
  $('home-daily').innerHTML=kpiCard(d.daily.combined,'امروز · مجموع دو لاین');
  $('daily-range').textContent=tstr(d.daily.start_ms)+' تا '+tstr(d.daily.end_ms);
}
/* ── daily 24h page (owner 2026-12-28): one 06:00-Tehran window at a time ── */
let DAILY_DAY='';
// True while the daily view follows "today": across the 06:00 Tehran
// rollover the backend day key flips, and the equality guard alone
// froze the page on yesterday's snapshot forever (owner 2026-12-29).
let DAILY_FOLLOW=false;
// 'YYYY-MM-DD' -> UTC ms.  JS months are 0-based: Date.UTC needs
// month-1 -- spreading split('-') raw put every key a month ahead
// (2027-01-27 for prev-of-2026-12-28), the backend clamped them all
// to today, and the day keys + prev/next looked completely dead.
function utcDay(s){
  const p=s.split('-').map(Number);
  return Date.UTC(p[0],p[1]-1,p[2]);
}
function dayShift(day,n){
  const d2=new Date(utcDay(day)+n*86400000);
  return d2.toISOString().slice(0,10);
}
async function loadDaily(day){
  DAILY_DAY=day||'';
  try{
    const q=SET.livepx?'':'?price=0';
    const sep=q?'&':'?';
    const r=await fetch('/viva/api/state'+q+sep+'day='+(day||''),{headers:{'Accept':'application/json'}});
    if(r.status===401){$('login-view').style.display='';$('dash').hidden=true;return;}
    if(!r.ok)return;
    const d=await r.json();
    renderDaily(d);
  }catch(e){}
}
function renderDaily(d){
  if(!d||!d.daily)return;
  const dy=d.daily;
  DAILY_DAY=dy.day;
  DAILY_FOLLOW=!!dy.is_today;
  $('daily-title').textContent=tstr(dy.start_ms)+' تا '+tstr(dy.end_ms)+(dy.is_today?' · امروز':'');
  $('daily-stats').innerHTML=kpiCard(dy.combined,'مجموع دو لاین')
    +kpiCard(dy.vsm,'⚡ VSM فیوچرز')+kpiCard(dy.vsms,'💎 VSMS اسپات');
  // Open signals of this day (same clickable cards as home, reuse card())
  const opens=(dy.opens||[]).concat(dy.opens_vip||[]);
  $('daily-opens').innerHTML=opens.length?opens.map(c=>`<div data-code="${esc(c.code)}" style="cursor:pointer" onclick="openPosition('${c.vip?'vipspot':'futures'}','${esc(c.code)}')">${card(c,+d.now_ms||Date.now())}</div>`).join(''):'<div class="empty">در این روز هنوز سیگنال بازی ثبت نشده</div>';
  $('daily-closed').innerHTML=closedRows(dy.closes||[],true)
    ||'<tr><td colspan="7" style="text-align:center;color:var(--mut)">در این ۲۴ ساعت هیچ بسته‌شده‌ای ثبت نشده است</td></tr>';
  $('daily-prev').disabled=(dy.day<=dy.min_day);
  $('daily-next').disabled=(dy.day>=dy.today);
  $('daily-today').disabled=!!dy.is_today;
  /* 30-day key strip (owner 2026-12-28): one numbered key per
     06:00-Tehran results day, today first, newest at the right. */
  const strip=$('daily-keys');
  if(strip){
    const parts=[];
    for(let i=29;i>=0;i--){
      const k=dayShift(dy.today,-i);
      const locked=k<dy.min_day;
      const dn=new Date(utcDay(k))
        .toLocaleDateString('fa-IR',{day:'numeric'});
      parts.push(`<button data-day="${k}" ${locked?'disabled':''} class="${k===dy.day?'on':''}" title="${k}"><span class="dn">${dn}</span><span class="dm">${k.slice(5)}</span></button>`);
    }
    strip.innerHTML=parts.join('');
    strip.querySelectorAll('button[data-day]').forEach(b=>{
      b.addEventListener('click',()=>loadDaily(b.dataset.day));});
    const act=strip.querySelector('button.on');
    if(act)act.scrollIntoView({block:'nearest',inline:'center'});
  }
}
$('daily-open').addEventListener('click',()=>{DAILY_DAY='';showView('daily');});
$('daily-back').addEventListener('click',()=>showView('home'));
$('daily-prev').addEventListener('click',()=>loadDaily(dayShift(DAILY_DAY,-1)));
$('daily-next').addEventListener('click',()=>loadDaily(dayShift(DAILY_DAY,1)));
$('daily-today').addEventListener('click',()=>loadDaily(''));
function notifyDiff(d,fut,spo){
  if(!SET.notify||!('Notification' in window)||Notification.permission!=='granted')return;
  const seen={};
  [...fut,...spo].forEach(c=>{seen[c.code]=(c.hits||[]).length;});
  Object.keys(prevHits).forEach(code=>{
    if(!(code in seen)){new Notification('VIVA-MON · بسته‌شدن پوزیشن',{body:code+' بسته شد',tag:'close-'+code});}
    else if(seen[code]>prevHits[code]){new Notification('VIVA-MON · تیپی خورد',{body:code+' · تاچ هدف جدید',tag:'hit-'+code+'-'+seen[code]});}
  });
  prevHits=seen;
}
async function poll(){
  if(document.hidden)return;
  try{
    const q=SET.livepx?'':'?price=0';
    const r=await fetch('/viva/api/state'+q,{headers:{'Accept':'application/json'}});
    if(r.status===401){$('login-view').style.display='';$('dash').hidden=true;return;}
    if(!r.ok){const c=$('clock');if(c)c.textContent='⚠ خطا در به‌روزرسانی داشبورد';return;}
    render(await r.json());
  }catch(e){const c=$('clock');if(c)c.textContent='⚠ خطا در به‌روزرسانی داشبورد';}
}
let pollTimer=null;
function restartPoll(){if(pollTimer)clearInterval(pollTimer);pollTimer=setInterval(poll,SET.poll);}
restartPoll();
document.addEventListener('visibilitychange',()=>{if(!document.hidden)poll();});

/* ── macro page (FOMC static calendar, fetched once on open) ── */
let MACRO=null, macroLoading=false;
async function loadMacro(){
  if(MACRO||macroLoading)return; macroLoading=true;
  try{
    const r=await fetch('/viva/api/macro',{headers:{'Accept':'application/json'}});
    if(r.ok){MACRO=await r.json();renderMacro();if(CUR==='macro-item')renderMacroItem();}
    else{$('macro-body').innerHTML='<div class="empty">تقویم اقتصادی موقتاً در دسترس نیست</div>';}
  }catch(e){$('macro-body').innerHTML='<div class="empty">تقویم اقتصادی موقتاً در دسترس نیست</div>';}
}
function fmtCd(ms){
  if(!(ms>0))return 'در حال اعلام…';
  const s=Math.floor(ms/1000),d=Math.floor(s/86400),h=Math.floor(s%86400/3600),
        m=Math.floor(s%3600/60),ss=s%60;
  return d+' روز و '+String(h).padStart(2,'0')+':'+String(m).padStart(2,'0')+':'+String(ss).padStart(2,'0');
}
let _macroRefreshed=false;
setInterval(()=>{
  document.querySelectorAll('[data-cd]').forEach(el=>{
    el.textContent=fmtCd(new Date(el.dataset.cd)-Date.now());
  });
  /* Live at release time: the moment a countdown expires while the page
     is open, refetch our own static payload ONCE so views flip to their
     post-release state (numbers themselves land with the curated update). */
  if(!_macroRefreshed&&MACRO){
    const due=[...(MACRO.indicators||[])].map(i=>i.next).filter(Boolean)
      .concat(MACRO.next_meeting?[MACRO.next_meeting]:[]);
    if(due.some(n=>new Date(n.iso_utc||n.decision_iso_utc||0)-Date.now()<=0)){
      _macroRefreshed=true;MACRO=null;loadMacro();
    }
  }
},1000);
function renderMacro(){
  if(!MACRO)return;const m=MACRO,nx=m.next_meeting||{};
  const rows=m.meetings.map(x=>`<tr>
    <td style="font-weight:700">${esc(x.label_fa)}</td>
    <td>${x.is_strategy?'<span class="badge" style="background:#3b2f05;color:var(--amb)">جلسه استراتژی (بدون تصمیم نرخ)</span>':'تصمیم نرخ'+(x.sep?' <span class="badge b-win">+ نمودار نقطه‌ای</span>':'')}</td>
    <td class="num">${x.is_strategy?'—':esc(x.tehran)}</td></tr>`).join('');
  const keyBtn=(id,icon,name,sub)=>`<button class="mkey" data-mi="${esc(id)}">
      <div class="nm">${esc(icon)} ${esc(name)}</div>
      <div class="nx">${sub}</div></button>`;
  const fomcKey=keyBtn('fomc','🏛️','فدرال رزرو (FOMC)',
    nx.label_fa?`جلسه بعدی: <b>${esc(nx.label_fa)}</b><br>ساعت ${esc(nx.tehran||'—')} تهران`:'تقویم و تحلیل فدرال رزرو');
  const indKeys=(m.indicators||[]).slice()
    .sort((a,b)=>((a.next?a.next.in_days:1e9))-((b.next?b.next.in_days:1e9)))
    .map(i=>keyBtn(i.id,i.icon||'',i.name_fa,
      i.next?`انتشار بعدی: <b>${esc(i.next.label_fa)}</b><br>ساعت ${esc(i.next.tehran)} تهران`:'زمان‌بندی بعدی به‌زودی'))
    .join('');
  $('macro-body').innerHTML=`
   <div class="sessinfo" style="margin:14px 0 0;max-width:none">
     <h3>📅 جلسه بعدی فدرال رزرو (FOMC)</h3>
     <div style="font-size:20px;font-weight:900">${esc(nx.label_fa||'—')}</div>
     <div style="color:var(--mut);font-size:13px;line-height:2.1;margin-top:6px">
       اعلام تصمیم نرخ: ساعت ۱۴:۰۰ به وقت آمریکا = <b style="color:var(--gold);font-size:15px">${esc(nx.tehran||'—')} به وقت تهران</b><br>
       کنفرانس خبری رئیس فدرال: ۳۰ دقیقه بعد از اعلام<br>
       ⏳ شمارش معکوس تا اعلام تصمیم: <b id="macro-cd" data-cd="${esc(nx.decision_iso_utc||'')}" style="color:var(--gold);direction:ltr;display:inline-block">${fmtCd(new Date(nx.decision_iso_utc||0)-Date.now())}</b>
     </div>
   </div>
   <h3 style="margin-top:24px">📊 داده‌های اقتصادی — برای جزئیات، روی هر کلید بزنید</h3>
   <div class="mkeys">${fomcKey}${indKeys}</div>
   <h3 style="margin-top:24px">🗓️ تقویم جلسات فدرال رزرو</h3>
   <div style="overflow-x:auto"><table>
     <thead><tr><th>جلسه (روز اعلام تصمیم)</th><th>نوع</th><th class="num">ساعت تهران</th></tr></thead>
     <tbody>${rows}</tbody></table></div>
   <div class="tip" style="margin-top:14px">ℹ️ ${esc(m.note_fa||'')}</div>`;
  document.querySelectorAll('.mkey').forEach(b=>b.addEventListener('click',()=>openMacroItem(b.dataset.mi)));
}
let MACRO_ITEM=null;
function openMacroItem(id){MACRO_ITEM=id;showView('macro-item');}
function readingHtml(r){
  const rows=(r.metrics||[]).map(x=>`<tr><td>${esc(x.label)}</td><td class="num">${esc(x.prev||'—')}</td><td class="num">${esc(x.forecast||'—')}</td><td class="num" style="font-weight:800">${esc(x.actual)}</td></tr>`).join('');
  return `<div style="margin-top:10px">
    <div style="font-size:12px;color:var(--mut)">${esc(r.period_fa)} · انتشار: ${esc(r.release_label_fa)}</div>
    <div style="overflow-x:auto;margin-top:6px"><table>
      <thead><tr><th>شاخص</th><th class="num">قبلی</th><th class="num">پیش‌بینی</th><th class="num">واقعی</th></tr></thead>
      <tbody>${rows}</tbody></table></div>
    <p style="color:var(--mut);font-size:13px;line-height:2;margin:8px 0 0">${esc(r.analysis_fa)}</p></div>`;
}
function renderMacroItem(){
  if(!MACRO){$('macro-item-body').innerHTML='<div class="empty">در حال بارگذاری…</div>';return;}
  const m=MACRO,id=MACRO_ITEM||'fomc';
  if(id==='fomc'){
    const lm=m.last_meeting||{};
    $('macro-item-title').innerHTML='🏛️ فدرال رزرو (FOMC)';
    $('macro-item-body').innerHTML=`
   <div class="sessinfo" style="margin:14px 0 0;max-width:none">
     <h3 style="color:var(--txt)">${esc(lm.date_fa||'—')} · ${esc(lm.decision_fa||'')}</div>
     <div style="color:var(--mut);font-size:12.5px;line-height:2">
       <span class="badge b-win">${esc(lm.range||'')}</span>
       <span class="badge" style="background:var(--panel2);color:var(--amb)">${esc(lm.tone_fa||'')}</span>
       <span class="badge" style="background:var(--panel2);color:var(--mut)">${esc(lm.vote||'')}</span></div>
     <p style="font-size:13px;line-height:2.1;margin:12px 0 0">${esc(lm.summary_fa||'')}</p>
     <div class="tip" style="margin-top:12px">📍 <b>نمودار نقطه‌ای (SEP):</b> ${esc(lm.sep_fa||'')}</div>
     <div class="tip" style="margin-top:10px">🗂️ <b>دقایق جلسه:</b> ${esc(lm.minutes_fa||'')} <span style="color:var(--gold)">(${esc(lm.minutes_date_fa||'')})</span></div>
   </div>
   <h3 style="margin-top:24px">📊 تحلیل تاثیر بر بازارها</h3>
   <div class="grid" style="margin-top:0">${(m.analysis||[]).map(a=>`
     <div class="card">
       <div class="top"><span style="font-size:15px;font-weight:800">${esc(a.icon||'')} ${esc(a.asset)}</span>
       <span class="badge ${a.stance_class==='neg'?'b-lose':a.stance_class==='pos'?'b-win':''}"${a.stance_class==='amb'?' style="background:#3b2f05;color:var(--amb)"':''}>${esc(a.stance||'')}</span></div>
       <p style="color:var(--mut);font-size:13px;line-height:2;margin:10px 0 0">${esc(a.text_fa||'')}</p>
     </div>`).join('')}</div>`;
    return;
  }
  const i=(m.indicators||[]).find(x=>x.id===id);
  if(!i){$('macro-item-title').textContent='—';$('macro-item-body').innerHTML='<div class="empty">این داده پیدا نشد</div>';return;}
  $('macro-item-title').innerHTML=`${esc(i.icon||'')} ${esc(i.name_fa)} <span class="n" style="direction:ltr">${esc(i.name_en||'')}</span>`;
  const nx=i.next;
  const passed=!!(nx&&new Date(nx.iso_utc)-Date.now()<=0);
  const archHtml=(i.archive&&i.archive.length)
    ? `<details style="margin-top:14px"><summary style="cursor:pointer;color:var(--gold);font-weight:700;font-size:13px">🗂️ آرشیو خوانش‌های قبلی (${i.archive.length})</summary>${i.archive.map(readingHtml).join('')}</details>`:'';
  $('macro-item-body').innerHTML=`
   <div style="font-size:12px;color:var(--mut)">${esc(i.agency_fa||'')}</div>
   <p style="color:var(--mut);font-size:13px;line-height:2;margin:8px 0 0">${esc(i.why_fa||'')}</p>
   ${nx?`<div class="sessinfo" style="margin:14px 0 0;max-width:none">
     <h3>📅 انتشار بعدی</h3>
     <div style="font-size:19px;font-weight:900">${esc(nx.label_fa)}</div>
     <div style="color:var(--mut);font-size:13px;line-height:2.1;margin-top:6px">
       ساعت <b style="color:var(--gold)">${esc(nx.tehran)} به وقت تهران</b> <span style="color:var(--mut)">(${esc(nx.et_time)} به وقت آمریکا)</span><br>
       ⏳ شمارش معکوس تا انتشار: <b data-cd="${esc(nx.iso_utc||'')}" style="color:var(--gold);direction:ltr;display:inline-block">${fmtCd(new Date(nx.iso_utc||0)-Date.now())}</b>
       ${passed?'<div class="tip" style="margin-top:10px">🔔 انتشار انجام شده است — عدد واقعی پس از اعلام رسمی، همین‌جا به‌روز می‌شود.</div>':''}
     </div>
   </div>`:'<div class="tip" style="margin-top:12px">📅 زمان‌بندی انتشار بعدی به‌زودی اعلام می‌شود.</div>'}
   <h3 style="margin-top:24px">📌 آخرین خوانش منتشرشده</h3>
   ${i.latest?readingHtml(i.latest):'<div class="empty">خوانشی منتشر نشده است</div>'}
   ${archHtml}
   <div class="tip" style="margin-top:14px">ℹ️ ${esc(m.indicators_note_fa||'')}</div>`;
}
/* ── sessions: analog clock + current-session advisor ── */
const SESSIONS=[
 {id:'sydney',fa:'سیدنی',en:'Sydney',tz:'Australia/Sydney',open:21,close:6,color:'#38bdf8',
  hours:'۲۱:۰۰ تا ۰۶:۰۰ UTC', tehran:'۰۰:۳۰ تا ۰۹:۳۰',
  feats:['شروع معاملات هفتگی؛ نقدینگی در ساعات اول کم و نوسان ملایم است.','جفت‌های AUD و NZD فعال‌ترند؛ دلار استرالیا به داده‌های چین و کالاها واکنش نشان می‌دهد.'],
  tips:'برای اسکالپ آرام و رنج‌خوانی مناسب است؛ در این سشن از ورودهای هیجانیِ شکست جعلی دوری کنید و حجم را کوچک نگه دارید.'},
 {id:'tokyo',fa:'توکیو',en:'Tokyo',tz:'Asia/Tokyo',open:0,close:9,color:'#a78bfa',
  hours:'۰۰:۰۰ تا ۰۹:۰۰ UTC', tehran:'۰۳:۳۰ تا ۱۲:۳۰',
  feats:['سشن آسیا با محوریت ین ژاپن (USD/JPY) و بازارهای سهام ژاپن و چین.','نقدینگی متوسط؛ گاهی حرکت‌های تند در اخبار بانک مرکزی ژاپن دیده می‌شود.'],
  tips:'اگر دلار/ین در حال حرکت شارپی است، جهت آسیا اغلب ادامه‌ی روز را تعیین می‌کند؛ سطوح کلیدی آسیا معمولاً در لندن تست می‌شوند.'},
 {id:'london',fa:'لندن',en:'London',tz:'Europe/London',open:8,close:17,color:'#f59e0b',
  hours:'۰۸:۰۰ تا ۱۷:۰۰ UTC', tehran:'۱۱:۳۰ تا ۲۰:۳۰',
  feats:['یکی از دو سشن برتر نقدینگی جهان؛ GBP و EUR پرتحرک‌ترین جفت‌ها.','ساعت ۸ تا ۱۱ UTC شروع قوی لندن است و جابه‌جایی سرمایه‌ی اروپایی بازار را تکان می‌دهد.'],
  tips:'بهترین زمان برای شکست‌های تأییدشده و روندهای روزانه؛ فیک‌اوت‌های دقایق اول لندن را با تأیید کندل بسته معامله کنید.'},
 {id:'newyork',fa:'نیویورک',en:'New York',tz:'America/New_York',open:13,close:21,color:'#22c55e',
  hours:'۱۳:۰۰ تا ۲۱:۰۰ UTC', tehran:'۱۶:۳۰ تا ۰۰:۳۰ بامداد',
  feats:['بزرگ‌ترین سشن دنیا؛ داده‌های آمریکا (۱۳:۳۰ تا ۱۵:۰۰ UTC) جهت بازارهای جهانی را تعیین می‌کند.','هم‌پوشانی لندن–نیویورک (۱۳ تا ۱۷ UTC) پرنقدینگی‌ترین بازه‌ی روز است.'],
  tips:'در هم‌پوشانی، بیشترین حجم و بهترین اسپرد را دارید؛ اخبار مهم آمریکا را قبل از ورود چک کنید و در دقایق خبر از حجم بالا پرهیز کنید.'}];
function inSession(s,h){return s.open<=s.close?(h>=s.open&&h<s.close):(h>=s.open||h<s.close);}
function currentSession(){const h=new Date().getUTCHours();
  return SESSIONS.find(s=>inSession(s,h))||SESSIONS[3];}
let selSess=currentSession().id;
(function buildTicks(){
  const g=$('ticks');let out='';
  for(let i=0;i<60;i++){const a=i*6*Math.PI/180;const big=i%5===0;
    const r1=big?104:112,r2=120;
    out+=`<line x1="${150+r1*Math.sin(a)}" y1="${150-r1*Math.cos(a)}" x2="${150+r2*Math.sin(a)}" y2="${150-r2*Math.cos(a)}" stroke="${big?'#d4af37':'#3b4c73'}" stroke-width="${big?3:1.4}"/>`;
    if(big){const rn=i/5; out+=`<text x="${150+88*Math.sin(a)}" y="${155-88*Math.cos(a)}" text-anchor="middle" fill="#e8eefc" font-size="15" font-weight="bold" font-family="Consolas,monospace">${ [12,1,2,3,4,5,6,7,8,9,10,11][rn] }</text>`;}}
  g.innerHTML=out;
})();
function selObj(){return SESSIONS.find(s=>s.id===selSess)||SESSIONS[0];}
function renderSessChips(){
  $('sesschips').innerHTML=SESSIONS.map(s=>`<button data-s="${s.id}" class="${s.id===selSess?'on':''}">${s.fa} · ${s.en}</button>`).join('');
  $('sesschips').querySelectorAll('button').forEach(b=>b.addEventListener('click',()=>{selSess=b.dataset.s;renderSessChips();renderSessInfo();}));
}
function renderSessInfo(){
  const cur=currentSession(),s=selObj();
  const isCur=s.id===cur.id;
  $('sessinfo').innerHTML=`<h3>${isCur?'🟢 الان در سشن معاملاتی «'+s.fa+'» ('+s.en+') هستیم':(s.fa+' · '+s.en)+' — سشن فعلی: '+cur.fa+' ('+cur.en+')'}</h3>
  <div style="color:var(--mut);font-size:12px;line-height:2">⌚ ساعت سشن: ${s.hours} · <span style="direction:ltr;font-family:Consolas,monospace">${s.tz.replace('_',' ')}</span><br>🕐 به وقت تهران: <b style="color:var(--gold)">${s.tehran}</b></div>
  <ul>${s.feats.map(f=>'<li>'+f+'</li>').join('')}</ul>
  <div class="tip">💡 <b>پیشنهاد:</b> ${s.tips}</div>
  ${cur.id==='london'&&new Date().getUTCHours()>=13?'<div class="tip" style="margin-top:10px;border-color:var(--gold)">🔥 هم‌پوشانی لندن–نیویورک در جریان است؛ پرنقدینگی‌ترین ساعات روز.</div>':''}`;
}
function tickClock(){
  const s=selObj();const now=new Date();
  let hh=0,mm=0,ss=0;
  try{
    const parts=new Intl.DateTimeFormat('en-GB',{timeZone:s.tz,hour12:false,hour:'2-digit',minute:'2-digit',second:'2-digit'}).formatToParts(now);
    const get=t=>+(parts.find(p=>p.type===t)||{}).value||0;
    hh=get('hour')%24;mm=get('minute');ss=get('second');
  }catch(e){hh=now.getUTCHours();mm=now.getUTCMinutes();ss=now.getUTCSeconds();}
  const sa=(ss/60)*360, ma=((mm/60)+(ss/3600))*360, ha=(((hh%12)/12)+(mm/720))*360;
  $('handS').setAttribute('transform',`rotate(${sa} 150 150)`);
  $('handM').setAttribute('transform',`rotate(${ma} 150 150)`);
  $('handH').setAttribute('transform',`rotate(${ha} 150 150)`);
  $('clockcity').textContent=s.fa+' · '+s.en;
  $('clockdigi').textContent=String(hh).padStart(2,'0')+':'+String(mm).padStart(2,'0')+':'+String(ss).padStart(2,'0');
  if(!tickClock._lastInfo||tickClock._lastInfo!==curCache()){tickClock._lastInfo=curCache();renderSessInfo();}
}
function curCache(){const c=currentSession();return c.id+'-'+selSess;}
renderSessChips();renderSessInfo();tickClock();setInterval(tickClock,250);

/* boot */
showView(CUR);
poll();
</script>
</body>
</html>

"""


_MANIFEST_JSON = (
    '{"name":"VIVA-MON.labs \u00b7 \u062f\u0627\u0634\u0628\u0648\u0631\u062f \u0644\u0627\u06cc\u0648 \u0645\u0639\u0627\u0645\u0644\u0627\u062a",'
    '"short_name":"VIVA-MON",'
    '"description":"VIVA-MON.labs live trading dashboard \u00b7 By VAHID LESANI",'
    '"id":"/viva/","start_url":"/viva/","scope":"/viva/",'
    '"display":"standalone","orientation":"portrait",'
    '"theme_color":"#0b0f17","background_color":"#0b0f17","lang":"fa","dir":"rtl",'
    '"icons":['
    '{"src":"icon-192.png","sizes":"192x192","type":"image/png","purpose":"any"},'
    '{"src":"icon-512.png","sizes":"512x512","type":"image/png","purpose":"any"}]}'
)

_SW_JS = (
    "const C='viva-static-v1';"
    "const A=['/viva/icon-192.png','/viva/icon-512.png',"
    "'/viva/apple-touch-icon.png','/viva/logo.png','/viva/favicon.png',"
    "'/viva/manifest.webmanifest'];"
    "self.addEventListener('install',e=>{e.waitUntil("
    "caches.open(C).then(c=>c.addAll(A)).then(()=>self.skipWaiting())"
    ".catch(()=>{}));});"
    "self.addEventListener('activate',e=>{e.waitUntil("
    "caches.keys().then(ks=>Promise.all(ks.filter(k=>k!==C)"
    ".map(k=>caches.delete(k)))).then(()=>clients.claim()));});"
    "self.addEventListener('fetch',e=>{"
    "try{const u=new URL(e.request.url);"
    "if(u.origin===location.origin&&A.indexOf(u.pathname)>=0){"
    "e.respondWith(caches.match(e.request).then(r=>r||fetch(e.request)"
    ".then(res=>{const cl=res.clone();caches.open(C)"
    ".then(c=>c.put(e.request,cl));return res;}).catch(()=>r)));}}"
    "catch(err){}});"
)


def install_viva_live(app) -> bool:
    """Register /viva routes when explicitly enabled + token configured."""
    if not _enabled() or not _token():
        return False
    from flask import jsonify, make_response, request

    def _authorized() -> bool:
        tok = _token()
        if not tok:
            return False
        given = (request.headers.get("X-Viva-Key") or ""
                 or request.args.get("key") or ""
                 or request.cookies.get(_COOKIE) or "")
        return bool(given) and hmac.compare_digest(str(given), tok)

    def _login_page():
        return make_response(_PAGE)

    @app.route("/", methods=["GET"])
    def _viva_root():
        # Opening the bare domain lands on the dashboard instead of a
        # bare Flask 404 (owner 2026-12-27 first-run confusion).
        from flask import redirect

        return redirect("/viva", code=302)

    @app.route("/viva", methods=["GET"])
    @app.route("/viva/", methods=["GET"])
    def _viva_page():
        if _authorized():
            if request.args.get("key"):
                resp = make_response(_PAGE)
                resp.set_cookie(_COOKIE, _token(), httponly=True,
                                samesite="Lax", max_age=30 * 86400)
                return resp
            return make_response(_PAGE)
        return _login_page()

    @app.route("/viva/login", methods=["POST"])
    def _viva_login():
        key = str(request.form.get("key") or "")
        if key and hmac.compare_digest(key, _token()):
            resp = make_response(_PAGE)
            resp.set_cookie(_COOKIE, _token(), httponly=True,
                            samesite="Lax", max_age=30 * 86400)
            return resp
        return _login_page(), 401

    @app.route("/viva/api/state", methods=["GET"])
    def _viva_state():
        if not _authorized():
            return jsonify({"error": "unauthorized"}), 401
        try:
            live = str(request.args.get("price") or "") != "0"
            return jsonify(_state_cached(
                live=live, day=request.args.get("day") or None))
        except Exception as exc:  # never leak internals to the page
            return jsonify({"error": "state_unavailable",
                            "detail": str(exc)[:120]}), 503

    @app.route("/viva/api/macro", methods=["GET"])
    def _viva_macro():
        if not _authorized():
            return jsonify({"error": "unauthorized"}), 401
        try:
            from smart_money.macro_calendar import macro_payload

            return jsonify(macro_payload())
        except Exception as exc:  # never leak internals to the page
            return jsonify({"error": "macro_unavailable",
                            "detail": str(exc)[:120]}), 503

    @app.route("/viva/logout", methods=["POST"])
    def _viva_logout():
        from flask import redirect

        resp = redirect("/viva", code=303)
        resp.set_cookie(_COOKIE, "", expires=0, path="/")
        return resp

    # ── PWA shell (static brand assets only; no data, no auth needed) ──
    _assets_dir = Path(__file__).resolve().parent / "assets"
    _icons_dir = _assets_dir / "app_icons"

    def _asset(directory: Path, filename: str, mimetype: str,
               max_age: int = 86400):
        from flask import send_from_directory

        resp = send_from_directory(str(directory), filename,
                                   mimetype=mimetype)
        resp.headers["Cache-Control"] = f"public, max-age={max_age}"
        return resp

    @app.route("/viva/manifest.webmanifest", methods=["GET"])
    def _viva_manifest():
        resp = make_response(_MANIFEST_JSON)
        resp.headers["Content-Type"] = "application/manifest+json"
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    @app.route("/viva/sw.js", methods=["GET"])
    def _viva_sw():
        resp = make_response(_SW_JS)
        resp.headers["Content-Type"] = "application/javascript"
        resp.headers["Cache-Control"] = "no-cache"
        resp.headers["Service-Worker-Allowed"] = "/viva/"
        return resp

    @app.route("/viva/logo.png", methods=["GET"])
    def _viva_logo():
        return _asset(_assets_dir, "vivasignals-logo.png", "image/png")

    @app.route("/viva/icon-192.png", methods=["GET"])
    def _viva_icon_192():
        return _asset(_icons_dir, "icon-192.png", "image/png")

    @app.route("/viva/icon-512.png", methods=["GET"])
    def _viva_icon_512():
        return _asset(_icons_dir, "icon-512.png", "image/png")

    @app.route("/viva/apple-touch-icon.png", methods=["GET"])
    def _viva_apple_icon():
        return _asset(_icons_dir, "apple-touch-icon.png", "image/png")

    @app.route("/viva/favicon.png", methods=["GET"])
    def _viva_favicon():
        return _asset(_icons_dir, "favicon.png", "image/png")

    return True
