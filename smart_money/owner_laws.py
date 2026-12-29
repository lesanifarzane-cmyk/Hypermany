"""Owner universe laws (2026-12-29).

Two durable, cross-lane rules shared by EVERY publishing lane (flow
scorer, volume ignite futures/spot, spot hunter):

1. ONE POSITION PER SYMBOL PER TEHRAN DAY (owner 2026-12-29): a symbol
   that already OPENED a position in the current Tehran trading day
   (06:00 -> 06:00, the same rollover as the dashboard daily law)
   may not open another one until the next day window -- win or lose.
   Rationale: repeated same-day entries on one broken setup bleed the
   account and multiply noise; one shot per symbol per day keeps the
   signal count controlled and every sample independent for stats.
   The marker is a durable bot_kv key ``sm_dayopen:<day>:<BASE>`` so
   the law survives redeploys and binds all lanes together.  Every
   check/mark is fail-open on storage errors (a broken KV must never
   silence the system; lanes keep their own cooldown/open guards).

2. VIP UNIVERSE (owner 2026-12-29, list supplied same day): the
   owner's symbols (canonical list in ``smart_money.vip_symbols``,
   overridable at runtime via bot_kv ``sm_vip_symbols``) form a
   SEPARATE lane: VIP signals publish to the dedicated VIP channels
   when configured (else in the normal channels with the VIP header
   label), and VIP symbols are filtered OUT of the normal spot
   channel.  The scan universes themselves stay full -- VIP is a
   routing/tagging separation, not a universe restriction (the
   nonce-89 exclusive restriction was replaced by this bifurcation
   on 2026-12-29 evening per owner's clarified law).  Pure helpers,
   unit-testable.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))
_DAYOPEN_PREFIX = "sm_dayopen:"
VIP_KV_KEY = "sm_vip_symbols"

KvGet = Callable[[str, Any], Any]
KvSet = Callable[[str, Any], None]


def _base_of(sym: Any) -> str:
    s = str(sym or "").strip().upper()
    for suf in ("/USDT", "_USDT", "-USDT", "USDT"):
        if s.endswith(suf) and len(s) > len(suf):
            s = s[: -len(suf)]
            break
    return s


def tehran_day_key(now_ms: int | None = None) -> str:
    """Trading-day key with the owner's 06:00 Tehran rollover.

    05:59 Tehran still belongs to the previous day key; 06:00 flips
    to the new day.  Same window the dashboard daily pages use.
    """
    ms = int(now_ms or int(time.time() * 1000))
    local = datetime.fromtimestamp(ms / 1000.0, tz=TEHRAN_TZ)
    if local.hour < 6:
        local = local - timedelta(days=1)
    return local.strftime("%Y-%m-%d")


def dayopen_key(base: str, now_ms: int | None = None) -> str:
    return f"{_DAYOPEN_PREFIX}{tehran_day_key(now_ms)}:{_base_of(base)}"


def symbol_opened_today(base: str, now_ms: int | None = None, *,
                        kv_get: KvGet | None = None) -> bool:
    """True when ``base`` already opened a position this Tehran day."""
    b = _base_of(base)
    if not b or kv_get is None:
        return False
    try:
        return bool(kv_get(dayopen_key(b, now_ms), None))
    except Exception:
        return False


def mark_symbol_opened(base: str, now_ms: int | None = None, *,
                       kv_set: KvSet | None = None, code: str = "") -> None:
    """Record today's open for ``base`` (idempotent, fail-open)."""
    b = _base_of(base)
    if not b or kv_set is None:
        return
    try:
        kv_set(dayopen_key(b, now_ms), {
            "base": b, "code": str(code or ""),
            "ts_ms": int(now_ms or int(time.time() * 1000)),
            "day": tehran_day_key(now_ms),
        })
    except Exception:
        pass


def normalize_vip_symbols(raw: Any, *, max_items: int = 200) -> list[str]:
    """Normalize the owner's VIP list (list/dict/comma-string) to bases.

    Unlike the spot-hunter watchlist this keeps megacaps (BTC/ETH…)
    -- the owner's own list is authoritative for BOTH lanes.
    """
    if raw is None:
        return []
    if isinstance(raw, dict):
        items = raw.get("symbols") or raw.get("bases") or raw.get("tokens") or ()
    elif isinstance(raw, str):
        items = raw.replace("،", ",").replace("\n", ",").split(",")
    elif isinstance(raw, (list, tuple, set)):
        items = raw
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for it in items:
        s = _base_of(it)
        if not s or s == "USDT" or not s.isalnum() or len(s) > 16 or s in seen:
            continue
        seen.add(s)
        out.append(s)
        if len(out) >= int(max_items):
            break
    return out


def load_vip_bases(kv_get: KvGet | None = None) -> set[str]:
    """Effective owner VIP universe.

    A non-empty bot_kv ``sm_vip_symbols`` list overrides the code
    list (``smart_money.vip_symbols.VIP_SYMBOLS``, owner-supplied
    2026-12-29); missing/empty/error falls back to the code list.
    """
    if kv_get is not None:
        try:
            from_kv = set(normalize_vip_symbols(kv_get(VIP_KV_KEY, None)))
            if from_kv:
                return from_kv
        except Exception:
            pass
    try:
        from smart_money.vip_symbols import vip_set
        return vip_set()
    except Exception:
        return set()


def is_vip_symbol(symbol: Any, vip_bases: set[str]) -> bool:
    return _base_of(symbol) in (vip_bases or set())
