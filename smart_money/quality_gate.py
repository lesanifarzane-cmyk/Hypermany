"""Analytical quality gate — loss-streak symbol pause (owner 2026-12-27).

Diagnosis behind the gate (owner report: ~100 positions/day, ~40% of
closes losing, net $ negative despite ~64% win rate): average loss was
~2.1x the average win under the old flat $100@20x sizing.  The $10
risk-budget sizing (calibration round) caps that asymmetry; this gate
adds the second professional layer — after three consecutive losing
closes on a symbol, that symbol is paused for new signals for 12h so a
single broken setup cannot bleed repeatedly while the market regime
that breaks it is still in force.  (Softened from 2 strikes the same
day: it starved VSM together with the payout gate.)

State lives in bot_kv (``sm_quality:streak:<BASE>``) and is written
from the central ``record_outcome`` CLOSE hook, so futures and spot
closes both feed it.  Every function here is fail-open: any storage
error means "no pause" (a broken gate must never silence the system).
"""
from __future__ import annotations

import time
from typing import Any, Callable

STRIKE_LIMIT = 3                 # consecutive $ losses before a pause
PAUSE_MS = 12 * 3600 * 1000      # 12 hours
_KEY_PREFIX = "sm_quality:streak:"


def _base(symbol: str) -> str:
    s = str(symbol or "").strip().upper()
    return s[:-4] if s.endswith("USDT") else s


def _default_get() -> Callable[[str, Any], Any]:
    from database.bot_kv import get_json

    return get_json


def _default_set() -> Callable[[str, Any], bool]:
    from database.bot_kv import set_json

    return set_json


def pause_active(symbol: str, *, get_json: Callable | None = None,
                 now_ms: int | None = None) -> bool:
    """True when the symbol sits in a loss-streak pause window."""
    try:
        gj = get_json or _default_get()
        doc = gj(_KEY_PREFIX + _base(symbol), None) or {}
        if not isinstance(doc, dict):
            return False
        until = int(doc.get("until_ms") or 0)
        strikes = int(doc.get("strikes") or 0)
        now = int(now_ms or time.time() * 1000)
        return strikes >= STRIKE_LIMIT and until > now
    except Exception:
        return False


def record_close(symbol: str, *, win: bool, ts_ms: int | None = None,
                 get_json: Callable | None = None,
                 set_json: Callable | None = None) -> None:
    """Update the streak doc after a CLOSE (win resets, loss strikes)."""
    try:
        base = _base(symbol)
        if not base:
            return
        gj = get_json or _default_get()
        sj = set_json or _default_set()
        now = int(ts_ms or time.time() * 1000)
        doc = gj(_KEY_PREFIX + base, None) or {}
        if not isinstance(doc, dict):
            doc = {}
        if win:
            strikes, until = 0, 0
        else:
            strikes = int(doc.get("strikes") or 0) + 1
            until = int(doc.get("until_ms") or 0)
            if strikes >= STRIKE_LIMIT:
                until = now + PAUSE_MS
            elif until and until <= now:
                until = 0
        sj(_KEY_PREFIX + base,
           {"strikes": strikes, "until_ms": until, "updated_ms": now})
    except Exception:
        pass
