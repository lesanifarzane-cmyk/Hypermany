"""Clean, evidence-driven Telegram messages for Viva Signal Bot v7."""
from __future__ import annotations

import copy
import hashlib
import html
import io
import json
import re
import os
import threading
from functools import lru_cache, wraps
import time
from typing import Dict, List, Optional, Tuple
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, Rectangle
from matplotlib.ticker import FuncFormatter, MaxNLocator, AutoMinorLocator
import matplotlib.image as mpimg
try:
    import mplfinance as mpf
except ImportError:  # lightweight audit/test environments; production pins it
    mpf = None
import math
import numpy as np
import pandas as pd
import requests

from analysis.models import SignalCandidate
from analysis.setup_identity import (canonicalize_candidate_identity,
                                     identity_contract,
                                     public_board_name,
                                     public_setup_name)
from analysis.position_tool import (TOOL_FORWARD_BARS, tool_time_anchors,
                                    tool_timestamp, tool_width_bars)
from analysis.render_contract import (
    PROJECTION_SOLID_FORWARD_BARS, STRUCTURE_LINE_WIDTH, chart_render_dpi,
    projection_solid_end,
)
from analysis.risk import build_money_management
from analysis.trade_management import EXIT_WEIGHTS, build_ladder
from bot.delivery_policy import (
    detailed_alerts_enabled, final_to_main_enabled,
    initial_alert_chart_enabled,
    intermediate_results_enabled, journal_enabled,
    lifecycle_hit_charts_enabled, public_separators_enabled,
    setup_confirm_copy_enabled, setup_status_edits_enabled, stage_a_enabled,
    techclassic_preview_enabled,
)
from config import get_settings
from runtime_cost_guard import cost_span, record_cost_event

SETTINGS = get_settings()
TOKEN = os.getenv("TELEGRAM_TOKEN", "")


def _publication_score_gate(subject, stage: str) -> bool:
    """Fail closed before public side effects on score, symbol or geometry."""
    from analysis.pattern_engine import candidate_pattern_doctrine_eligibility
    from analysis.publication_policy import (geometry_publication_decision,
                                             publication_decision)
    from data.universe import (excluded_macro_alias,
                               universe_market_eligibility)

    canonicalize_candidate_identity(subject)
    identity_ok, identity_reason = identity_contract(subject)
    if not identity_ok:
        sid = (getattr(subject, "signal_id", "")
               if not isinstance(subject, dict) else subject.get("signal_id"))
        print(f"PUBLICATION_IDENTITY_BLOCK | {sid or '?'} | {stage} | "
              f"{identity_reason}")
        return False

    symbol = str(getattr(subject, "symbol", "")
                 or (subject.get("symbol") if isinstance(subject, dict) else "") or "")
    canonical_symbol = excluded_macro_alias(symbol)
    if canonical_symbol:
        print(
            "PUBLICATION_UNIVERSE_BLOCK | "
            f"{getattr(subject, 'signal_id', '?')} | {stage} | "
            f"alias={symbol} | selected={canonical_symbol}"
        )
        return False
    # Setup creation/advancement must prove the underlying. Exit, result and
    # cancellation receipts stay deliverable for already-public legacy chains.
    _universe_stages = {
        "alert", "update", "approach", "approaching", "ready",
        "confirmation", "confirmed", "confirmation_announce", "spot_watch",
        "techclassic_preview",
    }
    if str(stage or "").lower() in _universe_stages:
        market = (getattr(subject, "market", None)
                  if not isinstance(subject, dict) else subject.get("market"))
        eligible, reason = universe_market_eligibility(symbol, market or {})
        if not eligible:
            sid = (getattr(subject, "signal_id", "")
                   if not isinstance(subject, dict) else subject.get("signal_id"))
            print(
                "PUBLICATION_UNIVERSE_BLOCK | "
                f"{sid or '?'} | {stage} | symbol={symbol or '?'} | {reason}"
            )
            return False
        # Spot WATCH cards are explicitly render-only analysis: both sides of
        # every edge are useful as touch/protection warnings, while only the
        # later bullish close can become a LONG trade.  Applying the trade
        # doctrine here blocked every counter-edge warning *after* its chain
        # claim/render and misreported the policy veto as a Telegram failure.
        # Confirmations and every actual trade stage retain the strict doctrine.
        _md_gate = (subject.get("metadata") if isinstance(subject, dict)
                    else getattr(subject, "metadata", None))
        _md_gate = _md_gate if isinstance(_md_gate, dict) else {}
        _spot_watch_only = bool(
            str(stage or "").lower() == "spot_watch"
            and str(_md_gate.get("engine") or "").upper() == "SPOT"
            and str((subject.get("status") if isinstance(subject, dict)
                     else getattr(subject, "status", "")) or "").upper() == "WATCH"
        )
        if not _spot_watch_only:
            doctrine_ok, doctrine_reason = \
                candidate_pattern_doctrine_eligibility(subject)
            if not doctrine_ok:
                sid = (getattr(subject, "signal_id", "")
                       if not isinstance(subject, dict) else subject.get("signal_id"))
                print(
                    "PUBLICATION_DOCTRINE_BLOCK | "
                    f"{sid or '?'} | {stage} | {doctrine_reason}"
                )
                return False
    decision = publication_decision(subject, stage=stage)
    if not decision.allowed:
        print(
            "PUBLICATION_SCORE_BLOCK | "
            f"{decision.signal_id or '?'} | {decision.stage} | "
            f"score={decision.score!r} | min={decision.minimum:g} | {decision.reason}"
        )
        return False
    geometry = geometry_publication_decision(subject, stage=stage)
    if not geometry.allowed:
        print(
            "PUBLICATION_GEOMETRY_BLOCK | "
            f"{geometry.signal_id or '?'} | {geometry.stage} | "
            f"setup={geometry.setup_code or '?'} | {geometry.reason}"
        )
        return False
    return True


def _publication_reward_gate(subject, stage: str) -> bool:
    """Fail closed on an absent or sub-2.5R immutable target plan."""
    from analysis.publication_policy import minimum_reward_decision

    decision = minimum_reward_decision(subject, stage=stage)
    if decision.allowed:
        return True
    print(
        "PUBLICATION_REWARD_BLOCK | "
        f"{decision.signal_id or '?'} | {decision.stage} | "
        f"reward_r={decision.reward_r!r} | min={decision.minimum_r:g} | "
        f"{decision.reason}"
    )
    try:
        md = subject.metadata if isinstance(getattr(subject, "metadata", None), dict) else {}
        md["publication_reward_block_reason"] = decision.reason
        md["publication_reward_r"] = decision.reward_r
        md["publication_reward_min_r"] = decision.minimum_r
        subject.metadata = md
    except Exception:
        pass
    return False


CHAT_ID_EDUCATION = os.getenv("CHAT_ID_SIGNALS", "")
CHAT_ID_EXECUTION = os.getenv("CHAT_ID_APPROACHING", "")
CHAT_ID_RESULTS = os.getenv("CHAT_ID_RESULTS", "")
# Viva 2026-09-16 (PROP-1 approved): VIVA-MON-SIGNALS — the clean journal
# channel: ONLY final alert + Confirmed + TP/stops + final result, mirrored
# with its own internal reply-ladder. Current channels keep everything.
CHAT_ID_VIVA_SIGNALS = os.getenv("CHAT_ID_VIVA_SIGNALS", "")

# ── Round 15 (Viva 09-21): «برای هر تایم‌فریم یک کانال جدا بزنیم … فقط سیگنال
# تایید شده بیاد … کلا هر سیگنال تایید شده فقط به آخرین نتیجه لینک بشه».
# Confirmed-only mirrors of the main channel, one per timeframe family, plus the
# SPOT channel. Empty ids (the state until he creates them) make every path a
# no-op — the feature cannot touch the live channels before it exists.
# ── Viva 09-22: he handed over the real channels by NAME, so the buckets now
# follow HIS names (not the phase-1 guess): 15m/30m/1h live together in
# VIVA-MON-15M-1H, 2h+4h in VIVA-MON-2H-4H, the dailies in VIVA-MON-1D and the
# spot engine has VIVA-MON-SPOT. Old SWING_* names stay as fallbacks so no
# deploy can lose a channel by renaming.
CHAT_ID_SWING_SHORT = os.getenv("CHAT_ID_TF_15M_1H",
                                os.getenv("CHAT_ID_SWING_SHORT", ""))  # 15m · 30m · 1h
CHAT_ID_SWING_MID = os.getenv("CHAT_ID_TF_2H_4H",
                              os.getenv("CHAT_ID_SWING_MID", ""))      # 2h  · 4h
CHAT_ID_SWING_LONG = os.getenv("CHAT_ID_TF_1D",
                               os.getenv("CHAT_ID_SWING_LONG", ""))    # 1d  · 3d · 1w
CHAT_ID_SPOT = os.getenv("CHAT_ID_SPOT", "")                           # spot engine

# Viva 2026-09-11: ONE block template for every message in every channel —
# bold section titles, related emoji, ━ rules between logical blocks.
VIVA_SEP = "━" * 20
# FORMAT-3 (09-16): the thinner rule BETWEEN concepts inside one section —
# «بین مفاهیم خطوط جداکننده بیاد وگرنه نامفهوم است».
VIVA_SEP_ITEM = "━" * 10

# Viva 2026-09-16: «هیچ کلمه انگلیسی نیاد» — session codes speak Persian.
_SESS_FA = {"SYDNEY": "سدنی", "ASIA": "آسیا", "TOKYO": "توکیو",
            "LONDON": "لندن", "NY": "نیویورک", "NEW_YORK": "نیویورک",
            "LONDON_NY_OVERLAP": "هم‌پوشانی لندن-نیویورک",
            "LATE_NY": "پایان نیویورک", "OFF_HOURS": "خارج از سشن‌های اصلی",
            "OFF_SESSION": "خارج از سشن‌های اصلی"}


def _sep_bullets(block: str) -> str:
    """Viva 09-17 (reverses FORMAT-3): «خطوط جدا کننده زیاد بود» — bullets
    inside a section now stack with plain newlines; ━ lives ONLY between the
    major sections of the detailed message."""
    return block or ""
CHAT_ID_ADMIN = os.getenv("CHAT_ID", "")

# Telegram traffic comes from several worker threads.  Keep one requests
# Session per thread: connection pooling removes a TLS handshake per photo/text
# without sharing mutable Session state across threads.
_HTTP_LOCAL = threading.local()


def _http_session() -> requests.Session:
    session = getattr(_HTTP_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        session.headers.update({"User-Agent": "viva-signal-bot/7.0"})
        _HTTP_LOCAL.session = session
    return session


# Chart identity: Viva's own TradingView look (R99k design-v2: white,
# green/red candles, black tags, designer signature atop).
# CHART_STYLE=dark restores the old night theme; all colors remain
# overridable via the CHART_*_COLOR envs.
_CHART_PRESETS = {
    "light": {
        # R99k design-v2: white margins/panel (spot-fidelity parity).
        "figure": "#FFFFFF",
        "panel": "#FFFFFF",
        "grid": "#E9E9E9",
        "text": "#25272B",
        "muted": "#74716C",
        "bull": "#F3E7DA",
        "bear": "#3D4046",
        "entry": "#2962FF",
        "supply": "#F23645",
        "demand": "#089981",
        "supply_text": "#B81B29",
        "demand_text": "#06705E",
        "invalidation": "#F23645",
        "tp1": "#089981",
        "tp2": "#2962FF",
        "liquidity": "#7B3FF2",
        "structure": "#2962FF",
        "trend": "#3D4046",
        "volume_up": "#9BD9C6",
        "volume_down": "#F3B3B8",
    },
    "dark": {
        "figure": "#0B101A",
        "panel": "#111827",
        "grid": "#273449",
        "text": "#E5EDF7",
        "muted": "#94A3B8",
        "bull": "#00C2A8",
        "bear": "#FF5C6C",
        "entry": "#FFC857",
        "supply": "#FF5C6C",
        "demand": "#00C2A8",
        "supply_text": "#FF8B97",
        "demand_text": "#4AE3CE",
        "invalidation": "#FF4757",
        "tp1": "#39D98A",
        "tp2": "#00B8D9",
        "liquidity": "#A78BFA",
        "structure": "#38BDF8",
        "trend": "#E5EDF7",
    },
}
_STYLE_NAME = (os.getenv("CHART_STYLE", "light") or "light").lower()
_BASE = _CHART_PRESETS["dark" if _STYLE_NAME == "dark" else "light"]
# CHART-8 (Viva 09-16, verbatim palette): «فلگ لیمیت و فیلیپ زون به ترتیب زرد
# لیمویی و نارنجی روشن برای نزولی؛ سبز فسفری روشن و آبی روشن برای صعودی؛
# اوردرابلاک نزولی قرمز کمرنگ مایل به صورتی، صعودی سبز چمنی روشن؛ بقیهٔ
# نواحی عرضه قرمز کمرنگ و تقاضا سبز کمرنگ» — very faint fills, NO border,
# Persian names printed in the candle-free margin, never over the candles.
ZONE_KIND_FA = {
    "FVG": "FVG", "ORDER_BLOCK": "اوردرابلاک",
    "OB + FVG CONFLUENCE": "اوردرابلاک + FVG",
    "INVERSE FVG / BREAKER": "IFVG / بریکر",
    "SUPPLY/DEMAND FLIP": "فیلیپ‌زون", "P1234 POINT-2 FLIP": "فیلیپ‌زون",
    "BROKEN TRENDLINE": "BOS / بریک‌رتست",
    "TRENDLINE BREAK WATCH (LINE ZONE)": "BOS / بریک‌رتست",
    "INTRA-BREAK BASE": "بیس داخلی شکست",
    "PINVAL": "ناحیهٔ پین‌بار", "ALBROX SPIKE RECLAIM BASE": "بیس البروکس",
}
ZONE_PALETTE = {
    ("FLAG", "SHORT"): ("#D4E157", "#827717"),   # زرد لیمویی
    ("FLAG", "LONG"): ("#B9F6CA", "#1B5E20"),    # سبز فسفری روشن
    ("FLIP", "SHORT"): ("#FFCC80", "#E65100"),   # نارنجی روشن
    ("FLIP", "LONG"): ("#81D4FA", "#01579B"),    # آبی روشن
    ("OB", "SHORT"): ("#F3C1C6", "#880E4F"),     # قرمز کمرنگ مایل به صورتی
    ("OB", "LONG"): ("#AED581", "#33691E"),      # سبز چمنی روشن
    ("SR", "SUPPLY"): ("#E8A9A9", "#B71C1C"),    # قرمز کمرنگ
    ("SR", "DEMAND"): ("#A9CDB0", "#1B5E20"),    # سبز کمرنگ
    ("DEF", "SHORT"): ("#E8A9A9", "#B71C1C"),
    ("DEF", "LONG"): ("#A9CDB0", "#1B5E20"),
}


def _zone_family(poi: str) -> str:
    p = str(poi or "").upper()
    if "FLAG" in p or "LIMIT" in p or "DIAMOND" in p:
        return "FLAG"
    if "ORDER_BLOCK" in p or p.startswith("OB"):
        return "OB"
    if "FVG" in p or "BREAKER" in p:
        return "FVG"
    if "FLIP" in p:
        return "FLIP"
    return "DEF"


def pin_setup_owned_zone_contract(md: dict, setup_code: str = "") -> bool:
    """True only for a detector-frozen PINWALL/PINVAL zone contract."""
    return bool(
        str(setup_code or "").upper() in {"PINVAL", "PINWALL", "PINWALLQ"}
        and isinstance(md, dict)
        and (md.get("pin_zone_locked") or md.get("pin_render_contract_locked"))
    )


def pin_zone_presentation_bias(md: dict, direction: str = "",
                               poi_mid: float = 0.0,
                               live_price: float = 0.0) -> str:
    """Immutable PIN polarity for labels/colours; live price is last fallback.

    A valid short supply remains SUPPLY after price moves away from it.  The old
    midpoint-vs-live rule relabelled exactly those charts as DEMAND.
    """
    md = md if isinstance(md, dict) else {}
    zone = md.get("pin_authorizing_zone")
    values = [md.get("pin_zone_bias"),
              zone.get("bias") if isinstance(zone, dict) else None,
              md.get("pin_zone_kind")]
    for raw in values:
        side = str(raw or "").upper()
        if side in {"SUPPLY", "DEMAND"}:
            return side
    d = str(direction or "").upper()
    if d == "SHORT":
        return "SUPPLY"
    if d == "LONG":
        return "DEMAND"
    try:
        return "SUPPLY" if float(poi_mid) >= float(live_price) else "DEMAND"
    except (TypeError, ValueError):
        return "DEMAND"


# r59 (Viva chart dictation 09-28): classic PATTERNS far from the live price
# paint BLUE; trends and near-price patterns keep red-above/green-below.
# Zone boxes AWAY from the price become faint family guides — red shades
# above the price, green shades below — one ordered shade per kind
# (SR → FVG → OB → FLAG), fill only (NO border), name parked in the
# right-hand notes margin, never over the candles. R99k: green/red
# candle bodies are the DEFAULT (Viva-approved); CHART_CANDLE_STYLE=ink
# restores monochrome.
_PATTERN_BLUE = "#2962FF" if _STYLE_NAME == "light" else "#4D8DFF"
_ZONE_SHADES = {
    "above": {"SR": "#E0A3A3", "FVG": "#D47E7E", "OB": "#C25555", "FLAG": "#A83B3B"},
    "below": {"SR": "#A3CBA8", "FVG": "#7CBB89", "OB": "#57A46B", "FLAG": "#3A8B55"},
}
_CANDLE_STYLE = (os.getenv("CHART_CANDLE_STYLE", "cryptocove") or "cryptocove").lower()


# 2026-10-27 PRICE-LADDER SPACE LAW.  The user distinguishes the whole image
# (canvas/figure) from the candle panel (axes).  Keep the candle panel's exact
# width and every in-panel detail unchanged, but translate the complete price
# + volume panel left by 2.6 % of the 15-inch canvas (~0.99 cm).  The released
# space belongs to the right-hand price ladder, so BTC comma labels and
# micro-priced symbols such as SHIB never clip.  This is a translation, not a
# shrink/zoom: RIGHT - LEFT remains the previous 0.925 panel width.
SETUP_PANEL_LEFT = 0.014
SETUP_PANEL_RIGHT = 0.9390
SETUP_PANEL_W = SETUP_PANEL_RIGHT - SETUP_PANEL_LEFT

# Owner 2026-12-04: the live candle must stay at least eighteen candle-widths
# left of the price axis and setup boxes must own sixteen clear future columns.
# Two guard columns keep a box edge/label off the in-panel price ladder.
SETUP_LIVE_AXIS_MIN_CANDLE_WIDTHS = 18
SETUP_BOX_FUTURE_COLUMNS = 16
SETUP_BOX_AXIS_GUARD_COLUMNS = 2


def _setup_future_space_bars(count: int, frozen_pad: int = 0) -> int:
    """Return a setup future strip that cannot violate the 18/16-column law.

    The proportional rule still prevents a deep-history chart from receiving a
    visually tiny strip.  A legacy per-id freeze may retain a larger pad, but a
    smaller historical value is upgraded without changing any detector data.
    """
    try:
        n = max(0, int(count or 0))
    except (TypeError, ValueError):
        n = 0
    try:
        frozen = max(0, int(frozen_pad or 0))
    except (TypeError, ValueError):
        frozen = 0
    minimum = max(
        SETUP_LIVE_AXIS_MIN_CANDLE_WIDTHS,
        SETUP_BOX_FUTURE_COLUMNS + SETUP_BOX_AXIS_GUARD_COLUMNS,
    )
    return max(minimum, frozen, int(round(0.093 * float(n))))


def _setup_box_right_x(count: int, axis_right: float = None) -> float:
    """Right edge for every setup box/rail, safely before the price axis.

    The newest candle is ``count-1``.  A box may use exactly sixteen candle
    widths from that point, while at least two further columns stay completely
    empty before the in-panel price ladder.  No painter may substitute the axis
    right edge for this boundary.
    """
    n = max(1, int(count or 1))
    live_x = float(n - 1)
    if axis_right is None:
        axis_right = float(n + _setup_future_space_bars(n))
    return float(min(
        live_x + float(SETUP_BOX_FUTURE_COLUMNS),
        float(axis_right) - float(SETUP_BOX_AXIS_GUARD_COLUMNS),
    ))


CHART_THEME = {
    key: os.getenv(f"CHART_{key.upper()}_COLOR", default)
    for key, default in _BASE.items()
}


def _darken_hex(color: str, factor: float = 0.84) -> str:
    try:
        raw = str(color or "").lstrip("#")
        if len(raw) != 6:
            return color
        vals = [max(0, min(255, round(int(raw[i:i + 2], 16) * factor)))
                for i in (0, 2, 4)]
        return "#" + "".join(f"{v:02X}" for v in vals)
    except Exception:
        return color


def _setup_pattern_line_style(setup_code: str, side: str, base_color: str,
                              base_width: float = 2.0) -> tuple[str, float]:
    """Uniform setup paint; geometry and detection stay untouched.

    ALBROX remains detector/geometry-owned, but no longer invents a darker or
    thicker visual dialect. Both rails and every other setup/Spot structure use
    the renderer-neutral canonical stroke.
    """
    _ = side
    _ = setup_code
    _ = base_width
    return base_color, STRUCTURE_LINE_WIDTH


def _suppress_mini_pattern_rails(pattern: dict, principal_only: bool) -> bool:
    """Hide generic mini flags, never a detector-owned principal flag."""
    try:
        is_mini = str((pattern or {}).get("type") or "").upper().startswith(
            ("FLAG", "PENNANT"))
        return bool(is_mini
                    and not (pattern or {}).get("engine_geometry")
                    and not (bool(principal_only)
                             and bool((pattern or {}).get("principal_geometry"))))
    except Exception:
        return False


def _make_market_colors(mpf, setup_code: str = ""):
    """Mplfinance palette; TECHCLASSIC alone uses the approved monochrome."""
    if str(setup_code or "").upper() == "TECHCLASSIC":
        _edge = "#202124" if _STYLE_NAME != "dark" else "#FFFFFF"
        return mpf.make_marketcolors(
            up="#FFFFFF", down="#111111",
            edge={"up": _edge, "down": _edge},
            wick={"up": _edge, "down": _edge},
            volume={"up": "#AEB4BC", "down": "#50565E"},
        )
    if _CANDLE_STYLE == "cryptocove":
        return mpf.make_marketcolors(
            up="#089981", down="#F23645",
            edge={"up": "#089981", "down": "#F23645"},
            wick={"up": "#089981", "down": "#F23645"},
            volume={"up": "#9BD9C6", "down": "#F3B3B8"},
        )
    if _STYLE_NAME == "dark":
        return mpf.make_marketcolors(
            up=CHART_THEME["bull"], down=CHART_THEME["bear"],
            edge="inherit", wick="inherit", volume="in",
        )
    return mpf.make_marketcolors(
        up=CHART_THEME["bull"], down=CHART_THEME["bear"],
        edge={"up": "#6C625C", "down": "#3D4046"},
        wick={"up": "#6C625C", "down": "#3D4046"},
        volume={"up": CHART_THEME["volume_up"], "down": CHART_THEME["volume_down"]},
    )


CHART_BRAND_NAME = os.getenv("CHART_BRAND_NAME", "VIVA SIGNALS PRO").upper()
CHART_BRAND_HANDLE = os.getenv("CHART_BRAND_HANDLE", "")
CHART_LOGO_PATH = os.getenv(
    "CHART_LOGO_PATH",
    os.path.join(os.path.dirname(os.path.dirname(__file__)), "assets", "vivasignals-logo@4x.png"),
)
CHART_LOGO_MASTER_PATH = os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "assets", "vivasignals-logo-master.png")
SETUP_STICKER_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "assets", "stickers")
SETUP_HEADER_LOGO_HEIGHT_PX = 81


@lru_cache(maxsize=12)
def _setup_logo_image(target_height_px: int):
    """Rasterise the owner-approved @4x mark exactly once onto white.

    Contract: crop the real alpha bounds, one Lanczos resize to final pixels,
    alpha-composite on white, then hand opaque RGB to Agg.  The master asset is
    never substituted and no second resize/premultiplication repair is applied.
    """
    try:
        from PIL import Image
        src = Image.open(CHART_LOGO_PATH).convert("RGBA")
        alpha_box = src.getchannel("A").getbbox()
        if alpha_box:
            src = src.crop(alpha_box)
        height = max(8, min(220, int(round(target_height_px or 8))))
        size = (max(1, int(math.ceil(
                    src.width * height / max(1, src.height)))),
                height)
        resampling = getattr(Image, "Resampling", Image)
        mark = src.resize(size, resampling.LANCZOS)
        white = Image.new("RGBA", mark.size, (255, 255, 255, 255))
        white.alpha_composite(mark)
        return np.asarray(white.convert("RGB"), dtype=np.uint8)
    except Exception as exc:
        print(f"Setup logo preprocessing warning: {exc}")
        try:
            from PIL import Image
            fallback = Image.open(CHART_LOGO_PATH).convert("RGBA")
            alpha_box = fallback.getchannel("A").getbbox()
            if alpha_box:
                fallback = fallback.crop(alpha_box)
            height = max(8, min(220, int(round(target_height_px or 8))))
            width = max(1, int(math.ceil(fallback.width * height /
                                         max(1, fallback.height))))
            resampling = getattr(Image, "Resampling", Image)
            fallback = fallback.resize((width, height), resampling.LANCZOS)
            white = Image.new("RGBA", fallback.size, (255, 255, 255, 255))
            white.alpha_composite(fallback)
            return np.asarray(white.convert("RGB"), dtype=np.uint8)
        except Exception:
            return np.full((max(8, int(target_height_px or 8)), 8, 3),
                           255, dtype=np.uint8)

# ── Viva 09-21: «موتور تولید زبان فارسی در چارت خرابه» — Persian drawn into a
# figure needs a font WITH Arabic glyphs and needs shaping + bidi. Both live in
# analysis.fa_text; chart code must call fa_chart() for any Persian label.
from analysis.fa_text import fa as fa_chart, use_persian_font as _fa_use_font
SIGNAL_SEPARATOR = os.getenv(
    "SIGNAL_SEPARATOR_TEXT",
    "⬛⬛⬛",
)
        # v7.6 chart overlays (Viva's chart-design references)
_CHART_SCENARIO_ZIGZAG = os.getenv("CHART_SCENARIO_ZIGZAG", "off").strip().lower() in {"1", "on", "true", "yes"}
_CHART_RANGE_OVERLAY = os.getenv("CHART_RANGE_OVERLAY", "on").strip().lower() in {"1", "on", "true", "yes"}
# ── Round 15 (Viva 09-21, verbatim): «این باکس رو از چارت‌های پراپ فعلی مون در
# ۵ ستاپ حذف بکن … این باکس‌ها برای معاملات اسپات هستن نه فیوچرز» — the vertical
# green measured-move box leaves every futures chart (alert, update AND
# confirmation). The long/short trade tool is untouched; the box returns only on
# the SPOT charts, where it was asked for.
_CHART_MEASURE_BOX = os.getenv("CHART_MEASURE_BOX", "off").strip().lower() in {"1", "on", "true", "yes"}
_CHART_STRUCTURE_LINES = os.getenv("CHART_STRUCTURE_LINES", "on").strip().lower() in {"1", "on", "true", "yes"}


def _e(value) -> str:
    return html.escape(str(value), quote=False)


def _ascii_digits(value) -> str:
    """Return text with every Unicode decimal digit normalized to ASCII."""
    import unicodedata as _ud
    out = []
    for char in str(value or ""):
        try:
            out.append(str(_ud.decimal(char)))
        except (TypeError, ValueError):
            out.append(char)
    return "".join(out)


def _public_code(candidate: SignalCandidate) -> str:
    # Public identifiers are machine tokens even inside Persian cards.  Never
    # let an RTL translation pass turn their six digits into Persian numerals.
    return _ascii_digits((candidate.metadata or {}).get("public_code")
                         or candidate.signal_id)


def _artifact_signal_id(candidate: SignalCandidate) -> str:
    """Immutable storage/registry id printed on the chart artifact itself.

    Telegram reply chains continue to speak the short public code.  The footer
    is provenance, so it prefers the real registry ``signal_id`` whenever the
    render object still carries it (or an explicit replay snapshot records it).

    Owner unique-ID law (2026-12-29): when the candidate carries a
    NEW-engine public ID, the chart's bottom-left footer stamps THAT
    ID -- the exact minted code of this position -- so the artifact
    itself can never bear another card's identity.
    """
    md = dict(getattr(candidate, "metadata", None) or {})
    pub = str(md.get("public_code") or "").strip()
    if pub:
        try:
            from smart_money.public_ids import is_new_public_id

            if is_new_public_id(pub):
                return _ascii_digits(pub)
        except Exception:
            pass
    value = str(md.get("artifact_signal_id")
                or getattr(candidate, "signal_id", "") or "").strip()
    return _ascii_digits(value or _public_code(candidate))


def _iran_time(candidate: SignalCandidate) -> str:
    try:
        value = str(getattr(candidate, "confirmed_at", "") or candidate.created_at).replace("Z", "+00:00")
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo("UTC"))
        return dt.astimezone(ZoneInfo("Asia/Tehran")).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "—"


def _candidate_send_latency(candidate: SignalCandidate) -> str:
    try:
        value = str(getattr(candidate, "confirmed_at", "") or candidate.created_at).replace("Z", "+00:00")
        then = datetime.fromisoformat(value)
        if then.tzinfo is None:
            then = then.replace(tzinfo=ZoneInfo("UTC"))
        seconds = max(0, int((datetime.now(ZoneInfo("UTC")) - then.astimezone(ZoneInfo("UTC"))).total_seconds()))
        return f"{seconds // 60}m {seconds % 60}s"
    except Exception:
        return "—"


_TF_FA = {"1d": "روزانه", "4h": "۴ ساعته", "2h": "۲ ساعته", "1h": "۱ ساعته",
          "30m": "۳۰ دقیقه", "15m": "۱۵ دقیقه", "5m": "۵ دقیقه",
          "3m": "۳ دقیقه", "1m": "۱ دقیقه"}

# ── Clarified futures position-tool time law (2026-11-28) ────────────────
# TP/Stop price contact inside the horizontal tool is NOT an escape.  Only the
# first fully closed trigger candle outside the frozen right-time boundary may
# authorize one display change while the position is still open: 1H → 2H.
# There is no second/third rung and no fallback to 4H.  The renderer preserves
# the tool's candle-column count on 2H; analysis.position_tool owns that count.
LIFECYCLE_VIEW_LADDER = {"30m": ["1h", "2h"], "1h": ["2h"], "4h": ["8h"]}
POSITION_TOOL_TIME_STEP_SETUPS = {"TECHCLASSIC", "ALBROX", "TLBREAK", "PINVAL"}

LIFECYCLE_MAX_VIEW_BARS = 110      # tool origin must stay on the 150-bar canvas


def _htf_context_bits(candidate: SignalCandidate) -> List[str]:
    """Higher-timeframe context BITS for every alert message — where we are
    relative to important zones and what just broke (Viva's context rule).
    Callers join them with the separator they need (FORMAT-3: item rules)."""
    md = candidate.metadata or {}
    bits: List[str] = []
    ctx_tf = (md.get("tl_context_tf") or md.get("pin_ctx_tf") or md.get("context_tf") or "").strip()
    if ctx_tf:
        tf_fa = _TF_FA.get(ctx_tf, ctx_tf.upper())
        if candidate.setup_code in ("TLBREAK", "TECHCLASSIC") and md.get("tl_pattern_fa"):
            st = "شکسته شده" if md.get("tl_stage") == "JUST_BROKE" else "در آستانهٔ شکست است"
            bits.append(f"{md['tl_pattern_fa']} در تایم {tf_fa} {st}")
        elif candidate.setup_code == "PINVAL":
            bits.append(f"کانتکست معتبرسنج: تایم {tf_fa}")
        else:
            bits.append(f"کانتکست تحلیل: تایم {tf_fa}")
    if md.get("sweep_level"):
        bits.append("نقدینگی پشت سقف/کف قبلی جمع شده (Liquidity Sweep)")
    if md.get("structure_level"):
        bits.append("یک سطح ساختار مهم در تایم بالاتر شکسته شده (BOS/MSS)")
    if candidate.setup_code == "PINVAL":
        doji = "؛ دو‌جی کناری هم دیده می‌شود" if md.get("pin_has_doji") else ""
        bits.append(f"کندل داخل {md.get('pin_zone_fa', 'ناحیهٔ مهم')} شکل گرفته{doji}")
    if candidate.bias in ("BULLISH", "BEARISH"):
        bits.append("بایاس ساختاری: " + ("صعودی" if candidate.bias == "BULLISH" else "نزولی"))

    # v7.6.3 compact multi-TF read (Viva's rule: SHORT narrative — structure
    # bias of the higher TFs plus a natural-language note only when price is
    # near an important level).
    mtf = md.get("mtf_struct") or {}
    near = md.get("nearest_zones") or []
    style = candidate.style.upper()
    show_tfs = ("1d", "4h") if style == "SWING" else ("4h", "1h")
    if style == "SCALP":
        show_tfs = ("4h", "1h")
    seg = []
    for tf in show_tfs:
        row = mtf.get(tf)
        if not row:
            continue
        bias = row.get("bias", "NEUTRAL")
        bias_fa = {"BULLISH": "صعودی 🟢", "BEARISH": "نزولی 🔴", "NEUTRAL": "خنثی ⚪"}.get(bias, "خنثی ⚪")
        rsi_val = row.get("rsi")
        tag = ""
        if isinstance(rsi_val, (int, float)):
            if rsi_val >= 70:
                tag = " (RSI افراطی⚠️)"
            elif rsi_val <= 30:
                tag = " (RSI اشباع فروش⚠️)"
        seg.append(f"{_TF_FA.get(tf, tf.upper())}: {bias_fa}{tag}")
    if seg:
        bits.append("ساختار تایم‌های بالاتر → " + " | ".join(seg))
    allowed = {"1d", "4h"} if style == "SWING" else {"4h", "1h"}
    z_above = [z for z in near if z.get("side") == "above" and z.get("tf") in allowed]
    z_below = [z for z in near if z.get("side") == "below" and z.get("tf") in allowed]
    if z_above:
        z = z_above[0]
        if z["dist_atr"] <= 5:
            note = f"نزدیک‌ترین سطح بالای قیمت: سقف {_TF_FA.get(z['tf'], z['tf'])} {_price(z['level'])} (≈{z['dist_atr']} واحد نوسان)"
            if z["dist_atr"] <= 1.5:
                note += " — ⚠️ در همسایگی مقاومت مهم هستیم"
            bits.append(note)
    if z_below:
        z = z_below[0]
        if z["dist_atr"] <= 5:
            note = f"نزدیک‌ترین سطح زیر قیمت: کف {_TF_FA.get(z['tf'], z['tf'])} {_price(z['level'])} (≈{z['dist_atr']} واحد نوسان)"
            if z["dist_atr"] <= 1.5:
                note += " — ⚠️ در همسایگی حمایت مهم هستیم"
            bits.append(note)
    return bits


def _htf_context_fa(candidate: SignalCandidate) -> str:
    return "🧭 <b>کانتکست تایم بالاتر</b>\n" + "\n".join(f"• {_e(b)}" for b in _htf_context_bits(candidate))


def _confirm_rule_fa(candidate: SignalCandidate) -> str:
    """Viva's requirement: every alert states the confirmation condition AND
    the invalidation condition up front, in one glanceable line."""
    md = candidate.metadata or {}
    if candidate.setup_code == "PINVAL":
        tf_fa = _TF_FA.get(str(md.get("pin_tf") or ""), candidate.trigger_timeframe)
        hi, lo = float(md.get("pin_high") or 0), float(md.get("pin_low") or 0)
        if candidate.direction == "LONG":
            cond = f"کلوز {tf_fa} بالای {_price(hi)}"
            kill = f"کلوز {tf_fa} زیر {_price(lo)}"
        else:
            cond = f"کلوز {tf_fa} زیر {_price(lo)}"
            kill = f"کلوز {tf_fa} بالای {_price(hi)}"
        # ── Viva 09-21 (round 15), verbatim: «چرا هنوز در توضیحات می‌گه تا ۳ کندل
        # یک ساعته کلوز بالای فلان شرط تایید است؟؟» — there is no candle cap in the
        # engine (his 09-17 rulilng removed it) and now the text says the same:
        # the FIRST valid close beyond the named level is the confirmation, and
        # it stays valid until the invalidation level is broken.
        return (f"⚖️ <b>شرط تأیید:</b> اولین کلوزِ معتبرِ {tf_fa} بالای/زیر سطحِ نام‌برده — "
                f"{cond} • <b>ابطال:</b> {kill}")
    ctf = str(md.get("confirm_tf") or "").upper()
    if not ctf:
        # never print a blank timeframe: fall back to the standard ladder
        # (one step below the pattern TF) — same rule the engine confirms on
        try:
            from analysis.setups_v7 import confirm_timeframe_for_pattern, timeframe_profile
            _ctx, _mid_tf, _trg = timeframe_profile(candidate.style)
            ctf = str(confirm_timeframe_for_pattern(
                _ctx, candidate.style, candidate.trigger_timeframe or _trg) or "").upper()
        except Exception:
            ctf = ""
    ctf_fa = _TF_FA.get(ctf.lower(), ctf) or "تایم تأیید"
    return (
        f"⚖️ <b>شرط تأیید:</b> اولین کلوزِ معتبرِ بسته‌شده فراتر از خط یا ضلعِ الگو، در {ctf_fa} یا تایم الگو، به جهت سناریو (پولبک شرط نیست)؛ برای سناریوهای داخلی: اولین نشانهٔ معتبر روی ناحیه (پین‌بار/کی‌بار/انگالف/BOS/کمپرشن)"
        f" • <b>ابطال:</b> عبور معتبر از {_price(candidate.sl)}"
    )


def _confirm_rule_block(candidate: SignalCandidate) -> str:
    """FORMAT-3 (Viva 09-16, his corrected paste): the ⚖️ section is THREE
    concepts split by item rules — the confirmation condition, the internal
    scenario doctrine (each term EXPLAINED, not just listed), and the
    invalidation. The active internal sign itself is analyzed in the 🔥 block."""
    full = _confirm_rule_fa(candidate)
    if " • <b>ابطال:</b> " in full:
        head, kill = full.split(" • <b>ابطال:</b> ", 1)
    else:
        head, kill = full, f"عبور معتبر از {_price(candidate.sl)}"
    parts = [head]
    if candidate.setup_code != "PINVAL":
        parts.append(
            "برای سناریوهای داخلی: اولین نشانهٔ معتبر روی ناحیه — "
            "<b>انگالفینگ</b> یعنی کندلی که بدنهٔ کندل پیشین را کامل می‌بلعد؛ "
            "<b>پین‌بار</b> یعنی شدوی بلند با بدنهٔ کوچک (جاروی نقدینگی)؛ "
            "<b>فشردگی/کامپرشن</b> یعنی پیلهٔ کندل‌های ریز پیش از انفجار حرکت؛ "
            "<b>BOS</b> یعنی شکست سطح ساختاری. هرکدام که همین حالا روی ناحیه شکل "
            "گرفته، در بخش «🔥 نشانهٔ فعال روی ناحیه» با تحلیل دوخطی آمده است.")
    parts.append(f"<b>ابطال:</b> {kill}")
    return "\n".join(parts)


def _why_fa(candidate: SignalCandidate, limit: int = 6) -> str:
    """🔍 «چرا این هشدار صادر شد؟» — the plain-language confluence list every
    alert/signal must carry per Viva's v7.6 spec."""
    items: List[str] = []
    md = candidate.metadata or {}
    if candidate.strategy_fa:
        items.append(f"ستاپ: {candidate.strategy_fa}")
    for item in candidate.evidence:
        if item.confirmed:
            first_line = str(item.title or "").strip()
            if first_line:
                items.append(first_line)
    for conf in (candidate.confirmations or [])[:2]:
        first_line = str(conf).split(".")[0].split("؛")[0].strip()
        if first_line:
            items.append(first_line)
    if md.get("tl_pattern_fa"):
        items.append(str(md["tl_pattern_fa"]))
    if md.get("div_fa"):
        items.append(str(md["div_fa"]))
    deduped: List[str] = []
    seen = set()
    for item in items:
        if item not in seen:
            deduped.append(item)
            seen.add(item)
    body = "\n".join(f"• {_e(x)}" for x in deduped[:limit]) or "• شواهد ساختاری کامل شد."
    return f"🔍 <b>چرا این {'سیگنال' if candidate.status == 'CONFIRMED' else 'هشدار'} صادر شد؟</b>\n{body}"


def _price(value: float) -> str:
    """Viva 09-17 (verbatim): «اعداد با دو اعشار بیشتر نیان در هیچ عددی ...
    حداکثر ۲ رقم اعشار» — big numbers 2 decimals; sub-$1 keeps 2 significant
    digits so cheap coins stay readable."""
    value = float(value)
    absolute = abs(value)
    if absolute >= 1000:
        return f"{value:,.2f}"
    if absolute >= 100:
        s = f"{value:.2f}"
    elif absolute >= 1:
        s = f"{value:.3f}"          # Viva 09-17: 1-99 -> 3 decimals
    elif value == 0:
        return "0"
    else:
        import math as _math        # sub-$1 -> 4 significant digits
        s = f"{value:.{max(1, 3 - _math.floor(_math.log10(absolute)))}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _axis_price(value: float, _position=None) -> str:
    value = float(value)
    absolute = abs(value)
    if absolute >= 1000:
        return f"{value:,.0f}"
    if absolute >= 100:
        return f"{value:,.2f}"
    if absolute >= 1:
        return f"{value:.4f}"
    if absolute == 0:
        return "0"
    # 2026-10-27 micro-price law: six fixed decimals collapse every SHIB tick
    # near 0.0000048 into the same ``0.000005`` label.  Keep four significant
    # digits in plain decimal notation (never scientific), capped defensively
    # at 12 decimal places.  Ordinary sub-dollar symbols retain their existing
    # concise labels after trailing-zero stripping.
    import math as _math
    _places = min(12, max(4, 3 - int(_math.floor(_math.log10(absolute)))))
    _s51 = f"{value:.{_places}f}".rstrip("0").rstrip(".")
    return _s51 if _s51 else "0"


def _market_label(candidate: SignalCandidate) -> str:
    asset_class = str(candidate.market.get("asset_class") or "CRYPTO").upper()
    venue = str(candidate.market.get("venue") or "BYBIT").upper()
    labels = {
        "FOREX": "فارکس",
        "METAL": "فلزات",
        "COMMODITY": "کالا",
        "EQUITY": "سهام",
        "TRADFI": "TradFi",
        "CRYPTO": "کریپتو",
    }
    return f"{venue} • {labels.get(asset_class, asset_class)}"


def _chart_market_label(candidate: SignalCandidate) -> str:
    """Use ASCII on charts so rendering never depends on RTL shaping fonts."""
    asset_class = str(candidate.market.get("asset_class") or "CRYPTO").upper()
    venue = str(candidate.market.get("venue") or "BYBIT").upper()
    return f"{venue} • {asset_class}"


_TG_LOCK = threading.Lock()
_TG_LAST_SENT = 0.0
_TG_MIN_GAP = float(os.getenv("TELEGRAM_MIN_SEND_GAP", "0.9"))


def _tg_pace(min_gap: Optional[float] = None) -> None:
    """Telegram hard rate limits: ~1 msg/s per chat, ~20 msg/min per group.
    A discovery burst can emit many alerts at once, so serialize all sends."""
    global _TG_LAST_SENT
    with _TG_LOCK:
        gap = _TG_MIN_GAP if min_gap is None else min_gap
        wait = gap - (time.monotonic() - _TG_LAST_SENT)
        if wait > 0:
            time.sleep(wait)
        _TG_LAST_SENT = time.monotonic()


def _tg_post(url: str, *, data: dict, files: Optional[dict] = None, timeout: int = 15) -> Optional[dict]:
    """POST with 429-retry honoring retry_after (max 3 attempts)."""
    for attempt in range(3):
        try:
            # R99q15: the whole request — pacing included — holds this chat's
            # lock, so a parallel sender can never land between a package's
            # chart and its text («چارت میاد بعد پیامش چند پیام بعد»).
            with _chat_send_lock((data or {}).get("chat_id")):
                _tg_pace()
                with cost_span("network_fetch", lane="telegram",
                               operation=url.rsplit("/", 1)[-1]):
                    response = _http_session().post(
                        url, data=data, files=files, timeout=timeout)
        except Exception as exc:
            print(f"Telegram API error: {exc}")
            return None
        if response.ok:
            return response.json()
        if response.status_code == 429 and attempt < 2:
            record_cost_event(
                    "retry", lane="telegram", operation="http_429",
                    retries=1)
            retry_after = 5
            try:
                retry_after = int(response.json().get("parameters", {}).get("retry_after", 5))
            except Exception:
                pass
            print(f"Telegram 429 — retry in {retry_after + 1}s ({url.rsplit('/', 1)[-1]})")
            time.sleep(retry_after + 1)
            continue
        print(f"Telegram API {response.status_code}: {response.text[:240]}")
        return None
    return None


def _chunks(text: str, limit: int = 3900) -> List[str]:
    chunks: List[str] = []
    remaining = text.strip()
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        cut = remaining.rfind("\n\n", 0, limit)
        if cut < limit // 2:
            cut = remaining.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    return chunks


def _audit_send(kind: str, chat_id, mid) -> None:
    """Viva 2026-09-13: every accepted Telegram post is journaled (last 10) in
    bot_kv — delivery claims must be checkable from the DB, not argued."""
    if not mid:
        return
    try:
        import time as _t
        from database.bot_kv import get_json as _gk, set_json as _sk
        log = _gk("send_audit", []) or []
        log.append({"t": int(_t.time()), "k": str(kind), "c": str(chat_id or ""), "m": int(mid)})
        _sk("send_audit", log[-10:])
    except Exception:
        pass


def send_message(
    text: str,
    chat_id: Optional[str] = None,
    reply_to_message_id: Optional[int] = None,
    reply_markup: Optional[dict] = None,
) -> Optional[int]:
    """Send text; returns the first chunk's message_id (truthy) or None."""
    target = chat_id or CHAT_ID_ADMIN
    if not TOKEN or not target:
        print("Telegram message skipped: missing TELEGRAM_TOKEN or target chat id")
        return None
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    first_id: Optional[int] = None
    for chunk in _chunks(text):
        payload = {
            "chat_id": target,
            "text": chunk,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_to_message_id:
            payload["reply_to_message_id"] = int(reply_to_message_id)
            payload["allow_sending_without_reply"] = True
        if reply_markup:
            import json as _j
            payload["reply_markup"] = _j.dumps(reply_markup)
        result = _tg_post(url, data=payload, timeout=15)
        if result and first_id is None:
            first_id = int(result.get("result", {}).get("message_id") or 0) or None
    _audit_send("text", target, first_id)
    return first_id


class TelegramDeleteCount(int):
    """Backward-compatible count carrying the full Bot API receipt."""

    def __new__(cls, value: int, receipt: Optional[dict] = None):
        obj = int.__new__(cls, int(value or 0))
        obj.receipt = dict(receipt or {})
        return obj


class TelegramPurgeResult(dict):
    """Legacy three-counter mapping plus a structured cleanup receipt."""

    def __init__(self, *args, receipt: Optional[dict] = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.receipt = dict(receipt or {})


def _normalise_delete_ids(message_ids) -> list[int]:
    ids: list[int] = []
    for value in message_ids or ():
        try:
            mid = int(value or 0)
        except (TypeError, ValueError):
            continue
        if mid > 0 and mid not in ids:
            ids.append(mid)
    return ids


def _delete_error_status(error_code: int, description: str) -> str:
    text = str(description or "").lower()
    # Desired-state semantics: if Telegram says the message is already absent,
    # cleanup is complete even though the delete call itself returned 400.
    if int(error_code or 0) == 400 and any(token in text for token in (
            "message to delete not found", "message_id_invalid")):
        return "ALREADY_ABSENT"
    if int(error_code or 0) in {408, 409, 429} or int(error_code or 0) >= 500:
        return "FAILED_RETRYABLE"
    return "FAILED_TERMINAL"


def _delete_receipt(*, endpoint: str, chat_id: str, ids: list[int],
                    status: str, attempts: int = 0, error_code: int = 0,
                    description: str = "") -> dict:
    resolved = list(ids) if status in {"DELETED", "ACKNOWLEDGED", "ALREADY_ABSENT",
                                      "NOOP_RESOLVED"} else []
    retryable = list(ids) if status == "FAILED_RETRYABLE" else []
    terminal = list(ids) if status in {"FAILED_TERMINAL", "SKIPPED_INVALID"} else []
    return {
        "schema": "telegram-delete-v1",
        "operation": str(endpoint),
        "chat_id": str(chat_id or ""),
        "requested_ids": list(ids),
        "status": status,
        "ok": len(resolved) == len(ids),
        "resolved_ids": resolved,
        "retryable_ids": retryable,
        "terminal_failed_ids": terminal,
        "telegram_acknowledged": status in {"DELETED", "ACKNOWLEDGED"},
        # deleteMessages returns only True and may skip already-absent IDs; it
        # cannot prove which member was physically deleted. Desired-state ACK
        # is retained without fabricating per-message physical deletion facts.
        "individual_deletion_verified": status == "DELETED" and len(ids) == 1,
        "attempts": int(attempts or 0),
        "api_error_code": int(error_code or 0),
        "api_description": str(description or "")[:500],
    }


def _tg_delete_request(endpoint: str, chat_id: str, ids: list[int]) -> dict:
    """One Telegram deletion request with classified, retry-safe outcome."""
    chat = str(chat_id or "")
    ids = _normalise_delete_ids(ids)
    if not ids:
        return _delete_receipt(endpoint=endpoint, chat_id=chat, ids=[],
                               status="NOOP_RESOLVED")
    if not TOKEN or not chat:
        # Missing runtime configuration can be repaired; never release the DB
        # payload as though Telegram had acknowledged deletion.
        return _delete_receipt(
            endpoint=endpoint, chat_id=chat, ids=ids,
            status="FAILED_RETRYABLE", description="missing token or chat id")

    data = {"chat_id": chat}
    if endpoint == "deleteMessage":
        data["message_id"] = int(ids[0])
    else:
        data["message_ids"] = json.dumps(ids)
    url = f"https://api.telegram.org/bot{TOKEN}/{endpoint}"
    for attempt in range(1, 4):
        try:
            with _chat_send_lock(chat):
                _tg_pace()
                response = _http_session().post(url, data=data, timeout=15)
        except Exception as exc:
            return _delete_receipt(
                endpoint=endpoint, chat_id=chat, ids=ids,
                status="FAILED_RETRYABLE", attempts=attempt,
                description=f"transport error: {type(exc).__name__}: {exc}")
        try:
            body = response.json()
        except Exception:
            body = {}
        if response.ok and bool(body.get("ok")):
            return _delete_receipt(
                endpoint=endpoint, chat_id=chat, ids=ids,
                status="DELETED" if endpoint == "deleteMessage" else "ACKNOWLEDGED",
                attempts=attempt)

        error_code = int(body.get("error_code") or response.status_code or 0)
        description = str(body.get("description") or getattr(response, "text", "") or "")
        status = _delete_error_status(error_code, description)
        if status == "FAILED_RETRYABLE" and error_code == 429 and attempt < 3:
            try:
                retry_after = int((body.get("parameters") or {}).get("retry_after") or 5)
            except Exception:
                retry_after = 5
            time.sleep(max(1, retry_after + 1))
            continue
        return _delete_receipt(
            endpoint=endpoint, chat_id=chat, ids=ids, status=status,
            attempts=attempt, error_code=error_code, description=description)
    return _delete_receipt(endpoint=endpoint, chat_id=chat, ids=ids,
                           status="FAILED_RETRYABLE", attempts=3,
                           description="retry budget exhausted")


def _merge_delete_receipts(receipts: list[dict], *, chat_id: str,
                           requested_ids: list[int]) -> dict:
    resolved: list[int] = []
    retryable: list[int] = []
    terminal: list[int] = []
    items = []
    for receipt in receipts:
        resolved.extend(receipt.get("resolved_ids") or [])
        retryable.extend(receipt.get("retryable_ids") or [])
        terminal.extend(receipt.get("terminal_failed_ids") or [])
        for mid in receipt.get("requested_ids") or []:
            items.append({
                "message_id": int(mid),
                "status": str(receipt.get("status") or "UNKNOWN"),
                "api_error_code": int(receipt.get("api_error_code") or 0),
                "api_description": str(receipt.get("api_description") or "")[:240],
            })
    resolved = list(dict.fromkeys(int(x) for x in resolved))
    retryable = [int(x) for x in dict.fromkeys(retryable) if int(x) not in resolved]
    terminal = [int(x) for x in dict.fromkeys(terminal)
                if int(x) not in resolved and int(x) not in retryable]
    if len(resolved) == len(requested_ids):
        status = "ALL_RESOLVED"
    elif resolved:
        status = "PARTIAL"
    elif retryable:
        status = "FAILED_RETRYABLE"
    else:
        status = "FAILED_TERMINAL"
    return {
        "schema": "telegram-delete-v1",
        "operation": "deleteMessages",
        "chat_id": str(chat_id or ""),
        "requested_ids": list(requested_ids),
        "status": status,
        "ok": len(resolved) == len(requested_ids),
        "resolved_ids": resolved,
        "retryable_ids": retryable,
        "terminal_failed_ids": terminal,
        "telegram_acknowledged": any(bool(r.get("telegram_acknowledged")) for r in receipts),
        "individual_deletion_verified": all(
            bool(r.get("individual_deletion_verified"))
            or str(r.get("status")) in {"ALREADY_ABSENT", "NOOP_RESOLVED"}
            for r in receipts),
        "attempts": sum(int(r.get("attempts") or 0) for r in receipts),
        "items": items,
    }


def delete_message_outcome(chat_id: str, message_id: int) -> dict:
    ids = _normalise_delete_ids([message_id])
    if not ids:
        return _delete_receipt(endpoint="deleteMessage", chat_id=str(chat_id or ""),
                               ids=[], status="SKIPPED_INVALID",
                               description="invalid message id")
    return _tg_delete_request("deleteMessage", str(chat_id or ""), ids)


def delete_message(chat_id: str, message_id: int) -> bool:
    """Legacy bool wrapper; use :func:`delete_message_outcome` for auditing."""
    return bool(delete_message_outcome(chat_id, message_id).get("ok"))


def delete_messages_outcome(chat_id: str, message_ids) -> dict:
    """Delete a bounded package and retain per-ID outcome classes."""
    ids = _normalise_delete_ids(message_ids)
    chat = str(chat_id or "")
    if not ids:
        return _delete_receipt(endpoint="deleteMessages", chat_id=chat, ids=[],
                               status="NOOP_RESOLVED")
    receipts: list[dict] = []
    for start in range(0, len(ids), 100):
        chunk = ids[start:start + 100]
        if len(chunk) == 1:
            receipts.append(_tg_delete_request("deleteMessage", chat, chunk))
            continue
        batch = _tg_delete_request("deleteMessages", chat, chunk)
        # A malformed member or an older Bot API can reject the whole batch.
        # Only deterministic 400/404 is decomposed; transport/rate/permission
        # failures remain intact for a later retry rather than being multiplied.
        if (not batch.get("ok") and int(batch.get("api_error_code") or 0) in {400, 404}
                and str(batch.get("status")) != "ALREADY_ABSENT"):
            receipts.extend(_tg_delete_request("deleteMessage", chat, [mid])
                            for mid in chunk)
        else:
            receipts.append(batch)
    return _merge_delete_receipts(receipts, chat_id=chat, requested_ids=ids)


def delete_messages(chat_id: str, message_ids) -> int:
    """Backward-compatible resolved count carrying ``.receipt`` metadata."""
    receipt = delete_messages_outcome(chat_id, message_ids)
    return TelegramDeleteCount(len(receipt.get("resolved_ids") or []), receipt)


def _candidate_message_package(candidate: SignalCandidate) -> dict:
    """Collect only the unconfirmed package, grouped by destination chat."""
    md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
    try:
        chain = _setup_chain_get(candidate)
    except Exception:
        chain = {}

    education = [
        md.get("education_separator_message_id"),
        md.get("education_chart_message_id"),
        md.get("education_message_id"),
        chain.get("edu"),
    ]
    execution = [
        md.get("alerts_short_message_id"), md.get("approaching_message_id"),
        md.get("stage_a_message_id"), md.get("stage_a_chart_mid"),
        md.get("stage_b_text_mid"), md.get("stage_b_chart_mid"),
        md.get("pro_separator_message_id"),
    ]
    execution.extend(chain.get(key) for key in (
        "anchor_pro", "anchor_photo", "edu_short", "slot", "slot_photo",
        "upd", "approach", "approach_photo", "watch_a", "ready",
        "ready_photo", "pro",
    ))
    # Older rows stored boolean ``1`` instead of the separator receipt. Never
    # mistake that flag for Telegram message #1; new rows carry an explicit tag.
    if chain.get("pro_sep_is_message"):
        execution.append(chain.get("pro_sep"))
    journal = [
        chain.get("sig_watch_a"), chain.get("sig_watch_a_photo"),
        chain.get("sig_ready"), chain.get("sig_ready_photo"),
        chain.get("sig_approach"), chain.get("sig_approach_photo"),
    ]
    # Several deployments intentionally point two logical lanes at one channel.
    # Merge rather than using a dict literal (which silently overwrote one lane).
    package: Dict[str, List] = {}
    for chat, values in (
        (str(CHAT_ID_EDUCATION or CHAT_ID_ADMIN), education),
        (str(CHAT_ID_EXECUTION or CHAT_ID_ADMIN), execution),
        (str(CHAT_ID_VIVA_SIGNALS or ""), journal),
    ):
        if chat:
            package.setdefault(chat, []).extend(values)
    return package


def purge_unconfirmed_candidate_package(
    candidate: SignalCandidate, *, return_details: bool = False,
):
    """Retire known unconfirmed posts and preserve a verifiable API receipt.

    Candidate IDs/payload remain untouched here.  Only the later atomic closure
    transaction may make the row retention-eligible.
    """
    empty_receipt = {
        "schema": "telegram-purge-v1",
        "signal_id": str(getattr(candidate, "signal_id", "") or ""),
        "status": "NOOP_RESOLVED", "lanes": [], "attempted": 0,
        "resolved": 0, "retryable": 0, "terminal_failed": 0,
    }
    empty = TelegramPurgeResult(
        {"attempted": 0, "deleted": 0, "failed": 0}, receipt=empty_receipt)
    try:
        from database.candidate_store import candidate_status
        if candidate_status(str(candidate.signal_id)).upper() == "CONFIRMED":
            empty.receipt["status"] = "BLOCKED_CONFIRMED"
            return empty if return_details else 0
    except Exception as exc:
        receipt = dict(empty_receipt, status="BLOCKED_LIFECYCLE_UNKNOWN",
                       retryable=1, reason=f"{type(exc).__name__}: {exc}")
        blocked = TelegramPurgeResult(
            {"attempted": 0, "deleted": 0, "failed": 1}, receipt=receipt)
        return blocked if return_details else 0

    attempted = resolved = 0
    lane_receipts: list[dict] = []
    for chat, values in _candidate_message_package(candidate).items():
        ids = _normalise_delete_ids(values)
        if not ids:
            continue
        attempted += len(ids)
        done = delete_messages(chat, ids) if chat else TelegramDeleteCount(0)
        count = min(len(ids), max(0, int(done or 0)))
        receipt = getattr(done, "receipt", None)
        if not isinstance(receipt, dict) or not receipt:
            # Compatibility for tests/embedders monkeypatching the legacy int
            # API. Unknown remainder stays retryable, never terminal.
            receipt = {
                "schema": "telegram-delete-v1", "operation": "compatibility-wrapper",
                "chat_id": str(chat or ""), "requested_ids": list(ids),
                "status": "ALL_RESOLVED" if count == len(ids) else "PARTIAL",
                "ok": count == len(ids), "resolved_ids": list(ids[:count]),
                "retryable_ids": list(ids[count:]), "terminal_failed_ids": [],
                "telegram_acknowledged": count > 0,
                "individual_deletion_verified": False,
            }
        lane_receipts.append(receipt)
        resolved += len(receipt.get("resolved_ids") or [])

    retryable = sum(len(r.get("retryable_ids") or []) for r in lane_receipts)
    terminal_failed = sum(len(r.get("terminal_failed_ids") or []) for r in lane_receipts)
    failed = max(0, attempted - resolved)
    package_receipt = {
        "schema": "telegram-purge-v1",
        "signal_id": str(candidate.signal_id),
        "status": ("VERIFIED_ABSENT" if failed == 0
                   else "PARTIAL" if resolved else
                   "FAILED_RETRYABLE" if retryable else "FAILED_TERMINAL"),
        "attempted": attempted,
        "resolved": resolved,
        "retryable": retryable,
        "terminal_failed": terminal_failed,
        "lanes": lane_receipts,
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    # Attempt receipts aid diagnosis but are deliberately separate from the
    # final closure key written atomically with telegram_purged_at.
    attempt_persisted = False
    try:
        from database.bot_kv import set_json
        attempt_persisted = bool(set_json(
            f"telegram_delete_attempt:{candidate.signal_id}", package_receipt))
    except Exception:
        attempt_persisted = False
    package_receipt["attempt_receipt_persisted"] = attempt_persisted
    result = TelegramPurgeResult(
        {"attempted": attempted, "deleted": resolved, "failed": failed},
        receipt=package_receipt)
    return result if return_details else resolved


def purge_stale_unconfirmed_posts(limit: int = 100) -> dict:
    """Bounded cleanup: closure receipt first, relational purge mark second."""
    from database.candidate_store import (
        get_telegram_cleanup_candidates, mark_candidate_telegram_purged,
    )
    active_h = max(1, int(os.getenv("UNCONFIRMED_TELEGRAM_RETENTION_HOURS", "24") or 24))
    grace_h = max(0, int(os.getenv("RESOLVED_TELEGRAM_GRACE_HOURS", "1") or 1))
    rows = get_telegram_cleanup_candidates(active_h, grace_h, limit=limit)
    out = {"candidates": 0, "messages": 0, "retry": 0, "timed_out": 0}
    for candidate in rows:
        result = purge_unconfirmed_candidate_package(candidate, return_details=True)
        out["messages"] += int(result.get("deleted") or 0)
        timed_out = False
        try:
            made = datetime.fromisoformat(
                str(candidate.created_at or "").replace("Z", "+00:00"))
            if made.tzinfo is None:
                made = made.replace(tzinfo=timezone.utc)
            timed_out = (
                datetime.now(timezone.utc) - made.astimezone(timezone.utc)
            ).total_seconds() >= 48 * 3600
        except Exception:
            timed_out = False

        receipt = dict(getattr(result, "receipt", {}) or {})
        verified = (int(result.get("failed") or 0) == 0
                    and str(receipt.get("status") or "") == "VERIFIED_ABSENT")
        if verified or timed_out:
            receipt["closure_status"] = (
                "VERIFIED_ABSENT" if verified else "TELEGRAM_48H_TIMEOUT")
            receipt["closed_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            if mark_candidate_telegram_purged(
                    str(candidate.signal_id), receipt=receipt):
                out["candidates"] += 1
                if timed_out and not verified:
                    out["timed_out"] += 1
                # Auxiliary app mirrors may be released only after closure was
                # durably committed with the SQL mark.
                try:
                    from database.bot_kv import delete_keys, set_json
                    sid = str(candidate.signal_id)
                    delete_keys([
                        f"app_chart|{sid}", f"app_msg|{sid}|compact",
                        f"app_msg|{sid}|update", f"app_msg|{sid}|approach",
                    ])
                    set_json(f"setup_chain|{_public_code(candidate)}", {
                        "telegram_purged_at": receipt["closed_at"]
                    })
                except Exception:
                    pass
            else:
                out["retry"] += 1
        else:
            out["retry"] += 1
    return out


def purge_candidate_alert_posts(candidate: SignalCandidate) -> int:
    """Delete only this candidate's alert-channel package, never Pro/results."""
    target = CHAT_ID_EDUCATION or CHAT_ID_ADMIN
    deleted = 0
    for key in ("education_separator_message_id", "education_chart_message_id",
                "education_message_id"):
        mid = candidate.metadata.get(key)
        if mid and delete_message(target, int(mid)):
            deleted += 1
    candidate.metadata["alert_posts_purged"] = True
    try:
        from database.candidate_store import update_candidate
        update_candidate(candidate)
    except Exception:
        pass
    return deleted


def purge_pro_watch_post(candidate: SignalCandidate) -> bool:
    """Remove this unconfirmed main-channel watch package, never Confirmed/TP."""
    try:
        chain = _setup_chain_get(candidate)
    except Exception:
        chain = {}
    ids = [candidate.metadata.get("approaching_message_id"),
           candidate.metadata.get("stage_a_message_id"),
           candidate.metadata.get("stage_a_chart_mid"),
           candidate.metadata.get("stage_b_text_mid"),
           candidate.metadata.get("stage_b_chart_mid"),
           candidate.metadata.get("pro_separator_message_id")]
    ids.extend(chain.get(key) for key in (
        "anchor_pro", "anchor_photo", "edu_short", "slot", "slot_photo",
        "upd", "approach", "approach_photo", "watch_a", "ready",
        "ready_photo", "pro",
    ))
    if chain.get("pro_sep_is_message"):
        ids.append(chain.get("pro_sep"))
    removed = delete_messages(CHAT_ID_EXECUTION or CHAT_ID_ADMIN, ids)
    if removed:
        candidate.metadata["pro_watch_post_purged"] = True
        try:
            from database.candidate_store import update_candidate
            update_candidate(candidate)
        except Exception:
            pass
    return bool(removed)


def purge_resolved_alert_posts(limit: int = 400) -> int:
    """Remove only resolved/duplicate educational posts from the alert channel.
    Confirmed execution and result channels are never touched."""
    from database.candidate_store import get_resolved_candidates, update_candidate
    target = CHAT_ID_EDUCATION or CHAT_ID_ADMIN
    deleted = 0
    for candidate in get_resolved_candidates(limit):
        if candidate.metadata.get("alert_posts_purged"):
            continue
        deleted += purge_candidate_alert_posts(candidate)
    return deleted


def _style_disp(candidate) -> str:
    """GRAND is the 1D tier of Viva's ladder — channels read it as SWING."""
    st = str(getattr(candidate, "style", "") or "").upper()
    return "SWING" if st == "GRAND" else st


def send_signal_separator(chat_id: Optional[str] = None) -> int:
    """Separate packages and return its receipt so retention can remove it."""
    return int(send_message(f"<b>{_e(SIGNAL_SEPARATOR)}</b>", chat_id) or 0)


def send_verdict_reply(candidate: SignalCandidate, ok: Optional[bool], note_fa: str) -> bool:
    """Reply ✅/❌/⚪ to the original alert message so the loop visibly closes
    within a few candles of every alert (Viva's confirmation-feedback rule)."""
    if not _publication_score_gate(candidate, "verdict"):
        return False
    if candidate.status in {"CANCELLED", "EXPIRED", "SUPERSEDED", "VERDICT_NO", "VERDICT_TIMEOUT"}:
        return False
    # r61.1 (his «دیگه آپدیت احمقانه بعدیش چیه»): the ✅ verdict IS the
    # confirm message — posting a «تأیید شد» update 28s later is a duplicate.
    if ok is True and (getattr(candidate, "confirmed_at", "")
                       or (candidate.metadata or {}).get("confirmation_message_sent")):
        return False
    md = candidate.metadata or {}
    mid = md.get("education_message_id") or md.get("approaching_message_id")
    target = CHAT_ID_EDUCATION or CHAT_ID_ADMIN
    if not mid:
        mid = md.get("approaching_message_id")
        target = CHAT_ID_EXECUTION or CHAT_ID_ADMIN
    head = {True: "✅ <b>تأیید شد</b>", False: "❌ <b>تأیید نشد</b>", None: "⚪ <b>بدون تأیید</b>"}[ok]
    # Viva 2026-09-11: verdicts never pile up as extra posts — they replace the
    # chain's single UPDATE slot in the alerts channel (linked to the detail).
    try:
        if send_setup_update(candidate, note_fa=note_fa, state_fa=head):
            return True
    except Exception as exc:
        print(f"verdict slot warning {candidate.signal_id}: {exc}")
    text = (
        f"{head}\n"
        f"🪙 {_e(candidate.symbol)} • {_e(candidate.strategy_fa)}\n"
        f"{_e(note_fa)}\n"
        f"🆔 <code>{_e(_public_code(candidate))}</code>"
    )
    return bool(send_message(text, target, reply_to_message_id=mid))


def _balance_html_tags(text: str) -> str:
    """Drop/close any HTML tag a boundary cut orphaned, so both the trimmed
    head AND each continuation chunk stay valid Telegram HTML."""
    import re as _re
    for tag in ("b", "i", "code", "a"):
        opens = len(_re.findall(rf"<{tag}[ >]", text))
        closes = len(_re.findall(rf"</{tag}>", text))
        while opens > closes:
            at = text.rfind(f"<{tag}")
            if at < 0:
                break
            end = text.find(">", at)
            if end < 0:
                text = text[:at]
                break
            text = text[:at] + text[end + 1:]
            opens -= 1
        while closes > opens:
            at = text.rfind(f"</{tag}>")
            if at < 0:
                break
            text = text[:at] + text[at + len(f"</{tag}>"):]
            closes -= 1
    return text.rstrip()


def _split_caption(caption: str, limit: int = 1000) -> Tuple[str, List[str]]:
    """N1 (audit 09-15): _fit_caption used to cut on a line boundary and
    promise a continuation that was NEVER sent, so the promise itself was a
    half-message. Returns (head, tails): head carries the footer when tails
    exist, and send_photo posts the tail as the NEXT plain message right
    behind — NO reply quote (Viva 2026-09-15: «اصلا دوست ندارم یک پیام بشه
    ۲ پیام و بهم ریپلای بشه … ادامش پشتش میاد بدون ریپلای اوکیه»)."""
    footer = "\n📎 ادامهٔ پیام دقیقاً زیرِ همین پیام می‌آید"
    text = (caption or "").strip()
    if len(text) <= limit:
        return text, []
    head_limit = max(120, limit - len(footer))
    cut = text.rfind("\n", 0, head_limit)
    if cut < head_limit // 2:
        cut = text.rfind(" ", 0, head_limit)
    if cut < head_limit // 2:
        cut = head_limit
    head = _balance_html_tags(text[:cut].rstrip()) + footer
    tail = text[cut:].strip()
    return head, ([_balance_html_tags(tail)] if tail else [])


def _fit_caption(caption: str, limit: int = 1000) -> str:
    """Viva 2026-09-14 «پیام نصفه ول کردی»: a photo caption must NEVER be cut
    mid-sentence. Builders are expected to fit; this is the safety net that
    trims on a line boundary and closes/ drops any HTML tag the cut orphans.
    Trim-only (edit paths); send_photo uses _split_caption and DELIVERS the
    continuation instead of only promising it."""
    head, _tails = _split_caption(caption, limit)
    return head


def edit_photo_caption(message_id: int, chat_id: str, caption: str,
                       reply_markup: Optional[dict] = None) -> bool:
    """Caption-only edit of a photo message (no image re-upload)."""
    if not TOKEN or not chat_id or not message_id:
        return False
    payload = {"chat_id": str(chat_id), "message_id": int(message_id),
               "caption": _fit_caption(caption), "parse_mode": "HTML"}
    if reply_markup:
        import json as _j
        payload["reply_markup"] = _j.dumps(reply_markup)
    res = _tg_post(
        f"https://api.telegram.org/bot{TOKEN}/editMessageCaption",
        data=payload, timeout=15)
    return bool(res and res.get("ok"))


def _edit_reply_markup(chat_id: str, message_id: int, reply_markup: dict) -> bool:
    """Swap the button row under an existing message (no content edit) — the
    mechanism that wires main↔win-rate links once BOTH posts exist, per Viva's
    «لینک بشن به هم دیگه» law."""
    if not TOKEN or not chat_id or not message_id:
        return False
    try:
        import json as _j
        r = _http_session().post(
            f"https://api.telegram.org/bot{TOKEN}/editMessageReplyMarkup",
            json={"chat_id": str(chat_id), "message_id": int(message_id),
                  "reply_markup": _j.dumps(reply_markup)}, timeout=12)
        return bool(r.ok and (r.json() or {}).get("ok"))
    except Exception:
        return False


def attach_results_link(message_id: int, results_mid: int) -> bool:
    """Point the main-channel event message AT its win-rate mirror copy."""
    if not message_id or not results_mid:
        return False
    link = _telegram_message_link(CHAT_ID_RESULTS or CHAT_ID_ADMIN, int(results_mid))
    if not link:
        return False
    return _edit_reply_markup(str(CHAT_ID_EXECUTION or CHAT_ID_ADMIN), int(message_id),
                              {"inline_keyboard": [[{"text": "🔗 ثبت در کانال نتایج",
                                                      "url": link}]]})


_LAST_PHOTO_FILE: Dict[int, str] = {}   # photo message_id → telegram file_id
_LAST_PHOTO_FILE_LOCK = threading.Lock()
_LAST_PHOTO_FILE_MAX = 4096


def _remember_photo_file(message_id: int, file_id: str) -> None:
    """Keep Telegram reuse receipts bounded across a long-lived deployment."""
    if not message_id or not file_id:
        return
    with _LAST_PHOTO_FILE_LOCK:
        _LAST_PHOTO_FILE[int(message_id)] = str(file_id)
        overflow = len(_LAST_PHOTO_FILE) - _LAST_PHOTO_FILE_MAX
        for old in list(_LAST_PHOTO_FILE)[:max(0, overflow)]:
            _LAST_PHOTO_FILE.pop(old, None)



def _stage_record(signal_id: str, stage: str) -> dict:
    try:
        from bot.stage_artifacts import get_artifact
        return dict(get_artifact(signal_id, stage) or {})
    except Exception:
        return {}


def _stage_publication_price(candidate_or_sid, stage: str) -> tuple[float, bool]:
    """Return ``(price, artifact_exists)`` from one immutable stage receipt.

    Once a chart artifact exists, its youngest closed-candle price is the sole
    caption price owner.  A legacy receipt without that additive field fails
    visibly as unknown; it must not fall through to an unrelated send-time
    ticker and recreate the chart/caption mismatch.
    """
    sid = (str(candidate_or_sid.signal_id)
           if hasattr(candidate_or_sid, "signal_id") else str(candidate_or_sid or ""))
    record = _stage_record(sid, stage)
    if not record:
        return 0.0, False
    snapshot = record.get("publication_snapshot")
    try:
        value = float((snapshot or {}).get("live_price")
                      or record.get("frame_last_close") or 0.0)
        return (value if value > 0 else 0.0), True
    except Exception:
        return 0.0, True


def _stage_file_id(signal_id: str, stage: str,
                   event: Optional[dict] = None) -> str:
    """Return a stage file only when its atomic receipt matches the event.

    Results/final mirrors run after the owner upload and normally reuse the
    Telegram ``file_id`` without rendering.  That fast path must still reject
    a replay whose durable price, event clock, or source differs from the
    artifact receipt; otherwise the new ledger text could accompany an older
    chart even though the image itself is immutable.
    """
    record = _stage_record(signal_id, stage)
    try:
        from bot.stage_artifacts import is_cross_stage_artifact
        if is_cross_stage_artifact(record):
            print(f"Cross-stage artifact blocked {signal_id}/{stage}")
            return ""
        if event is not None:
            receipt = dict(record.get("publication_snapshot") or {})
            price = float((event or {}).get("live_price") or 0.0)
            stored_price = float(receipt.get("live_price") or 0.0)
            observed = pd.Timestamp(str((event or {}).get("event_at") or ""))
            stored_at = pd.Timestamp(str(receipt.get("observed_at") or ""))
            observed = (observed.tz_localize("UTC") if observed.tzinfo is None
                        else observed.tz_convert("UTC"))
            stored_at = (stored_at.tz_localize("UTC") if stored_at.tzinfo is None
                         else stored_at.tz_convert("UTC"))
            source = str((event or {}).get("price_source") or "")
            stored_source = str(receipt.get("source") or "")
            if (not str(receipt.get("schema") or "").startswith("ATOMIC_EVENT_QUOTE")
                    or price <= 0 or stored_price <= 0
                    or not math.isclose(price, stored_price, rel_tol=1e-10,
                                        abs_tol=1e-12)
                    or observed != stored_at
                    or (source and stored_source and source != stored_source)):
                print(f"Atomic stage receipt mismatch blocked {signal_id}/{stage}")
                return ""
    except Exception:
        return ""
    return str(record.get("file_id") or "")


def _stage_delivered(signal_id: str, stage: str, role: str, chat_id: str) -> bool:
    try:
        from bot.stage_artifacts import get_delivery
        return bool(get_delivery(str(signal_id or ""), stage, role,
                                 str(chat_id or "")))
    except Exception:
        return False


def _stage_evidence(candidate, stage: str) -> dict:
    """Material identity of the setup state that owns a lifecycle image."""
    md = dict(getattr(candidate, "metadata", {}) or {})
    ladder = dict(md.get("target_ladder") or {})
    return {
        "stage": str(stage or "").lower(),
        "signal_id": str(getattr(candidate, "signal_id", "") or ""),
        "setup": str(getattr(candidate, "setup_code", "") or ""),
        "trigger_tf": str(getattr(candidate, "trigger_timeframe", "") or "").lower(),
        "view_tf": str(md.get("chart_view_tf") or getattr(candidate, "trigger_timeframe", "") or "").lower(),
        "direction": str(getattr(candidate, "direction", "") or "").upper(),
        "entry": float(getattr(candidate, "planned_entry", 0) or 0),
        "sl": float(getattr(candidate, "sl", 0) or 0),
        "tp1": float(getattr(candidate, "tp1", 0) or 0),
        "tp2": float(getattr(candidate, "tp2", 0) or 0),
        "signal_candle_ts": str(md.get("signal_candle_ts") or md.get("source_candle_ts") or ""),
        "confirm_bar": str(md.get("fast_break_bar") or md.get("tohom_confirm_bar")
                           or md.get("confirm_bar") or getattr(candidate, "confirmed_at", "") or ""),
        "confirmed_snapshot": md.get("confirmed_snapshot") or {},
        "patterns": md.get("render_patterns") or [],
        "upper": md.get("viva_upper_points") or [],
        "lower": md.get("viva_lower_points") or [],
        "breakout_line": md.get("viva_breakout_line"),
        "targets": list(ladder.get("targets") or []),
        "weights": list(ladder.get("weights") or []),
        "hit_index": int(md.get("hit_index") or ladder.get("hit_index") or 0),
        "trailing_sl": float(md.get("current_trailing_sl") or 0),
        "target_event": str(md.get("target_event") or ""),
        # One atomic quote owns lifecycle candle, price tags, ledger and clock.
        # These fields make a retry with another price/time a hard artifact
        # conflict instead of a visually plausible split-brain chart.
        "chart_snapshot_schema": str(md.get("chart_snapshot_schema") or ""),
        "chart_snapshot_price": float(md.get("chart_snapshot_price") or 0),
        "chart_snapshot_at": str(md.get("chart_snapshot_at") or ""),
        "chart_snapshot_source": str(md.get("chart_snapshot_source") or ""),
    }


_SETUP_STAGE_MIN_VALID_CANDLES = int(
    str(os.getenv("VIVA_SETUP_STAGE_MIN_VALID_CANDLES", "") or "").strip() or 90)


def _stage_frame_quality(candidate, frame) -> tuple[bool, str, int, int]:
    """Fail closed before reserving a visibly unusable lifecycle artifact.

    Current detector rows declare immutable-frame/pattern evidence.  They must
    provide enough real OHLC context to draw that evidence; three surviving
    candles (the LTC B969 incident) may never be frozen merely because the PNG
    encoder can technically paint them.  Pre-contract legacy/test rows remain
    readable and are not silently reinterpreted by this new boundary.
    """
    md = (getattr(candidate, "metadata", None)
          if isinstance(getattr(candidate, "metadata", None), dict) else {})
    try:
        pattern_frame_bars = int(md.get("pattern_frame_bars") or 0)
    except (TypeError, ValueError):
        pattern_frame_bars = 0
    current_contract = bool(
        str(md.get("publication_freshness_contract") or "").upper()
        == "IMMUTABLE_FRAME_V1"
        or md.get("principal_geometry_locked")
        or pattern_frame_bars > 0
    )
    minimum = max(40, int(_SETUP_STAGE_MIN_VALID_CANDLES or 90))
    if not current_contract:
        try:
            return True, "", int(len(frame)), minimum
        except Exception:
            return True, "", 0, minimum
    if frame is None or getattr(frame, "empty", True):
        return False, "SETUP_FRAME_EMPTY", 0, minimum
    try:
        work = frame.copy()
        required = ("open", "high", "low", "close")
        if any(column not in work.columns for column in required):
            return False, "SETUP_FRAME_OHLC_MISSING", 0, minimum
        numeric = {column: pd.to_numeric(work[column], errors="coerce")
                   for column in required}
        valid = np.ones(len(work), dtype=bool)
        for column in required:
            valid &= np.isfinite(numeric[column].to_numpy(dtype=float))
            valid &= numeric[column].to_numpy(dtype=float) > 0
        valid &= numeric["high"].to_numpy(dtype=float) >= np.maximum(
            numeric["open"].to_numpy(dtype=float),
            numeric["close"].to_numpy(dtype=float))
        valid &= numeric["low"].to_numpy(dtype=float) <= np.minimum(
            numeric["open"].to_numpy(dtype=float),
            numeric["close"].to_numpy(dtype=float))
        work = work.loc[valid].copy()
        if work.empty:
            return False, "SETUP_FRAME_NO_VALID_OHLC", 0, minimum
        median_close = float(pd.to_numeric(
            work["close"], errors="coerce").median() or 0.0)
        if median_close > 0:
            work = work.loc[pd.to_numeric(
                work["close"], errors="coerce") > 0.02 * median_close].copy()
        # Match the renderer's leading-island clip so the admission count is the
        # number of candles the user will actually see, not dead sparse history.
        if "timestamp" in work.columns and len(work) > 20:
            stamps = pd.to_datetime(work["timestamp"], errors="coerce")
            gaps = stamps.diff().dt.total_seconds()
            median_gap = float(gaps.median() or 0.0)
            if median_gap > 0:
                bad = (gaps > 2.5 * median_gap).to_numpy()
                bad[0] = False
                if bool(bad.any()):
                    first = int(np.argmax(bad))
                    if 0 < first < max(4, len(work) // 3):
                        work = work.iloc[first:].copy()
        count = int(len(work))
        if count < minimum:
            return False, "SETUP_FRAME_INSUFFICIENT_CONTEXT", count, minimum
        return True, "", count, minimum
    except Exception:
        return False, "SETUP_FRAME_QUALITY_ERROR", 0, minimum


def _stage_chart(candidate, stage: str, frame, *, confirmed: bool = False,
                 preconfirm_tool: bool = False,
                 live_snapshot: bool = False) -> tuple:
    """Render the live tape once for this stage, then reuse its frozen artifact.

    The caller supplies the market frame available at first publication.  Do
    not trim it back to the signal/confirmation event clock: publication can
    be delayed by an outage, and each new lifecycle stage must show the market
    that actually exists when that stage first goes out.  ``render_once`` owns
    the retry boundary and freezes that exact frame for all later destinations.
    """
    try:
        from bot.stage_artifacts import closed_stage_frame, render_once
        _tf = str((candidate.metadata or {}).get("chart_view_tf")
                  or getattr(candidate, "trigger_timeframe", "") or "").lower()
        # A declared execution ladder may not produce an immutable artifact
        # unless the exact canonical 60/20/20 plan is materializable.  Legacy
        # test/manual candidates with no declared ladder remain compatible; real
        # READY/confirmed candidates always carry one.
        _declared_plan = bool(((candidate.metadata or {}).get("target_ladder")
                              or (candidate.metadata or {}).get("confirmed_snapshot")))
        if (confirmed or preconfirm_tool) and _declared_plan:
            _targets, _weights = _render_ladder_plan(candidate)
            _is_sm = bool((candidate.metadata or {}).get("smart_money_aggregate"))
            _weights_ok = (
                (len(_weights) == 3 and all(float(w) > 0 for w in _weights)
                 and abs(sum(float(w) for w in _weights) - 100.0) <= 1e-6)
                if _is_sm
                else (len(_weights) == 3 and all(abs(float(a) - float(b)) <= 1e-9
                                                 for a, b in zip(_weights, (60.0, 20.0, 20.0))))
            )
            if len(_targets) != 3 or not _weights_ok:
                raise ValueError("immutable chart requires canonical 3-target 60/20/20 plan")
        # Closed analytical stages drop the mutable venue bucket.  A ticker
        # break-watch is different: the event *is* that live snapshot.  Its
        # caller freezes a copy with the observed ticker price and asks us to
        # persist that exact one-off frame; render_once then makes retries
        # immutable just like every closed stage.
        _closed = frame.copy(deep=True) if live_snapshot else closed_stage_frame(frame, _tf)
        _frame_ok, _frame_reason, _frame_count, _frame_min = \
            _stage_frame_quality(candidate, _closed)
        if not _frame_ok:
            try:
                candidate.metadata["chart_quality_block_reason"] = _frame_reason
                candidate.metadata["chart_quality_valid_candles"] = int(_frame_count)
                candidate.metadata["chart_quality_min_candles"] = int(_frame_min)
            except Exception:
                pass
            raise ValueError(
                f"{_frame_reason}: {_frame_count} valid candles < {_frame_min}")
        _publication_snapshot = None
        _frame_policy = "CLOSED_ONLY_PERSISTED_V1"
        if live_snapshot:
            _md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
            _snapshot_price = float(_md.get("chart_snapshot_price") or 0.0)
            _snapshot_at = str(_md.get("chart_snapshot_at") or "")
            if _snapshot_price <= 0 or not _snapshot_at:
                raise ValueError("live stage requires an atomic quote price and timestamp")
            _publication_snapshot = {
                "schema": str(_md.get("chart_snapshot_schema")
                              or "ATOMIC_EVENT_QUOTE_V2"),
                "live_price": _snapshot_price,
                "observed_at": _snapshot_at,
                "source": str(_md.get("chart_snapshot_source")
                              or "VENUE_EVENT_QUOTE"),
            }
            _frame_policy = "ATOMIC_EVENT_QUOTE_PERSISTED_V2"
        return render_once(
            str(candidate.signal_id), stage, _closed,
            lambda frozen: generate_chart(frozen, candidate, confirmed=confirmed,
                                          preconfirm_tool=preconfirm_tool,
                                          immutable_frame=True),
            chart_tf=_tf,
            evidence=_stage_evidence(candidate, stage),
            publication_snapshot=_publication_snapshot,
            frame_policy=_frame_policy,
        )[:2]
    except Exception as exc:
        print(f"Stage artifact render blocked {getattr(candidate, 'signal_id', '?')}/{stage}: {exc}")
        return None, ""


def _bind_stage_photo(candidate_or_sid, stage: str, photo_mid: int,
                      chat_id: str = "") -> str:
    """Persist the Telegram file id captured by the first successful upload."""
    try:
        sid = (str(candidate_or_sid.signal_id) if hasattr(candidate_or_sid, "signal_id")
               else str(candidate_or_sid or ""))
        fid = str(_LAST_PHOTO_FILE.get(int(photo_mid or 0)) or "")
        if fid:
            from bot.stage_artifacts import bind_file_id
            bind_file_id(sid, stage, fid, message_id=int(photo_mid or 0),
                         chat_id=str(chat_id or ""))
        return fid
    except Exception as exc:
        print(f"Stage artifact file-id bind failed ({stage}): {exc}")
        return ""


def send_photo(
    image: bytes,
    caption: str,
    chat_id: Optional[str] = None,
    reply_to_message_id: Optional[int] = None,
    reply_markup: Optional[dict] = None,
    caption_limit: int = 1000,
) -> Optional[int]:
    target = chat_id or CHAT_ID_ADMIN
    if not TOKEN or not target or not image:
        return None
    # N1 (audit 09-15): the caption is split, not silently truncated — the
    # overflow really is delivered as reply-linked continuation messages
    # below, so «📎 ادامه در پیام لینک‌شده» is finally a true statement.
    # Viva 2026-09-16: callers that must stay ONE message (the compact
    # anchor) pass caption_limit=1024 — Telegram's hard photo-caption cap —
    # so no stray «ادامه» message can ever detach from the anchor again.
    _head, _tails = _split_caption(caption, caption_limit)
    payload = {"chat_id": target, "caption": _head, "parse_mode": "HTML"}
    if reply_to_message_id:
        payload["reply_to_message_id"] = int(reply_to_message_id)
        payload["allow_sending_without_reply"] = True
    if reply_markup:
        import json
        payload["reply_markup"] = json.dumps(reply_markup)
    result = _tg_post(
        f"https://api.telegram.org/bot{TOKEN}/sendPhoto",
        data=payload,
        files={"photo": ("viva-chart.png", image, "image/png")},
        timeout=35,
    )
    if not result:
        return None
    mid = int(result.get("result", {}).get("message_id") or 0) or None
    # Round-19 (Viva 09-23: «از همون چارت‌های ساخته‌شده برای ربات تلگرام
    # استفاده کن، نمی‌خوام با ساخت چارت دوباره مصرف ریلوی بالا بره»): keep the
    # Telegram file_id so the mobile app serves the SAME image from Telegram's
    # CDN instead of re-rendering anything.
    try:
        _photos = (result.get("result", {}) or {}).get("photo") or []
        if mid and _photos:
            _remember_photo_file(mid, str(_photos[-1].get("file_id") or ""))
    except Exception:
        pass
    _audit_send("photo", target, mid)
    if mid and _tails:
        # Viva 2026-09-15: the continuation comes RIGHT BEHIND as a plain
        # message — never reply-quoted («بهم ریپلای نشه»).
        try:
            send_message(_tails[0], target)
        except Exception as _tail_exc:
            print(f"caption continuation failed: {_tail_exc}")
    return mid


def _least_squares_pair(xs, ys):
    """Numerical compatibility helper kept outside the renderer entry point."""
    return np.polyfit(xs, ys, 1)


def _pivot_line_fit(ax, frame, xs, ys):
    """Phase-3 (Viva 09-23 final ruling): on a LOG price axis whose visible
    span exceeds ~3%, pivot lines are fitted in LOG10 space — percentage-honest
    and visually straight ON the log chart (a linear fit drawn on log floats
    off the pivots on long horizons). Short-span/linear charts keep the classic
    linear fit (there log ≡ linear — the renderer's own scale guard)."""
    try:
        _pmin = float(frame["low"].min())
        _pmax = float(frame["high"].max())
        _span = _pmax / max(_pmin, 1e-12) - 1.0
        if str(getattr(ax, "get_yscale", lambda: "linear")()) == "log" and _span > 0.03:
            a, b = np.polyfit(np.asarray(xs, float), np.log10(np.asarray(ys, float)), 1)
            return "log", float(a), float(b)
    except Exception:
        pass
    a, b = np.polyfit(np.asarray(xs), np.asarray(ys), 1)
    return "lin", float(a), float(b)


# r52/r53 — HIS dictated CryptoCove candle counts, the single source of
# truth for the render window AND every monitor/update chart fetch:
# 4h/8h→140-200 (170), 12h/1d→170-250 (210), 3d→250-350 (300), 1w→170-250 (210).
# R64 (his 10-02 dictation «۲۵۰ تا ۳۵۰ کندل بسته به تایم‌فریم … هم اسپات هم
# پرپچوال، حتی روزانه»): the map now lives in analysis.candle_counts — the
# SAME numbers the engine fits on, so the chart shows exactly the candles the
# trade geometry was built from.
from analysis.candle_counts import CANDLE_COUNTS as _R64_CANDLE_COUNTS
try:      # R65 picture density (render-only map)
    from analysis.candle_counts import RENDER_COUNTS as _R65_RENDER_COUNTS
except Exception:  # pragma: no cover - defensive
    _R65_RENDER_COUNTS = dict(_R64_CANDLE_COUNTS)
# R65 PICTURE DENSITY: the chart window is the render map (190–210 on the
# intraday frames, dictated counts above), while detection keeps hunting
# on the deeper tape (analysis.candle_counts.candle_count).
_CHART_CANDLE_COUNTS = dict(_R65_RENDER_COUNTS)


def _chart_fetch_size(tf: str) -> int:
    """Bars to FETCH so a chart of `tf` can actually render its dictated
    count (monitor/update paths used a blind 180 — 1w/3d spot chains then
    rendered a decade of needle candles instead of the CryptoCove density).

    R65: the chart window may be SHORTER than the detection window (the render
    map: 190–210 intraday vs 250–350 for detection), but the FETCH depth must
    always satisfy BOTH — the same tape feeds the engine, and a 210-bar fetch
    would starve a 300-bar fit. Fetch deep, draw the density.
    """
    k = str(tf or "").lower()
    try:
        from analysis.candle_counts import candle_count as _cc65
        return int(max(_CHART_CANDLE_COUNTS.get(k, 300), _cc65(k, 300)))
    except Exception:
        return int(_CHART_CANDLE_COUNTS.get(k, 300))


def _log_axis_decorate(ax) -> None:
    """r52 (Viva 09-28, FIL/ADA/WLD/SUI axes): EVERY set_yscale('log') must
    re-arm the FULL plain-price kit in one place —
      * LogLocator(subs='all') so a sub-decade view (SUI 0.67->1.30) still
        prints 0.7/0.8/0.9/1 instead of a lonely 1.0 with naked minor dashes;
      * the plain-decimal FuncFormatter (no 10^0, no 2.8x10^-1);
      * NullFormatter on minors (no scientific snippets)."""
    try:
        import matplotlib.ticker as _mt52
        _lo52, _hi52 = ax.get_ylim()
        _dec52 = (math.log10(_hi52) - math.log10(_lo52)
                  if (_lo52 > 0 and _hi52 > 0) else 99.0)
        # R99q (his 10-15 law: «محور قیمت‌ها خالیه باید قیمت‌ها دقیق نوشته
        # بشه») — ONE shared tick kit (viva_geometry.nice_price_ticks): round
        # steps, 10-18 labels, precision from the step (BTC → 0 decimals,
        # sub-dollar coins → 3-4). FixedLocator = identical on every mpl.
        from analysis.viva_geometry import nice_price_ticks as _npt99
        _tk99, _dp99 = _npt99(_lo52, _hi52)
        if len(_tk99) >= 6:
            ax.yaxis.set_major_locator(_mt52.FixedLocator(_tk99))
            _f99 = "{:,.%df}" % _dp99
            ax.yaxis.set_major_formatter(
                FuncFormatter(lambda _v, _p=None, _f=_f99: _f.format(_v)))
        else:
            ax.yaxis.set_major_locator(
                _mt52.LogLocator(base=10.0, subs=(1.0, 2.0, 2.5, 5.0),
                                 numticks=24))
            ax.yaxis.set_major_formatter(FuncFormatter(_axis_price))
        ax.yaxis.set_minor_formatter(_mt52.NullFormatter())
    except Exception as exc:
        print(f"log-axis decorate warning: {exc}")


def _pattern_anchors_in_frame(pattern: dict, t0, t1) -> bool:
    """True when EVERY line-pivot timestamp of a stored render pattern maps
    INSIDE the chart frame's time span (a RANGE box carries no lines and is
    always native). One foreign pivot is enough to poison the whole pattern:
    np.searchsorted clamps it to x=0 and the line fans out as garbage."""
    if str(pattern.get("type") or "").upper() == "RANGE":
        return True
    for _ln in (pattern.get("lines") or []):
        for _pt in (_ln.get("points") or []):
            try:
                _ts = pd.Timestamp(str(_pt.get("ts")))
            except Exception:
                return False
            if _ts.tzinfo is not None:
                _ts = _ts.tz_localize(None)
            _a = t0.tz_localize(None) if t0.tzinfo is not None else t0
            _b = t1.tz_localize(None) if t1.tzinfo is not None else t1
            if _ts < _a or _ts > _b:
                return False
    return True


def _native_patterns_for_frame(frame, direction: str, chart_tf: str,
                               candidate_id: str, stored: list,
                               log_axis: bool = True, locked: bool = False,
                               allow_refit: bool = False) -> list:
    """Project frozen detector commands; never manufacture replacement lines.

    Canonical v2 commands require a locked snapshot and strict evidence
    validation.  Older already-published commands remain readable during the
    rolling migration, but are only observed—not refitted or healed.
    """
    _ = (frame, direction, chart_tf, candidate_id, log_axis, allow_refit)
    patterns = stored if isinstance(stored, list) else list(stored or [])
    canonical_v2 = bool(patterns) and all(
        isinstance(item, dict)
        and (str(item.get("identity_version") or "") == "v2"
             or str(item.get("classification_source") or "") == "PATTERN_LAW_V1_3")
        for item in patterns
    )
    if not canonical_v2:
        return stored if isinstance(stored, list) else patterns
    if not locked:
        return []
    try:
        from analysis.snapshot_lock import _snapshot_geometry_support
        supported, _reason = _snapshot_geometry_support(
            {"render_patterns": patterns, "render_zones": []}, "")
        if not supported:
            return []
    except Exception:
        return []
    return copy.deepcopy(patterns)

def _viva_points_xs(points: list, frame) -> list:
    """r60.3 THE multi-TF geometry law (Viva 09-30): «در مولتی، الگو یا ترند
    نباید تغییر بکنه» — the pattern's OWN stored pivots are mapped onto this
    frame's x-axis by TIME (bar inside the window → its index; a pivot older
    than the window → extrapolated by the frame's bar duration; a pivot after
    the last bar likewise). The drawn line is THE pattern line, identical on
    every timeframe view, never a per-TF refit of it."""
    idx = pd.DatetimeIndex(frame.index)
    if len(idx) < 2:
        return [float(i) for i in range(len(points))]
    if idx.tz is not None:
        idx = idx.tz_convert("UTC").tz_localize(None)
    dt = (idx[-1] - idx[0]).total_seconds() / max(len(idx) - 1, 1)
    t0 = idx[0]
    t1 = idx[-1]
    xs = []
    for p in points:
        try:
            _raw = p.get("timestamp") or p.get("ts") or p.get("bar_ts")
            if _raw is None or str(_raw).strip().lower() in {"", "none", "null", "nat", "nan"}:
                raise ValueError("missing immutable pivot timestamp")
            ts = pd.Timestamp(_raw)
            if pd.isna(ts):
                raise ValueError("invalid immutable pivot timestamp")
        except Exception:
            xs.append(float("nan"))
            continue
        if ts.tzinfo is not None:
            ts = ts.tz_convert("UTC").tz_localize(None)
        if ts < t0 or ts > t1:
            # outside the window → time-extrapolate (never clamp: a clamped
            # pre-window pivot is what bent the line into a fan)
            xs.append((ts - t0).total_seconds() / dt)
        else:
            xs.append(float(idx.searchsorted(ts)))
    return xs


def _viva_points_native(points: list, frame) -> bool:
    """Report whether every immutable pivot falls inside this display frame.

    This is a visibility predicate only.  A false result may make the painter
    omit or time-project an edge; it is never permission to refit geometry from
    this frame or from a different timeframe.
    """
    if len(points) < 2:
        return True
    try:
        _t0 = pd.Timestamp(frame.index[0])
        _t1 = pd.Timestamp(frame.index[-1])
    except Exception:
        return True
    _a = _t0.tz_localize(None) if _t0.tzinfo is not None else _t0
    _b = _t1.tz_localize(None) if _t1.tzinfo is not None else _t1
    for _pt in points:
        try:
            # R99q14: accept the r59 RENDER contract key too ({"ts","price"}) —
            # a stored line in render shape was judged "not native" and got
            # re-fitted (or dropped) on every chart.
            _ts = pd.Timestamp(str(_pt.get("timestamp") or _pt.get("ts")
                                   or _pt.get("bar_ts")))
        except Exception:
            return False
        if _ts.tzinfo is not None:
            _ts = _ts.tz_localize(None)
        if _ts < _a or _ts > _b:
            return False
    return True


def _level_tag(ax, x: float, y: float, label: str, color: str):
    """One right-column pill. OPAQUE background (Viva 09-23/24 night: dashed
    channel extensions were striking through the chip text) — and the artist
    is returned so the anti-overflow x-clamp can measure its real width."""
    try:
        rgb = matplotlib.colors.to_rgb(color)
        lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
        text_color = "#131722" if lum > 0.62 else "#FFFFFF"
    except Exception:
        text_color = "#FFFFFF"
    return ax.text(
        x,
        y,
        label,
        color=text_color,
        fontsize=7.5,
        fontweight="bold",
        va="center",
        ha="left",
        zorder=12,
        clip_on=False,
        bbox={"boxstyle": "round,pad=0.28", "facecolor": color, "edgecolor": "none", "alpha": 1.0},
    )


def _draw_techclassic_pivot_circles(ax, candidate, xs, ys, **kwargs) -> bool:
    """Pivot-selection circles are a TECHCLASSIC-only visual convention.

    Every other setup—including SPOT—keeps the detector-owned line/polyline
    but paints no circles at the pivots.  This helper centralises the exception
    so a shared renderer branch cannot accidentally re-enable them.
    """
    if str(getattr(candidate, "setup_code", "") or "").upper() != "TECHCLASSIC":
        return False
    ax.scatter(xs, ys, **kwargs)
    return True


# ── Viva 09-23/24 night (the 13-chart audit): the right label column had
# chips overlapping each other, spilling over the price axis and struck
# through by dashed extensions. ONE registry + ONE allocator now owns the
# column: LIVE, pattern-name chips and every ENTRY/TP/STOP pill take a slot,
# and the axes are widened (bounded) so no chip ever crosses the ladder.
def _slot_alloc(taken: List[float], y: float, span: float, step: float = 0.034) -> float:
    """Reserve the nearest free slot for `y`; existing slots never move."""
    lim = step * max(span, 1e-9)
    for _ in range(60):
        near = [t for t in taken if abs(t - y) < lim]
        if not near:
            taken.append(y)
            return y
        c = min(near, key=lambda t: abs(t - y))
        y = c + (lim if y >= c else -lim)
    taken.append(y)
    return y


# ── R99q38f ZONE-WIDTH LAW (his 10-21, verbatim: «من حتی در ستاپ‌ها هم نباید
# نواحی پهن‌تر از عرض ۱ سانتی‌متر ببینم»). A supply/demand box that starts at
# its detection time and runs to the canvas edge hosed 40-60 % of the width —
# on his SUI card the teal POI box covered the whole middle of the tape. The
# DRAWN box is now a compact chip at the live edge: at most ~1 cm of his own
# screenshot (≈ 14 % of the panel), always ending at the live strip. The
# detection geometry is untouched — this is paint-side only.
ZONE_MAX_WIDTH_FRAC = 0.14


def _zone_left_edge(zone_end: float, x0: float, span: float = None) -> float:
    """Clamp a zone's left edge so the drawn box is never wider than the law."""
    try:
        _end = float(zone_end)
        _left = float(x0)
        _span = float(span) if span else max(20.0, _end + 1.0)
        _max_w = max(4.0, ZONE_MAX_WIDTH_FRAC * _span)
        if _end - _left > _max_w:
            _left = _end - _max_w
        return max(0.0, _left)
    except Exception:
        return float(x0)


def _select_render_zones(zones, live_price: float, per_side: int = 2) -> list:
    """Keep at most ``per_side`` important zones above and below live price.

    The previous final diet sorted the combined inventory and sliced ``[:2]``;
    two nearby supply boxes could therefore erase every demand box (or vice
    versa), despite the public contract saying two *per side*.  Objects are
    returned unchanged so target-zone identity markers remain valid.
    """
    try:
        live = float(live_price)
        limit = max(0, int(per_side))
    except Exception:
        return []
    if limit <= 0:
        return []

    def _bounds(zone):
        lo = float(zone.get("bottom", zone.get("lo", 0)) or 0)
        hi = float(zone.get("top", zone.get("hi", 0)) or 0)
        return (min(lo, hi), max(lo, hi))

    def _importance(zone):
        lo, hi = _bounds(zone)
        return abs(((lo + hi) / 2.0) - live) - 0.9 * abs(hi - lo)

    above, below = [], []
    for zone in list(zones or []):
        try:
            lo, hi = _bounds(zone)
            if lo >= live:
                above.append(zone)
            elif hi <= live:
                below.append(zone)
            elif (lo + hi) / 2.0 >= live:
                above.append(zone)
            else:
                below.append(zone)
        except Exception:
            continue
    selected = (sorted(above, key=_importance)[:limit]
                + sorted(below, key=_importance)[:limit])
    return sorted(selected, key=_importance)


def _position_tool_y_window(current_lo: float, current_hi: float,
                            candle_lo: float, candle_hi: float,
                            tool_levels, direction: str,
                            *, log_space: bool = False) -> tuple[float, float]:
    """Fit the complete tool and park candles away from its profit side.

    LONG candles stay in the lower 60% so TP1/2/3 have real canvas above;
    SHORT candles stay in the upper 60%. The visible candle block itself is
    capped at 58% of the pane. Unlike the retired smart-zoom growth cap, no
    canonical stop or target is clipped—CASHCAT's TP2/TP3-in-the-sky defect.
    """
    required = [candle_lo, candle_hi, *(tool_levels or [])]
    try:
        required = [float(v) for v in required
                    if math.isfinite(float(v)) and float(v) > 0]
        if len(required) < 4:
            return float(current_lo), float(current_hi)
        c0, c1 = sorted((float(candle_lo), float(candle_hi)))
        if not (c1 > c0 > 0):
            return float(current_lo), float(current_hi)
        if log_space:
            tx = math.log
            un = math.exp
        else:
            tx = float
            un = float
        cur_lo, cur_hi = tx(float(current_lo)), tx(float(current_hi))
        req_lo = min(tx(v) for v in required)
        req_hi = max(tx(v) for v in required)
        c_lo_t, c_hi_t = tx(c0), tx(c1)
        side = str(direction or "").upper()

        # Idempotence is part of immutable chart geometry: if a frozen window
        # already contains the full tool with the required air/placement, reuse
        # it exactly instead of adding padding again on READY/confirmed reruns.
        cur_span = max(cur_hi - cur_lo, 1e-12)
        cur_block_share = (c_hi_t - c_lo_t) / cur_span
        full_inside = (req_lo >= cur_lo + 0.012 * cur_span
                       and req_hi <= cur_hi - 0.020 * cur_span)
        positioned = (
            (side == "LONG" and (c_hi_t - cur_lo) / cur_span <= 0.60)
            or (side == "SHORT" and (cur_hi - c_lo_t) / cur_span <= 0.60)
            or side not in {"LONG", "SHORT"}
        )
        if full_inside and cur_block_share <= 0.58 and positioned:
            return float(current_lo), float(current_hi)

        lo, hi = min(cur_lo, req_lo), max(cur_hi, req_hi)
        raw_span = max(req_hi - req_lo, c_hi_t - c_lo_t, 1e-12)
        # Leave a visible border around the entire immutable tool. More air is
        # deliberately placed on the profit side, where the three sections live.
        if side == "LONG":
            lo = min(lo, req_lo - 0.025 * raw_span)
            hi = max(hi, req_hi + 0.050 * raw_span)
        elif side == "SHORT":
            lo = min(lo, req_lo - 0.050 * raw_span)
            hi = max(hi, req_hi + 0.025 * raw_span)
        else:
            lo = min(lo, req_lo - 0.035 * raw_span)
            hi = max(hi, req_hi + 0.035 * raw_span)

        # Whole candle block ≤58% of pane. Expand only toward the tool-profit
        # side so LONG candles move down and SHORT candles move up.
        pane = max(hi - lo, 1e-12)
        block = max(c_hi_t - c_lo_t, 1e-12)
        need = block / 0.58
        if need > pane:
            if side == "SHORT":
                lo = hi - need
            else:
                hi = lo + need

        # Position law: the candle edge facing profit may not cross 60% of the
        # pane. This is stronger than the generic 72% candle-height guard.
        pane = max(hi - lo, 1e-12)
        if side == "LONG" and (c_hi_t - lo) / pane > 0.60:
            hi = lo + (c_hi_t - lo) / 0.60
        elif side == "SHORT" and (hi - c_lo_t) / pane > 0.60:
            lo = hi - (hi - c_lo_t) / 0.60
        return float(un(lo)), float(un(hi))
    except Exception:
        return float(current_lo), float(current_hi)


def _enforce_block_share(ax, px_lo: float, px_hi: float,
                         target: float = 0.72) -> bool:
    """R99q36d — «۷۰ تا ۷۵ درصد ارتفاع چارت» enforced on the FINAL axis.

    His law, verbatim (10-16 and again 10-20): «کندل‌ها ارتفاع چارت رو گاهی پر
    می‌کنن و سقف ۷۰ درصد ارتفاع رو رعایت نمی‌کنن». The window is built with the
    law in mind, but every later overlay (a far target box, a level, a chip
    stack) can take the visible block back over it. This runs LAST, on the
    limits the picture is actually saved with, and only ever ADDS air.

    Log axes are measured in log space (the setups canvas is always log).
    Returns True when the window had to grow.
    """
    try:
        import math as _m
        _lo, _hi = [float(x) for x in ax.get_ylim()]
        if not (_hi > _lo > 0):
            return False
        _blk = _m.log(max(float(px_hi), 1e-12)) - _m.log(max(float(px_lo), 1e-12))
        _span = _m.log(_hi) - _m.log(_lo)
        if _blk <= 0 or _span <= 0 or (_blk / _span) <= target:
            return False
        _need = _blk / float(target)
        _mid = 0.5 * (_m.log(_hi) + _m.log(_lo))
        ax.set_ylim(_m.exp(_mid - 0.5 * _need), _m.exp(_mid + 0.5 * _need))
        return True
    except Exception as _eb36:
        print(f"block-share guard skipped: {_eb36}")
        return False


def _relayout_pills(rows: List[List[float]], lo: float, hi: float, step: float) -> None:
    """Final guarantee (r23): clamp-after-alloc could fold two pills onto one
    slot (seen live: ADA ENTRY×LIVE, RENDER ENTRY×TP1, TAO LIVE×chip).
    Deterministic 1-D parking: clamp every row into the band, sort, forward-
    push to ≥step, then at most ONE uniform down-shift (a uniform shift keeps
    every gap). A degenerate panel (never on real charts) falls back to a
    reduced step instead of ever printing two pills on one line."""
    if not rows:
        return
    rows.sort(key=lambda r: r[0])
    _b0, _t0 = lo + step * 0.6, hi - step
    for _r in rows:
        _r[0] = min(max(_r[0], _b0), _t0)
    for _i in range(1, len(rows)):
        if rows[_i][0] - rows[_i - 1][0] < step:
            rows[_i][0] = rows[_i - 1][0] + step
    _over = rows[-1][0] - _t0
    if _over > 0:
        for _r in rows:
            _r[0] -= _over
    if rows[0][0] < lo:
        _need = (len(rows) - 1) * step
        _room = _t0 - _b0
        _s2 = step if _room >= _need else max(_room / max(len(rows) - 1, 1), 1e-9)
        for _i, _r in enumerate(rows):
            _r[0] = min(_b0 + _i * _s2, _t0)


def _scenario_arrow(ax, start, end, color: str, alpha: float = 0.9) -> None:
    arrow = FancyArrowPatch(
        start,
        end,
        arrowstyle="-|>",
        mutation_scale=13,
        linewidth=1.5,
        linestyle=(0, (4, 3)),
        color=color,
        alpha=alpha,
        transform=ax.transData,
        zorder=11,
    )
    ax.add_patch(arrow)


def _scenario_path(ax, start, end, color: str, alpha: float = 0.88) -> None:
    """A restrained candle-like projected path: two natural pullbacks, smooth
    segments and one precise arrowhead — not a cartoon zigzag."""
    x0, y0 = start
    x1, y1 = end
    dx, dy = max(x1 - x0, 1e-9), y1 - y0
    # small counter-swings preserve the direction of the scenario.
    fractions = (0.0, 0.26, 0.48, 0.72, 1.0)
    pullbacks = (0.0, -0.075, 0.045, -0.030, 0.0)
    xs = [x0 + dx * f for f in fractions]
    ys = [y0 + dy * f + abs(dy) * p for f, p in zip(fractions, pullbacks)]
    ax.plot(xs, ys, color=color, linewidth=1.35, linestyle=(0, (5, 3)),
            alpha=alpha, zorder=11, solid_capstyle="round", solid_joinstyle="round",
            antialiased=True)
    ax.add_patch(FancyArrowPatch(
        (xs[-2], ys[-2]), (xs[-1], ys[-1]), arrowstyle="-|>",
        mutation_scale=14, linewidth=0.0, color=color, alpha=alpha,
        transform=ax.transData, zorder=12,
    ))


def _add_author_credit(fig) -> bool:
    """R99q23 TOP-RIGHT CREDIT — «VAHID LESANI» + the logo beside it.

    Replaces the corner badge/plate on the setups canvas (his «اون برچسب جدید
    … نمی‌خواد»): two elements only, name and mark, top-right, same as spot.
    """
    try:
        # R99q28 (his 10-19: «و مقابلش متن زیر VAHID LESANI - VIVA SIGNALS
        # PRO ... این تغییر جای نام و برند در ستاپ هم انجام بشه»): the top-right
        # credit is the full brand line, not just the name.
        # R99q36a: the credit is a HEADER-band element. The panel now reaches the
        # canvas edge (his «حاشیهٔ خالی پشت قیمت باید به چارت اضافه بشه»), so the
        # mark moved with it — still fully inside the frame, still above the
        # ladder, never over a candle.
        # 2026-10-27: move the WHOLE author/brand group left by a physical 2 cm;
        # text/logo spacing and size stay untouched.  Figure-normalized distance
        # is derived from its real width, so this remains 2 cm on every canvas.
        _credit_shift_cm = 2.0
        _credit_shift_x = (_credit_shift_cm / 2.54) / float(fig.get_figwidth())
        _right36 = 0.9955 - _credit_shift_x
        _output_dpi = chart_render_dpi("CHART_DPI")
        # Exact production raster contract: 81 final pixels high.  Derive both
        # axes dimensions from OUTPUT pixels, not matplotlib's interactive DPI.
        _lh = (float(SETUP_HEADER_LOGO_HEIGHT_PX)
               / (float(fig.get_figheight()) * float(_output_dpi)))
        if os.path.isfile(CHART_LOGO_PATH):
            _lim = _setup_logo_image(SETUP_HEADER_LOGO_HEIGHT_PX)
            _lw = (float(_lim.shape[1])
                   / (float(fig.get_figwidth()) * float(_output_dpi)))
            _lx36 = _right36 - _lw
        else:
            _lim, _lx36 = None, _right36
        fig.text(_lx36 - 0.010, 0.936, "VAHID LESANI — VIVA SIGNALS PRO", fontsize=10.5,
                 fontweight="bold", color=CHART_THEME["text"], ha="right",
                 va="center", zorder=24)
        if _lim is not None:
            _lax = fig.add_axes([_lx36, 0.936 - _lh / 2.0, _lw, _lh],
                                zorder=24, frameon=False)
            # Final 78×81-ish opaque RGB pixels fill an equally-sized axes.
            # No RGBA blend, backend resample, frame, padding, or margin remains.
            _lax.imshow(_lim, interpolation="none", resample=False,
                        aspect="auto", extent=(0.0, 1.0, 0.0, 1.0))
            _lax.set_xlim(0.0, 1.0)
            _lax.set_ylim(0.0, 1.0)
            _lax.margins(0.0)
            _lax.set_frame_on(False)
            _lax.patch.set_visible(False)
            _lax.axis("off")
        return True
    except Exception as exc:
        print(f"Author credit warning: {exc}")
        return False


def _add_setup_sticker(fig, candidate: SignalCandidate) -> bool:
    """The chart-canvas badge is RETIRED (R99q23) — kept for callers that still
    ask; `_add_author_credit` is what the chart shows now."""
    """Draw the setup's own badge; True when one was drawn."""
    path = _setup_identity(candidate)["sticker"]   # one source of truth
    if not os.path.isfile(path):
        return False
    try:
        # Header band keeps the branded setup sticker out of the candle area.
        # Separate high-resolution badge, kept in the empty upper-right margin.
        sticker_ax = fig.add_axes([0.685, 0.900, 0.070, 0.070], zorder=30)
        sticker_ax.imshow(mpimg.imread(path))
        sticker_ax.axis("off")
        return True
    except Exception as exc:
        print(f"Setup sticker warning: {exc}")
        return False


def _add_branding(fig, ax, candidate: SignalCandidate) -> None:
    footer = Rectangle(
        (0, 0),
        1,
        0.052,
        transform=fig.transFigure,
        facecolor=CHART_THEME["figure"],
        edgecolor=CHART_THEME["grid"],
        linewidth=0.8,
        zorder=20,
    )
    fig.add_artist(footer)
    fig.text(
        0.055,
        0.024,
        f"ID  {_artifact_signal_id(candidate)}  •  {_setup_identity(candidate)['brand']}"
        f"  •  {_chart_market_label(candidate)}",
        color=CHART_THEME["text"],
        fontsize=7.8,
        fontweight="bold",
        va="center",
        zorder=22,
    )
    # R99q28 (his 10-19: «از پایین سمت راست لوگو کوچک برداشته بشه»): the
    # footer mark is gone in spot AND in setups — the brand lives top-right
    # (see _add_author_credit) and the footer keeps only the ID line, left.
    _ = _public_code(candidate)  # footer text above already carries it
    # R99q23 («ویوا سیگنالز پرو رو از هر دو دیزاین حذف کن»): the footer brand
    # WORD is gone — the small logo mark (above) is the whole footer credit.
    # Signature watermark lives behind price, deliberately subtle like a
    # TradingView publication watermark: actual logo + text, never above candles.
    if os.path.isfile(CHART_LOGO_PATH):
        try:
            mark_ax = ax.inset_axes([0.395, 0.315, 0.21, 0.37], transform=ax.transAxes, zorder=0)
            mark_ax.imshow(mpimg.imread(CHART_LOGO_PATH), alpha=0.20)
            mark_ax.set_axis_off()
            mark_ax.patch.set_alpha(0)
        except Exception as exc:
            print(f"Chart watermark warning: {exc}")
    # ── R99q21 CENTRE-WATERMARK LAW (his 10-16 evening, verbatim: «ویوا سیگنالز
    # پرو رو از وسطش بردار … واتر مارک وسط اسم خودم باشه»): the centre of every
    # chart carries the AUTHOR's name — ONE mark, the faint logo behind it and
    # «VAHID LESANI» over it, at the same size in spot and in setups (spot a
    # touch bolder so it survives the spot chat's own compression).
    ax.text(
        0.50, 0.255, "VAHID LESANI ANALYSIS", transform=ax.transAxes,
        ha="center", va="center", fontsize=34, fontweight="bold",
        color=CHART_THEME["text"], alpha=0.22, zorder=0,
    )
    # (the in-axes bottom-right brand mark is GONE — Viva 09-23/24: the chart
    # showed TWO watermarks; the figure footer + the center mark are the brand)


def _setup_identity(candidate: SignalCandidate) -> dict:
    """ONE source of truth for a setup's name — his 09-21 audit: «نام ستاپ در
    هدر، نام استیکر و footer باید از یک setup_identity مشترک بیاید؛ نه اینکه
    هر کدام از یک mapping جدا بخواند». Header word, corner sticker, chip badge
    and footer all read this dict (and the sticker file is derived from the
    same code), so a chart can never show one setup's sticker with another
    setup's name — his «استیکر PINVAL روی چارت PINWALLQ» complaint.
    """
    code = str(candidate.setup_code or "SETUP").upper()
    brands = {
        "PINVAL": "VIVA ✦ Pinval",
        "PINWALLQ": "VIVA ✦ Pinval · QUALITY",
        "TLBREAK": "VIVA ✦ Alborox-TLB · TLBREAK",
        "TECHCLASSIC": "VIVA ✦ TECE",
        "P1234": "VIVA ✦ 1-2-3-4",
        "ALBROX": "VIVA ✦ Alborox-TLB · ALBROX",
        "LSR": "VIVA ✦ LIQUIDITY",
        "SDR": "VIVA ✦ SUPPLY/DEMAND",
        "BOS1": "VIVA ✦ BOS RETEST",
        "IFVG": "VIVA ✦ FVG FLIP",
        "TLR": "VIVA ✦ TREND RETEST",
    }
    persian = {
        "PINVAL": "اعتبارسنجی پین‌بار",
        "PINWALLQ": "پین‌وال کیفیت",
        "TLBREAK": "شکست خط روند",
        "TECHCLASSIC": "الگوی کلاسیک پیوتی",
        "ALBROX": "بازپس‌گیری بیس",
    }
    color = (CHART_THEME["structure"] if code in {"P1234", "BOS1", "IFVG"}
             else (CHART_THEME["trend"] if code in {"TLBREAK", "TECHCLASSIC"}
                   else CHART_THEME["demand"]))
    return {
        "code": code,
        "brand": brands.get(code, f"VIVA ✦ {code}"),
        "board": public_board_name(code),
        "name": code,
        "fa": persian.get(code, ""),
        "color": color,
        "sticker": os.path.join(SETUP_STICKER_DIR, f"{code.lower()}.png"),
    }


def _setup_badge(candidate: SignalCandidate) -> tuple[str, str]:
    """Branded, setup-specific sticker used consistently on chart and caption.

    Round 15c: it no longer keeps its own mapping — it asks _setup_identity so
    the chip, the header and the corner sticker can never disagree."""
    _ident = _setup_identity(candidate)
    return _ident["brand"], _ident["color"]


def _setup_stickers(candidate: SignalCandidate, confirmed: bool) -> list:
    """Small semantic chips. They label lifecycle/structure without covering price."""
    md = candidate.metadata or {}
    badge, badge_color = _setup_badge(candidate)
    chips = [(badge, badge_color), ("CONFIRMED" if confirmed else "FINAL WATCH", CHART_THEME["tp1"] if confirmed else CHART_THEME["entry"])]
    poi = str(md.get("poi_type") or "").upper()
    if "BASE" in poi or "ORDER_BLOCK" in poi:
        chips.append(("RBR / DBD BASE", CHART_THEME["demand"] if candidate.direction == "LONG" else CHART_THEME["supply"]))
    if md.get("pinv") or candidate.setup_code == "PINVAL":
        chips.append(("PIN REJECTION", CHART_THEME["structure"]))
    if md.get("structure_level"):
        chips.append(("MICRO BOS / MSS", CHART_THEME["structure"]))
    if md.get("target_event"):
        chips.append((str(md["target_event"]), CHART_THEME["tp1"]))
    visit = int(md.get("visit_index") or 1)
    if md.get("touched"):
        chips.append(("FIRST RETEST" if visit <= 1 else f"RETEST #{visit}", CHART_THEME["trend"]))
    return chips


def _render_corner_notes(ax, notes: list, frame: pd.DataFrame, confirmed: bool = False,
                         fig=None, allow_expand: bool = True) -> None:
    """Structural notes INSIDE the axes, parked in the EMPTY sky corner.

    Viva 09-23 (after the margin-carve experiment he rejected — «یک‌سوم
    کندل‌ها رو حذف کردی واسه ۶ تا کلمه مسخره»): the figure is NEVER
    re-laid-out and no candles are ever sacrificed for text. The stack sits in
    the emptier of the top/bottom spaces of the chart's OLDEST third — his own
    reference charts show exactly this (notes at the top-left sky, tape full
    width). A translucent chip keeps every line readable if a candle ever
    reaches it.
    """
    if not notes or frame is None or frame.empty:
        return
    if fig is None:
        return
    lo, hi = ax.get_ylim()
    span = max(hi - lo, 1e-12)
    sample = frame.iloc[:max(12, len(frame) // 3)]
    top_empty = max(0.0, (hi - float(sample["high"].max())) / span)
    bottom_empty = max(0.0, (float(sample["low"].min()) - lo) / span)
    _n = min(len(notes), 11)
    _step = 0.037
    _stack_h = _step * (_n - 1) + 0.030

    # ── R99q33h (his 10-20 XRP: the whole chip stack prints OVER the candles).
    # The old probe sampled the oldest third of the frame and ignored WHERE the
    # chips actually land on the x-axis, so a band could pass the test while
    # the stack sat on the tape. The probe now measures the exact column span
    # the chips occupy, and — when no band is clean — the chart grows a small
    # slice of sky (bounded, never a candle sacrificed) so the notes always
    # have their own empty corner.
    _x0f, _x1f = float(ax.get_xlim()[0]), float(ax.get_xlim()[1])
    _xspan = max(_x1f - _x0f, 1e-9)
    # the chip column is only as wide as its longest label actually renders
    _chip_w_ax = min(0.55, 0.020 + 0.0062 * max(len(str(_t)) for _t, _ in notes[:_n]))
    _c0 = int(max(0, _x0f + 0.012 * _xspan))
    _c1 = int(min(len(frame), max(_c0 + 8, _x0f + (0.012 + _chip_w_ax) * _xspan)))

    def _candle_hits(y_top: float, y_bot: float) -> float:
        """Share of candles under the CHIP COLUMNS piercing the candidate band —
        the ledger goes where the tape is NOT (Viva 09-23/24: BTC/RENDER
        renders parked the stack ON the early candles)."""
        try:
            _s = frame.iloc[_c0:_c1]
            if _s.empty:
                return 0.0
            _hit = ((_s["high"] >= y_bot) & (_s["low"] <= y_top)).sum()
            return float(_hit) / max(1, len(_s))
        except Exception:
            return 0.0

    # candidate anchors (axes-fraction y of the stack's top line): top-left
    # sky, lower-left, and mid-left (below the confirmed trade box).
    _cands = []
    if not confirmed:
        _cands.append(("top", 0.975))
    _cands.append(("bottom", 0.025 + _stack_h - _step))
    _cands.append(("mid", 0.50 + _stack_h / 2.0))
    _best, _best_hits, _best_tag = None, None, None
    for _tag, _yc in _cands:
        _y_top = min(0.985, _yc)
        _y_bot = max(0.015, _yc - _stack_h)
        _d_top = lo + float(_y_top) * span
        _d_bot = lo + float(_y_bot) * span
        _hits = _candle_hits(_d_top, _d_bot)
        if _best_hits is None or _hits < _best_hits - 1e-9:
            _best, _best_hits, _best_tag = _yc, _hits, _tag
    _y0 = float(_best)
    # crowed sky → grow a bounded slice of sky above the tape under the chips
    if allow_expand and (_best_hits or 0.0) > 0.02:
        try:
            _sky_hi = float(frame.iloc[_c0:_c1]["high"].max())
            _need_top = _sky_hi + (_stack_h + 0.02) * span
            if _need_top > hi and (_need_top - hi) < 0.16 * span:
                ax.set_ylim(lo, _need_top)
                _y0 = 0.975
        except Exception:
            pass
    # R67 (Viva 10-03, INJ 30M: the label stack printed ON itself) — exact
    # duplicate notes collapse to one, and a crowded ledger splits into TWO
    # columns so the stack never crawls down onto the tape.
    _seen_notes: set = set()
    _uniq: list = []
    for _nt in notes[:_n]:
        if str(_nt[0]) in _seen_notes:
            continue
        _seen_notes.add(str(_nt[0]))
        _uniq.append(_nt)
    # Viva Law: Clean, single-column unified notes stack (NO chaotic two-column splitting)
    # Filter to most critical 5 structural notes so they never sprawl or collide with candles
    # R99l (Viva 10-15): the ledger is ONE unified stack under the left
    # column -- the wandering mid-chart column is gone (R67 split retired).
    _cols = 1
    for _i, (text, color) in enumerate(_uniq):
        _ci, _ri = (_i % _cols, _i // _cols) if _cols == 2 else (0, _i)
        ax.text(0.012 + _ci * 0.235, _y0 - _step * _ri, text,
                ha="left", va="center", color=color, fontsize=6.2,
                fontweight="bold", zorder=25, transform=ax.transAxes,
                bbox={"boxstyle": "round,pad=0.25", "facecolor": "white",
                      "edgecolor": "#D0C9BE", "linewidth": 0.6, "alpha": 0.95})


def _draw_visible_fvgs(ax, frame: pd.DataFrame, count: int) -> list:
    """Draw at most two fresh visible FVGs as subtle TradingView-like boxes."""
    found = []
    start = max(2, len(frame) - 90)
    for i in range(start, len(frame)):
        h0, l0 = float(frame["high"].iloc[i - 2]), float(frame["low"].iloc[i - 2])
        hi, lo = float(frame["high"].iloc[i]), float(frame["low"].iloc[i])
        if lo > h0:  # bullish imbalance
            bottom, top, color, tag = h0, lo, CHART_THEME["demand"], "BULL FVG"
        elif hi < l0:  # bearish imbalance
            bottom, top, color, tag = hi, l0, CHART_THEME["supply"], "BEAR FVG"
        else:
            continue
        later = frame.iloc[i + 1:]
        # Fresh: price has not fully traversed the gap afterwards.
        mitigated = bool((later["low"] <= bottom).any()) if tag == "BULL FVG" else bool((later["high"] >= top).any())
        if mitigated:
            continue
        found.append((i, bottom, top, color, tag))
    # closest/latest only — never turn the chart into a colored wallpaper.
    result = []
    for i, bottom, top, color, tag in found[-2:]:
        ax.add_patch(Rectangle((max(0, i - 2), bottom), count - max(0, i - 2), top - bottom,
                               facecolor=color, edgecolor=color, linewidth=0.7,
                               linestyle=(0, (3, 2)), alpha=0.09, zorder=0))
        result.append((tag, color))
    return result


_CHART_CACHE: Dict[tuple, bytes] = {}
# Matplotlib uses process-global state; concurrent scanner/recheck renders must
# be serialized and every partially-created figure must be closed on failure.
_CHART_RENDER_LOCK = threading.RLock()


def _close_chart_figure(fig) -> None:
    if fig is None:
        return
    try:
        plt.close(fig)
    except Exception:
        pass


def _serialized_chart_render(fn):
    @wraps(fn)
    def _wrapped(*args, **kwargs):
        with _CHART_RENDER_LOCK:
            try:
                return fn(*args, **kwargs)
            finally:
                # Matplotlib/Pillow create large temporary arrays. Closing the
                # figure happens in the renderer; collecting cycles here keeps
                # Railway's baseline below the next render's bounded peak.
                try:
                    import gc
                    gc.collect()
                except Exception:
                    pass
    return _wrapped


# ── Viva 09-21 (round 12, second report): «وقتی حدود ۴۰ دقیقه اختلاف وجود داره …
# عملا من دارم گذشته مارکت رو می‌بینم» — the alert chart is drawn from CLOSED
# candles only (no repaint, no look-ahead), so on a 1h trigger the picture could
# be up to one candle behind the venue's own chart, and the message carried no
# clock at all: detection time, publication time and the source candle's close
# were all invisible. Three rules now:
#   1. every entry alert states the source candle's close, the detection time and
#      the send time, with the delay;
#   2. a delay past 15 minutes is printed as a warning, and past TWO trigger
#      candles the alert is no longer published as an entry (analysis note only) —
#      a past-market trade is not a trade;
#   3. the chart draws the forming candle as a NORMAL candle (round 13: «خط چین
#      نمی‌خوام … همون شکل کندل باید عادی باشه») and the LIVE pill carries the
#      live price + clock, so the picture is the market of this minute.
_TF_MINUTES: Dict[str, int] = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30,
                               "1h": 60, "2h": 120, "4h": 240, "6h": 360,
                               "8h": 480, "12h": 720, "1d": 1440,
                               "3d": 4320, "1w": 10080}
STALE_WARN_MINUTES = 15


def _tf_minutes(tf) -> int:
    return int(_TF_MINUTES.get(str(tf or "").strip().lower(), 15) or 15)


def _parse_utc(value) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo("UTC"))
        return dt.astimezone(ZoneInfo("UTC"))
    except Exception:
        return None


def _tehran_clock(dt: Optional[datetime], with_date: bool = False) -> str:
    if dt is None:
        return "—"
    try:
        fmt = "%m-%d %H:%M:%S" if with_date else "%H:%M:%S"
        return dt.astimezone(ZoneInfo("Asia/Tehran")).strftime(fmt)
    except Exception:
        return "—"


def _stamp_source_candle(candidate: SignalCandidate, chart_df=None) -> None:
    """Remember the clock of the candle this alert was born from (once)."""
    md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
    if chart_df is not None and len(chart_df) and not md.get("source_candle_close_utc"):
        try:
            _last = pd.Timestamp(chart_df["timestamp"].iloc[-1])
            if _last.tzinfo is None:
                _last = _last.tz_localize("UTC")
            _close = _last + pd.Timedelta(minutes=_tf_minutes(candidate.trigger_timeframe))
            md["source_candle_close_utc"] = _close.tz_convert("UTC").isoformat()
            md["source_candle_open_utc"] = _last.tz_convert("UTC").isoformat()
        except Exception:
            pass
    if not md.get("alert_stamped_at_utc"):
        md["alert_stamped_at_utc"] = datetime.now(ZoneInfo("UTC")).isoformat(timespec="seconds")
    if not md.get("first_detected_at_utc"):
        md["first_detected_at_utc"] = (str(getattr(candidate, "created_at", "") or "")
                                       or md["alert_stamped_at_utc"])
    candidate.metadata = md


def _alert_lateness_minutes(candidate: SignalCandidate) -> int:
    """Minutes between the source candle's close and right now (0 when unknown)."""
    md = getattr(candidate, "metadata", None) or {}
    _close = _parse_utc(md.get("source_candle_close_utc"))
    if _close is None:
        return 0
    delta = (datetime.now(ZoneInfo("UTC")) - _close).total_seconds() / 60.0
    return max(0, int(round(delta)))


def _law_note_lines(candidate: SignalCandidate) -> List[str]:
    """R99q23 — the alert states the LAW it stands on (his 10-17).

    Every setup engine stamps its own candidate (`pattern_law.engine_stamp`) in
    its own file; here those stamps become one compact block:
      🧩 الگو: گوه نزولی · حالت: ریتست ضلع بالا (پولبک به بریک‌ایون)
      📐 وضعیت خط + 🕯 شاهد کندلی   (single-trendline lanes, his condition 7)
      📖 مرجع: Edwards & Magee Ch.7 … (the ENGINE REFERENCE he asked for)
    A candidate with no stamp adds nothing — the caption never invents a name.
    """
    try:
        md = candidate.metadata or {}
        slug = str(md.get("law_slug") or "").upper()
        st_fa = str(md.get("law_state_fa") or "")
        rows: List[str] = []
        if slug:
            from analysis.pattern_law import label_fa as _lfa, pattern_ref_fa as _rfa
            name = _lfa(slug) or slug
            line = f"🧩 الگو: <b>{_e(name)}</b>"
            if st_fa:
                line += f" · حالت: {_e(st_fa)}"
            rows.append(line)
            ref = str(md.get("pattern_ref") or "")
            if ref:
                rows.append(f"📖 مرجع: {_e(ref)}")
        else:
            # R99q31e: no classic shape on this candidate — the engine's OWN
            # structure is named instead of the block staying silent (his
            # «نام‌گذاری پترن در موتورهای زون و آلبروکس»).
            _stn31 = str(md.get("structure_name_fa") or "")
            if _stn31:
                line = f"🧩 ساختار: <b>{_e(_stn31)}</b>"
                if st_fa:
                    line += f" · حالت: {_e(st_fa)}"
                rows.append(line)
        line_state_fa = str(md.get("line_state_fa") or "")
        if line_state_fa:
            _role = {"SUPPORT": "حمایت", "RESISTANCE": "مقاومت"}.get(
                str(md.get("line_role") or "").upper(), "")
            rows.append(f"📐 وضعیت خط: {_e(line_state_fa)}"
                        + (f" · نقش: {_role}" if _role else ""))
        # ── R99q31g TAP/GRID COUNT IN THE TEXT (his 10-20: «تعداد تپ و گرید در
        # متن تلگرام هم بیاید»). The counts existed only inside the chart's
        # legend — a reader on a phone in text-only mode never saw how well the
        # rails were tested. 4/5-pivot geometry is unchanged; this only SAYS it.
        try:
            _taps31 = md.get("pattern_taps") or {}
            if not _taps31:
                _dom31 = None
                try:
                    from analysis.pattern_law import select_shape as _ss31
                    _dom31 = _ss31(md)
                except Exception:
                    _dom31 = None
                _dom31 = _dom31 or (md.get("pattern_law_all") or [None])[0] or {}
                if isinstance(_dom31, dict) and (_dom31.get("upper_taps") is not None
                                                 or _dom31.get("lower_taps") is not None):
                    _taps31 = {"upper": _dom31.get("upper_taps"),
                               "lower": _dom31.get("lower_taps")}
            _up31 = _taps31.get("upper")
            _lo31 = _taps31.get("lower") if isinstance(_taps31, dict) else None
            if slug and (_up31 is not None or _lo31 is not None):
                _grid31 = " / ".join(
                    str(int(v)) for v in (_up31, _lo31) if isinstance(v, (int, float)))
                _row31 = f"🎯 تستِ ضلع‌ها: {_e(_grid31)} برخورد (بالا / پایین)"
                _g31 = str(md.get("pattern_grade") or "").strip()
                if _g31:
                    _row31 += f" · گرید {_e(_g31)}"
                rows.append(_row31)
        except Exception as _e31g:
            print(f"tap row warning: {_e31g}")
        _cd = str(md.get("candle_evidence") or "")
        if _cd:
            from analysis.pattern_law import CANDLE_FA as _CFA
            rows.append(f"🕯 شاهد کندلی تایم تریگر: {_e(_CFA.get(_cd, _cd))}")
        if md.get("tc_awaits_edge"):
            rows.append("⏳ داخل پترن است — منتظر نزدیک‌شدن به ضلع")
        return rows
    except Exception as exc:
        print(f"law note warning: {exc}")
        return []


def _timing_lines(candidate: SignalCandidate) -> List[str]:
    """The clock block of every entry alert (his 09-21 request, verbatim:
    «تاخیر در زمان شناسایی و زمان انتشار و ارسال به تلگرام رو در هشدار مفصل نداشتیم»)."""
    md = getattr(candidate, "metadata", None) or {}
    tf_tag = str(getattr(candidate, "trigger_timeframe", "") or "").upper()
    close = _parse_utc(md.get("source_candle_close_utc"))
    # ── round 12: «شناسایی» is the FIRST sighting. A chain's payload carries the
    # latest re-stamp, so created_at alone printed a later clock than the send
    # («شناسایی ۰۲:۳۵ • ارسال ۰۲:۳۰» on the VVV card). The earliest of the two
    # known stamps wins, and dates ride along so a two-day-old chain is obvious.
    _det_candidates = [d for d in (_parse_utc(getattr(candidate, "created_at", "")),
                                   _parse_utc(md.get("alert_stamped_at_utc")),
                                   _parse_utc(md.get("first_detected_at_utc"))) if d is not None]
    detected = min(_det_candidates) if _det_candidates else None
    sent = datetime.now(ZoneInfo("UTC"))
    rows = ["🕒 <b>ساعت‌ها (ایران)</b>"]
    if close is not None:
        rows.append(f"• 🕯 کندل مبدا {_e(tf_tag)} — بسته‌شده در {_tehran_clock(close, True)}")
    if detected is not None:
        rows.append(f"• 🔎 شناسایی: {_tehran_clock(detected, True)}")
    rows.append(f"• 📤 ارسال به تلگرام: {_tehran_clock(sent, True)}")
    _age_days = int((sent - detected).total_seconds() // 86400) if detected else 0
    if _age_days >= 1:
        rows.append(f"• 🗓 عمر این سناریو: {_fa_num(_age_days)} روز (قیمت‌های ورود/ابطال "
                    "همان قیمت‌های روز اول‌اند و با بازار امروز جابه‌جا نشده‌اند)")
    if close is not None and detected is not None:
        _gap = max(0, int((detected - close).total_seconds() // 60))
        rows.append(f"• ⏱ فاصلهٔ بسته‌شدن کندل تا شناسایی: {_fa_num(_gap)} دقیقه")
    late = _alert_lateness_minutes(candidate)
    if late >= STALE_WARN_MINUTES or md.get("stale_detection"):
        _late = int(md.get("stale_detection") or late)
        # r30 (Viva 09-26): the old wording read as if THIS message arrived
        # late — the delay belongs to the ORIGINAL alert candle, not to a
        # message that is being sent right now.
        rows.append(f"• ⏳ از کندلِ هشدارِ اولیه {_fa_num(_late)} دقیقه می‌گذرد — "
                    "این پیام همین حالا ارسال شده؛ تصمیم فقط با قیمتِ لحظه‌ای.")
    return rows


def _stale_alert_verdict(candidate: SignalCandidate) -> tuple:
    """(publish_as_entry, lateness_minutes): a market of the past is not tradeable.

    Past TWO trigger candles the alert is no longer an entry alert at all — the
    family still speaks (a short analysis note), but never as a position.
    """
    late = _alert_lateness_minutes(candidate)
    if late <= 0:
        md = getattr(candidate, "metadata", None) or {}
        late = int(md.get("stale_detection") or 0)
    limit = 2 * _tf_minutes(getattr(candidate, "trigger_timeframe", "15m"))
    # At exactly two full trigger candles the event is already age 2 and the
    # legal initial window (break candle + first close) has ended.
    return (late < limit), late


def _live_candle(candidate: SignalCandidate, chart_df) -> Optional[Dict[str, float]]:
    """The FORMING candle of the charted timeframe (None when the tape is closed)."""
    try:
        from data.fetcher import get_klines
        _md = getattr(candidate, "metadata", None) or {}
        tf = str(_md.get("chart_view_tf") or getattr(candidate, "trigger_timeframe", "15m") or "15m")
        # r31 (Viva 09-26, «کندل‌ها هر ۱۵ دقیقه است؟ لایو واقعی نیست»): the
        # forming-candle probe bypasses the klines cache — a 3-bar request is
        # negligible and the live candle must carry the freshest intrabar
        # price the venue has at render time.
        live = get_klines(getattr(candidate, "symbol", ""), tf, 3, closed_only=False, use_cache=False)
        if live is None or getattr(live, "empty", True):
            return None
        row = live.iloc[-1]
        ts = pd.Timestamp(row["timestamp"])
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        if chart_df is None or not len(chart_df):
            return None
        last_closed = pd.Timestamp(chart_df["timestamp"].iloc[-1])
        if last_closed.tzinfo is None:
            last_closed = last_closed.tz_localize("UTC")
        if ts <= last_closed:
            # r37 («ساعت لایو کندلش درست نیست»): 3d/1w spot candles are
            # AGGREGATED from COMPLETED daily buckets only (round-15 law), so
            # no forming bucket ever exists there and the LIVE stamp froze on
            # the last close (ZEC/UNI 3d showed «09-22 03:30» on a 09-26
            # render). For THOSE TFs only, synthesize the forming candle from
            # a 1h probe. Any other TF keeps the r12 honesty law: a closed
            # tape stays closed — no fabricated «live».
            if str(tf).lower() in ("3d", "1w"):
                return _synthetic_live_candle(candidate, chart_df)
            return None  # the tape has already closed; nothing is forming
        # r31 (Viva 09-26, «اگر چارت ساعت ۱:۵۷ اومده کندل لایو هم واقعا همون
        # رو نشون بده»): the forming bucket stays open until the TF closes,
        # so its bucket-open stamp would read hours old on 1H/4h charts. The
        # displayed live candle is stamped with the EXACT render moment.
        ts = datetime.now(timezone.utc)
        _vol = float(row["volume"]) if "volume" in getattr(live, "columns", []) else 0.0
        return {"timestamp": ts, "open": float(row["open"]), "high": float(row["high"]),
                "low": float(row["low"]), "close": float(row["close"]), "volume": _vol}
    except Exception:
        return None


def _synthetic_live_candle(candidate, chart_df) -> Optional[Dict[str, float]]:
    """r37 — a forming candle for TFs that have no bucket of their own.

    3d/1w spot frames are aggregates of COMPLETED dailies (round 15: «no
    partial bucket»), so the r31 live probe can never return a forming candle
    for them and the chart's clock froze on the last close. A tiny 1h probe
    (uncached) gives the CURRENT price; the synthetic candle opens at the
    tape's last close so the wick honestly spans the move since."""
    try:
        from data.fetcher import get_klines
        _sym = getattr(candidate, "symbol", "")
        probe = get_klines(_sym, "1h", 2, closed_only=False, use_cache=False)
        if probe is None or getattr(probe, "empty", True):
            return None
        px = float(probe.iloc[-1]["close"])
        base = float(chart_df["close"].iloc[-1])
        if not (math.isfinite(px) and px > 0 and math.isfinite(base) and base > 0):
            return None
        return {"timestamp": datetime.now(timezone.utc), "open": base,
                "high": max(px, base), "low": min(px, base),
                "close": px, "volume": 0.0}
    except Exception:
        return None


def _frame_with_live_candle(df: pd.DataFrame, candidate: SignalCandidate) -> tuple:
    """(frame, live_row): the forming candle rides as a NORMAL candle.

    Viva 09-21 (round 13), verbatim: «این رو درست کن با خط چین نمی‌خوام .. خط چین
    کندل لایو اصلا نه دیده میشه برای تصمیم گیری خوب نیست همون شکل کندل باید عادی
    باشه». The live bucket is no longer a dashed ghost floating past the tape — it
    is APPENDED to the frame, so mplfinance draws it with the very same body/wick
    colours, width and volume bar as every closed candle. Nothing else changes:
    the tape below stays the closed candles the analysis used.
    """
    if df is None or df.empty:
        return df, None
    live = _live_candle(candidate, df)
    if live is None:
        return df, None
    try:
        row = {c: live[c] for c in ("open", "high", "low", "close") if c in live}
        # the tape's own tz-awareness wins: never mix naive and aware stamps
        _ts_live = pd.Timestamp(live["timestamp"])
        try:
            _ts_last = pd.Timestamp(df["timestamp"].iloc[-1])
            if _ts_last.tzinfo is None and _ts_live.tzinfo is not None:
                _ts_live = _ts_live.tz_convert("UTC").tz_localize(None)
            elif _ts_last.tzinfo is not None and _ts_live.tzinfo is None:
                _ts_live = _ts_live.tz_localize("UTC")
        except Exception:
            pass
        row["timestamp"] = _ts_live
        row["volume"] = float(live.get("volume") or 0.0)
        if "volume" not in df.columns:
            row.pop("volume", None)
        frame = pd.concat([df, pd.DataFrame([row])], ignore_index=True)
        return frame, row
    except Exception as exc:
        print(f"live-candle append skipped: {exc}")
        return df, None


def _render_ladder_plan(candidate: SignalCandidate) -> tuple:
    """Return the one canonical equal-third TP1/TP2/TP3 display plan.

    A final/READY snapshot outranks mutable metadata.  A declared but malformed
    plan fails closed; the painter must never silently show two labels or draw a
    ladder that differs from execution.  Only old/manual candidates with no
    declared plan receive the deterministic scalar fallback, where ``tp2`` is
    the historical final-target field and the entry→final path is split into
    three equal price segments.
    """
    md = getattr(candidate, "metadata", None)
    md = md if isinstance(md, dict) else {}
    snap = md.get("confirmed_snapshot")
    ladder = md.get("target_ladder")
    snap = snap if isinstance(snap, dict) else {}
    ladder = ladder if isinstance(ladder, dict) else {}
    entry = float(getattr(candidate, "planned_entry", 0) or 0)
    direction = str(getattr(candidate, "direction", "") or "").upper()

    allow_sd_spacing = bool(md.get("smart_money_aggregate"))

    def _canonical(source: dict) -> tuple:
        try:
            targets = [float(x) for x in (source.get("targets") or [])]
            weights = [float(x) for x in (source.get("weights") or [])]
            if len(targets) != 3 or len(weights) != 3 or entry <= 0:
                return (), ()
            if allow_sd_spacing:
                if any(w <= 0 for w in weights) or abs(sum(weights) - 100.0) > 1e-6:
                    return (), ()
            elif any(abs(a - b) > 1e-9 for a, b in zip(weights, EXIT_WEIGHTS)):
                return (), ()
            if direction == "LONG":
                side_ok = entry < targets[0] < targets[1] < targets[2]
            else:
                side_ok = entry > targets[0] > targets[1] > targets[2] > 0
            if not side_ok:
                return (), ()
            if not allow_sd_spacing:
                steps = [targets[0] - entry,
                         targets[1] - targets[0],
                         targets[2] - targets[1]]
                tol = max(abs(targets[-1] - entry), abs(entry), 1.0) * 1e-9
                if max(steps) - min(steps) > tol:
                    return (), ()
            return targets, weights
        except Exception:
            return (), ()

    declared = False
    for source in (snap, ladder):
        declared = declared or bool(source.get("targets") or source.get("weights"))
        targets, weights = _canonical(source)
        if targets:
            return list(targets), list(weights)
    if declared:
        return [], []

    try:
        final = float(getattr(candidate, "tp2", 0) or 0)
        if entry <= 0 or final <= 0:
            return [], []
        if ((direction == "LONG" and final <= entry)
                or (direction != "LONG" and final >= entry)):
            return [], []
        step = (final - entry) / 3.0
        return [entry + step, entry + 2.0 * step, final], list(EXIT_WEIGHTS)
    except Exception:
        return [], []


_RENDER_PLAN_METADATA_KEYS = (
    "target_ladder", "confirmed_snapshot", "entry_snapshot",
    "tool_entry_ts", "tool_right_ts", "tool_confirmation_ts",
    "tool_width_bars", "tool_geometry_schema",
    "original_sl", "publish_original_sl", "spot_stop", "spot_target",
)
_RENDER_PLAN_FIELDS = (
    "entry_zone_bottom", "entry_zone_top", "planned_entry", "sl", "tp1", "tp2",
    "trigger_timeframe",
)


def _capture_render_plan(candidate: SignalCandidate) -> dict:
    """Detach the executable plan before the pattern-geometry lock runs.

    ``render_identity`` predates the READY→CONFIRMED plan owner and historically
    contains alert-time scalar TPs/ladder fields.  It may restore pattern lines,
    but it may never overwrite the newer canonical execution snapshot.
    """
    md = getattr(candidate, "metadata", None)
    md = md if isinstance(md, dict) else {}
    return {
        "fields": {key: copy.deepcopy(getattr(candidate, key, None))
                   for key in _RENDER_PLAN_FIELDS},
        "metadata": {key: (key in md, copy.deepcopy(md.get(key)))
                     for key in _RENDER_PLAN_METADATA_KEYS},
    }


def _restore_render_plan(candidate: SignalCandidate, guard: dict) -> None:
    """Reassert the caller's plan after restoring immutable pattern geometry."""
    for key, value in (guard.get("fields") or {}).items():
        try:
            setattr(candidate, key, copy.deepcopy(value))
        except Exception:
            pass
    md = getattr(candidate, "metadata", None)
    md = md if isinstance(md, dict) else {}
    for key, item in (guard.get("metadata") or {}).items():
        present, value = item
        if present:
            md[key] = copy.deepcopy(value)
        else:
            md.pop(key, None)
    candidate.metadata = md


def _initial_tool_stop(candidate: SignalCandidate) -> float:
    """The frozen first stop that owns the red slab (never a trailing stop)."""
    md = getattr(candidate, "metadata", None)
    md = md if isinstance(md, dict) else {}
    snap = md.get("confirmed_snapshot")
    snap = snap if isinstance(snap, dict) else {}
    for value in (snap.get("sl"), md.get("original_sl"),
                  md.get("publish_original_sl"), getattr(candidate, "sl", 0)):
        try:
            price = float(value or 0)
            if price > 0:
                return price
        except Exception:
            continue
    return 0.0


def _timeline_x(index, ts_value, fallback: float) -> float:
    """Project one timestamp onto a candle axis without clamping to LIVE.

    Inside the tape we interpolate between the surrounding candle timestamps;
    outside it we extrapolate by the observed median interval.  Consequently a
    future right anchor remains in the blank strip at confirmation, and later
    candles actually pass through that same absolute time region.
    """
    stamp = tool_timestamp(ts_value)
    if stamp is None:
        return float(fallback)
    try:
        idx = pd.DatetimeIndex(pd.to_datetime(index, utc=True, errors="coerce"))
        idx = idx[~idx.isna()].tz_convert("UTC").tz_localize(None)
        if not len(idx):
            return float(fallback)
        if len(idx) == 1:
            return float(fallback)
        nanos = idx.asi8
        positive = np.diff(nanos)
        positive = positive[positive > 0]
        step_ns = float(np.median(positive)) if len(positive) else 1.0
        target = float(stamp.value)
        pos = int(np.searchsorted(nanos, int(stamp.value), side="left"))
        if pos <= 0:
            return (target - float(nanos[0])) / step_ns
        if pos >= len(nanos):
            return float(len(nanos) - 1) + (target - float(nanos[-1])) / step_ns
        if int(nanos[pos]) == int(stamp.value):
            return float(pos)
        lo, hi = float(nanos[pos - 1]), float(nanos[pos])
        if hi <= lo:
            return float(pos)
        return float(pos - 1) + (target - lo) / (hi - lo)
    except Exception:
        return float(fallback)


def _position_tool_x_bounds(candidate: SignalCandidate, index) -> tuple[float, float]:
    """Project confirmation bucket + preserved candle count onto ``index``.

    Candle x coordinates are centers.  Starting half a column before the
    confirmation bucket keeps that entire starting candle inside the tool (the
    edge attaches at the boundary with the prior candle).  Width is then added
    in display-candle columns, so ten 1H columns remain ten columns on 2H.
    """
    count = len(index)
    md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
    view = str(md.get("chart_view_tf")
               or getattr(candidate, "trigger_timeframe", "15m") or "15m").lower()
    left_ts, _right_ts = tool_time_anchors(
        candidate, persist=False, display_tf=view)
    width = float(tool_width_bars(candidate))
    center = _timeline_x(index, left_ts, float(count))
    left = float(center) - 0.5
    right = left + width
    if not (math.isfinite(left) and math.isfinite(right) and right > left):
        left = float(count) - 0.5
        return left, left + float(TOOL_FORWARD_BARS)
    return float(left), float(right)


def _render_plan_fingerprint(candidate: SignalCandidate) -> str:
    """Digest every material plan/evidence field that can change chart pixels."""
    try:
        payload = _stage_evidence(candidate, "render_cache")
        blob = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), default=str).encode("utf-8")
        return hashlib.sha256(blob).hexdigest()
    except Exception:
        # Entry/SL/scalars still keep the key safe when unusual evidence cannot
        # be serialized.  Never return the old signal-only identity.
        raw = repr((
            getattr(candidate, "planned_entry", 0), getattr(candidate, "sl", 0),
            getattr(candidate, "tp1", 0), getattr(candidate, "tp2", 0),
            getattr(candidate, "metadata", {}) or {},
        )).encode("utf-8", errors="replace")
        return hashlib.sha256(raw).hexdigest()


def _chart_cache_key(df: pd.DataFrame, candidate: SignalCandidate, confirmed: bool, mode: str = "") -> tuple:
    """Cache identity of a render — live tape *and frozen plan* are part of it.

    Round 13 added the forming close so an image could not freeze for a whole
    candle.  The production T211057 audit exposed the complementary defect: the
    same signal/frame key could reuse bytes rendered before its canonical third
    target existed.  Entry, stop, all targets/weights and geometry evidence now
    contribute one deterministic digest, so a two-target image can never answer
    a three-target plan.
    """
    try:
        _px_now = float(df["close"].iloc[-1])
        # R99q20: a tick smaller than one PIXEL of the window cannot change the
        # picture — quantise the key to the visible range's pixel step (800 px
        # panel) so a 0.01 % wiggle no longer re-renders the same chart.
        # VIVA_CHART_CACHE_PX=0 restores the exact-price key.
        _pxb = float(os.getenv("VIVA_CHART_CACHE_PX", "1") or 0)
        if _pxb > 0:
            try:
                _rng = float(df["high"].tail(60).max() - df["low"].tail(60).min())
            except Exception:
                _rng = 0.0
            _step = (_rng / 800.0) if _rng > 0 else max(abs(_px_now) * 1e-6, 1e-12)
            _last_px = int(round(_px_now / _step))
        else:
            _last_px = round(_px_now, 10)
    except Exception:
        _last_px = 0.0
    return (str(getattr(candidate, "signal_id", "")), (str(mode) or bool(confirmed)),
            str(df["timestamp"].iloc[-1]), len(df),
            str((candidate.metadata or {}).get("chart_view_tf") or ""),
            _render_plan_fingerprint(candidate), _last_px)


def _encode_png(png_bytes: bytes) -> bytes:
    """Losslessly optimize a true-colour PNG; indexed palettes are forbidden.

    Adaptive ``P`` mode reduced upload bytes but also collapsed the lemon→sky
    gradient, candle anti-aliasing and small logo into 256 shared colours.  The
    resulting production files had PNG colour type 3 even though the renderer
    authored RGB artwork.  Keep colour type 2 (RGB) end-to-end; optimization is
    lossless and may be disabled without changing pixels.
    """
    try:
        import io as _io
        from PIL import Image as _Im
        _im = _Im.open(_io.BytesIO(png_bytes)).convert("RGB")
        _out = _io.BytesIO()
        _im.save(_out, "PNG", optimize=True, compress_level=9)
        _new = _out.getvalue()
        # Both branches are true-colour.  Prefer the optimized stream when it is
        # smaller; otherwise emit a fresh RGB stream rather than an indexed
        # source that may have entered through a legacy artifact.
        if len(_new) <= len(png_bytes):
            return _new
        _out = _io.BytesIO()
        _im.save(_out, "PNG", compress_level=6)
        return _out.getvalue()
    except Exception:
        return png_bytes


def _chart_cache_get(key: tuple):
    return _CHART_CACHE.get(key)


def _chart_cache_set(key: tuple, val: bytes) -> None:
    _CHART_CACHE[key] = val
    # Railway RAM guard (Viva 09-17): PNGs are ~2MB each — keep only the last 6
    # (instant retries/mirrors reuse them); anything bigger risks an OOM kill.
    if len(_CHART_CACHE) > 6:
        for _k in list(_CHART_CACHE.keys())[:len(_CHART_CACHE) - 6]:
            _CHART_CACHE.pop(_k, None)



# ── R99q20 PATTERN-COMPLETENESS (Viva 10-16 evening: «کندل‌ها و وج از بالای وسط
# چارت وارد شده بودند … باید تعداد بیشتری کندل وارد چارت کرد … حتی اگر از بالا
# وارد می‌شه از گوشهٔ بالای سمت چپ وارد بشه تا اون پترن بهترین نما رو داشته باشه و
# کامل باشه»). Two module-level laws, unit-tested in
# tests/test_r99q20_zoom_log_laws.py — the painter only calls them:
#   anchors  — where the stored edges begin, in THIS frame's index space (by
#              pivot TIME, exactly like the painter's own touch circles; the
#              stored x0 is a detection-frame coordinate and must never be
#              offset into the render frame — that is how the widen no-opped).
#   y-lift   — the upper edge's own price at the VISIBLE LEFT EDGE, so the line
#              is on canvas from the first column (top-left corner entry), never
#              from the top border mid-frame. Same for a lower edge at the floor.
def pattern_frame_anchors(metadata, stamps) -> list:
    """Frame rows of every stored pivot (pattern ts0 + line points)."""
    out = []
    if stamps is None:
        return out
    try:
        _idx = pd.DatetimeIndex(pd.to_datetime(stamps))
    except Exception:
        try:
            _idx = pd.DatetimeIndex(stamps)
        except Exception:
            return out
    for _p in ((metadata or {}).get("render_patterns") or []):
        if not isinstance(_p, dict):
            continue
        _tss = []
        try:
            if _p.get("ts0"):
                _tss.append(str(_p["ts0"]))
        except Exception:
            pass
        for _q in (_p.get("pivots_ts") or []):
            if not isinstance(_q, dict):
                continue
            try:
                _ts = _q.get("ts") or _q.get("timestamp")
                if _ts:
                    _tss.append(str(_ts))
            except Exception:
                pass
        for _L in (_p.get("lines") or []):
            if not isinstance(_L, dict):
                continue
            for _q in (_L.get("points") or []):
                try:
                    _ts = _q.get("ts") or _q.get("timestamp")
                    if _ts:
                        _tss.append(str(_ts))
                except Exception:
                    pass
        for _ts in _tss:
            try:
                _r = int(_idx.searchsorted(pd.Timestamp(_ts)))
                if 0 <= _r <= len(_idx):
                    out.append(_r)
            except Exception:
                pass
    return out


from analysis.render_kit import line_y as line_y  # noqa: E402  (R99q20 lift law)


def pattern_window_lift(frame, draw_pats, fits9, x_left, cap_mult=8.0) -> tuple:
    """(top, bottom) prices the y-window must reach so every drawn edge starts
    ON canvas. Reads both the pattern edges and the r613 shell (the heavy pair
    the eye reads as the pattern); a line beyond cap_mult × ATR from the tape
    is far context and never crushes the candles."""
    try:
        _atr = float((frame["high"] - frame["low"]).tail(14).mean())
        _hi = float(frame["high"].max())
        _lo = float(frame["low"].min())
    except Exception:
        return (None, None)
    _cap = float(cap_mult or 0.0) * _atr
    tops, bots = [], []

    def _ylog(_mode, _s, _b, _x):
        return (10.0 ** (float(_s) * _x + float(_b))) if _mode == "log" \
            else (float(_s) * _x + float(_b))

    for _pat in (draw_pats or []):
        for _ln in (_pat.get("lines") or []):
            try:
                _side = str(_ln.get("side") or "").upper()
                _y = float(line_y(_ln, max(0.0, float(x_left))))
                if not math.isfinite(_y) or _y <= 0:
                    continue
                if _side in ("HIGH", "UPPER", ""):
                    if _atr > 0 and _y > _hi + _cap:
                        continue
                    tops.append(_y)
                else:
                    if _atr > 0 and _y < _lo - _cap:
                        continue
                    bots.append(_y)
            except Exception:
                continue
    try:
        for _ky, _f in list((fits9 or {}).items()):
            try:
                _y = float(_ylog(_f[2], _f[3], _f[4], max(0.0, float(x_left))))
                if not math.isfinite(_y) or _y <= 0:
                    continue
                _up = ("upper" in str(_ky)) or (str(_ky) == "high")
                if _up:
                    if _atr > 0 and _y > _hi + _cap:
                        continue
                    tops.append(_y)
                else:
                    if _atr > 0 and _y < _lo - _cap:
                        continue
                    bots.append(_y)
            except Exception:
                continue
    except Exception:
        pass
    return (max(tops) if tops else None, min(bots) if bots else None)


def _clean_render_frame(df: pd.DataFrame, window: int = 150) -> pd.DataFrame:
    """Viva 09-22/23: «یک‌سوم سمت چپ چارت کامل با کندلها بیاد مثل قبل».

    The left-third blank was EMPTY ROWS inside the render window: NaN rows
    (aggregation/pagination padding) and all-zero placeholder rows render as
    blank vertical strips in mplfinance — candles start mid-chart while every
    overlay assumes a full window. This guard drops them so the visible window
    is ALL candles, edge to edge (the designed blank stays on the RIGHT margin
    only)."""
    if df is None or df.empty:
        return df
    frame = df.tail(window).copy()
    frame = frame.dropna(subset=["open", "high", "low", "close"])
    for col in ("open", "high", "low", "close"):
        frame = frame[pd.to_numeric(frame[col], errors="coerce") > 0]
    # r57 (the WLD 3d blank chart): near-zero PLACEHOLDER candles (OHLC ≈
    # 1e-9, real volume) pass the >0 test, render invisible and crush the
    # axis. Any row 50× below the window's median close is dead data.
    # r58: WHEN dead rows are dropped, any frozen zoom of this signal is
    # STALE (it froze the crushed axis) — flagged so the renderer re-freezes
    # on the clean tape («چرا این چارت اینجوریه؟» never repeats).
    try:
        _med57 = float(pd.Series(frame["close"]).astype(float).median() or 0.0)
        if _med57 > 0:
            _keep57 = pd.to_numeric(frame["close"], errors="coerce") > 0.02 * _med57
            if not bool(_keep57.all()):
                _clean_render_frame.dropped_dead_rows = True
                frame = frame[_keep57]
            else:
                _clean_render_frame.dropped_dead_rows = False
        else:
            _clean_render_frame.dropped_dead_rows = False
    except Exception:
        _clean_render_frame.dropped_dead_rows = False
    # ── R64.6 LEADING-GAP CLIP (his 10-03 LTC/ARB 4h: the left third of the
    # chart was EMPTY while the axis kept its dates) — a history-store stitch
    # or a young symbol's sparse early tape puts an isolated island of rows
    # far before the dense tape begins. The island renders as blank space and
    # wastes half the canvas. Clip the frame to start AFTER the first big
    # time-gap — but only when that gap sits in the leading third (an interior
    # gap of a mature tape is market truth, never clipped).
    try:
        _ts64 = pd.to_datetime(frame["timestamp"])
        _gaps64 = _ts64.diff().dt.total_seconds()
        _med64 = float(_gaps64.median() or 0.0)
        if _med64 > 0 and len(frame) > 20:
            _bad64 = (_gaps64 > 2.5 * _med64).to_numpy()
            _bad64[0] = False
            if bool(_bad64.any()):
                _fb64 = int(np.argmax(_bad64))
                if 0 < _fb64 < max(4, len(frame) // 3):
                    _clean_render_frame.dropped_dead_rows = True
                    frame = frame.iloc[_fb64:].reset_index(drop=True)
    except Exception:
        pass
    # keep the renderer's contract: the frame is INDEXED by timestamp
    frame = frame.set_index("timestamp")
    frame.index = pd.DatetimeIndex(frame.index)
    return frame


def _r65_focus_window(df: pd.DataFrame, candidate, base_n: int,
                      confirmed: bool, max_n: Optional[int] = None) -> int:
    """R65 SMART ZOOM (Viva 10-02, verbatim: «زوم رو درست کن در تایم‌های ۱۵
    دقیقه و ۳۰ دقیقه و ۱ ساعته و ۲ ساعته … کندل ۱۹۰ تا ۲۱۰ تا کافیه اما زوم
    درست بشه بارها گفتم روی ارتفاع کندل‌ها دقت بشه»).

    The r52 law fixed the CANDLE COUNT; it never fixed what those candles do to
    the price panel. A 300-bar window that contains one old capitulation low
    drags the whole axis down — measured on the real tape (BTC 30m probe): the
    live block sat in the TOP 30% of the panel with candles filling 57%, i.e.
    exactly the «کندل‌ها ریز و بالا، پایین خالی» picture he keeps sending.

    The frame is now chosen by FOCUS, not by a constant: the union of
      • the recent block (last 60 closed bars — the action the trade lives on),
      • the drawn pattern's own anchors (never cut a shape mid-air), and
      • the trade tool (entry / stop / ladder) when the chart is confirmed
    is the SUBJECT of the picture, and the window is shortened (never below
    the floor, never past the earliest required anchor) until the subject owns
    ≥65% of the candle box. Candles stay hard bounds (r40); on a tape whose
    history is already tight the base count is returned untouched.
    """
    import math as _m
    try:
        n = int(min(base_n, len(df)))
        _hard_cap = int(min(max_n, len(df))) if max_n else int(n)
        if df is None or len(df) < 60:
            return int(base_n)
        md = getattr(candidate, "metadata", None) or {}
        w_full = df.tail(n).reset_index(drop=True)
        # ── the recent block ────────────────────────────────────────────────
        recent = w_full.tail(min(60, len(w_full)))
        f_lo = float(recent["low"].min())
        f_hi = float(recent["high"].max())
        for v in (getattr(candidate, "sl", 0), getattr(candidate, "entry_zone_bottom", 0),
                  getattr(candidate, "entry_zone_top", 0), getattr(candidate, "tp1", 0),
                  getattr(candidate, "tp2", 0)):
            try:
                v = float(v or 0)
                if v > 0 and _m.isfinite(v):
                    f_lo, f_hi = min(f_lo, v), max(f_hi, v)
            except Exception:
                pass
        if confirmed:
            for v in (((md.get("target_ladder") or {}).get("targets")) or []):
                try:
                    v = float(v or 0)
                    if v > 0 and _m.isfinite(v):
                        f_lo, f_hi = min(f_lo, v), max(f_hi, v)
                except Exception:
                    pass
        # ── earliest anchor that must stay in frame ─────────────────────────
        # (60 = the absolute floor; anchors may only RAISE it)
        need_n = 60
        try:
            ts_all = (pd.to_datetime(df["timestamp"]) if "timestamp" in df.columns
                      else pd.DatetimeIndex(pd.to_datetime(df.index)))
            anchors = []
            _g = md.get("break_line_geo") or {}
            if _g.get("a_ts"):
                anchors.append(str(_g["a_ts"]))
            for _geo in (md.get("pattern_geo") or {}).values():
                if isinstance(_geo, dict) and _geo.get("a_ts"):
                    anchors.append(str(_geo["a_ts"]))
            _idx_floor = None
            for _p in (md.get("render_patterns") or []):
                for _ln in (_p.get("lines") or []):
                    _p0 = _ln.get("points") or []
                    if _p0:
                        anchors.append(str(_p0[0].get("ts") or ""))
                    # R65: legacy / stuffed / zone-lane line dicts carry BAR
                    # INDICES instead of timestamps — a stored pattern may never
                    # be cut by the zoom, whatever way its start is recorded.
                    try:
                        _x0 = float(_ln.get("x0")) if _ln.get("x0") is not None else None
                        if _x0 is not None and _x0 >= 0:
                            _idx_floor = _x0 if _idx_floor is None else min(_idx_floor, _x0)
                    except Exception:
                        pass
            if _idx_floor is not None:
                need_n = max(need_n, int(len(df) - int(_idx_floor) + 3))
            for a in anchors:
                if not a:
                    continue
                try:
                    a0 = (pd.Timestamp(a).tz_convert("UTC").tz_localize(None)
                          if pd.Timestamp(a).tzinfo is not None else pd.Timestamp(a))
                    _idx = int((ts_all < a0).sum())
                    if _idx > 0:
                        need_n = max(need_n, len(df) - _idx + 3)
                except Exception:
                    continue
            # r37 ANCHOR LAW, kept: a stored pattern anchor may pull the
            # picture back up — but never past the DETECTION count (the engine
            # has no geometry older than that to draw anyway).
            _hard = int(max_n) if max_n else n
            # Viva TradingView Focus Law: Do NOT let a deep historical anchor blow up the candle window!
            need_n = min(max(need_n, 60), _hard)
        except Exception:
            need_n = min(n, int(max_n or n))
        if need_n >= _hard:
            return _hard
        # ── shorten while the subject is crushed by dead history ────────────
        floor_n = max(int(need_n), int(0.42 * n))
        step_n = max(int(n), int(need_n))
        while True:
            w = df.tail(step_n).reset_index(drop=True)
            c_lo, c_hi = float(w["low"].min()), float(w["high"].min())
            c_hi = float(w["high"].max())
            box = max(c_hi - c_lo, 1e-12)
            share = (min(c_hi, f_hi) - max(c_lo, f_lo)) / box
            if share >= 0.65 and step_n >= n:
                return int(step_n)
            if share >= 0.65:
                return int(step_n)
            if step_n <= floor_n:
                return int(min(step_n, _hard_cap))
            step_n = max(floor_n, int(step_n * 0.90))
    except Exception:
        return int(base_n)


def _r62_tool_fit_lookback(df: pd.DataFrame, candidate, lookback: int,
                           confirmed: bool) -> int:
    """R62-ARENA smart zoom, x side. Returns the bar count to render.

    The long/short tool (stop → farthest target) must own at least a third
    of the price panel (log space — the axis is always log, r57). When the
    full dictated window spans so much price that the tool is crushed, the
    OLDEST bars are dropped, down to 70% of the dictated count and never
    past the earliest stored pattern/break-line anchor (the pattern must stay
    whole on the canvas). Alert charts (no targets yet) keep the full count.
    """
    import math as _m
    lb = int(lookback)
    if df is None or len(df) < 40 or not confirmed:
        return lb
    md = getattr(candidate, "metadata", None) or {}
    try:
        levels = [float(candidate.sl or 0), float(candidate.entry_zone_bottom or 0),
                  float(candidate.entry_zone_top or 0)]
        levels += [float(v) for v in ((md.get("target_ladder") or {}).get("targets")
                                      or [candidate.tp1, candidate.tp2]) if v]
        levels = [v for v in levels if v and v > 0 and _m.isfinite(v)]
        if len(levels) < 2:
            return lb
        t_lo, t_hi = min(levels), max(levels)
        tool = _m.log(t_hi / t_lo)
        if tool <= 0:
            return lb
    except Exception:
        return lb
    # earliest anchor that must stay visible
    anchor_ts = []
    for key in ("break_line_geo",):
        g = md.get(key) or {}
        if g.get("a_ts"):
            anchor_ts.append(g["a_ts"])
    for g in ((md.get("pattern_geo") or {}).values()):
        if isinstance(g, dict) and g.get("a_ts"):
            anchor_ts.append(g["a_ts"])
    tail = df.tail(lb).reset_index(drop=("timestamp" in df.columns))
    try:
        ts = pd.to_datetime(tail["timestamp"] if "timestamp" in tail.columns else tail.index)
        ts = pd.DatetimeIndex(ts).tz_localize(None) if getattr(ts, "tz", None) else pd.DatetimeIndex(ts)
    except Exception:
        ts = None
    min_n = max(40, int(0.70 * lb))
    if ts is not None and anchor_ts:
        try:
            a0 = min(pd.Timestamp(str(a)).tz_localize(None) if pd.Timestamp(str(a)).tzinfo is None
                     else pd.Timestamp(str(a)).tz_convert("UTC").tz_localize(None) for a in anchor_ts)
            pos = int((ts < a0).sum())                 # bars before the anchor
            min_n = max(min_n, len(ts) - pos + 3)      # keep anchor + 3 bars of lead-in
        except Exception:
            pass
    min_n = min(min_n, lb)
    hi = tail["high"].astype(float).to_numpy()
    lo = tail["low"].astype(float).to_numpy()
    for n_try in range(len(tail), min_n - 1, -max(1, len(tail) // 30)):
        h = max(float(hi[-n_try:].max()), t_hi)
        l_ = min(float(lo[-n_try:].min()), t_lo)
        if l_ > 0 and tool / max(_m.log(h / l_), 1e-12) >= 0.33:
            return int(n_try)
    return int(min_n)


# ── R99q14: which SETUP owns this chart, and how many candles does its own
# engine ask for? (his law: «بر اساس انتخاب پترن در زوم درست» — the pattern
# selection decides the zoom, each setup by its own rule, floored at 90.)
_SETUP_CANDLE_MIN = int(str(os.getenv("VIVA_SETUP_CANDLE_MIN", "") or "").strip() or 90)
_SETUP_COUNT_FN = {
    "TECHCLASSIC": ("analysis.techclassic", "tc_candles_for"),
    "ALBROX": ("analysis.albrox", "albrox_candles_for"),
    "PINVAL": ("analysis.pinval", "pinval_candles_for"),
    "PINWALLQ": ("analysis.pinval", "pinval_candles_for"),
    "PINWALL": ("analysis.pinval", "pinval_candles_for"),
    "TLBREAK": ("analysis.tlbreak", "tlbreak_candles_for"),
}


def _setup_pattern_span(candidate) -> int:
    md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
    for k in ("pattern_span", "tc_pattern_span", "viva_pattern_span",
              "pinval_pattern_span", "tlbreak_pattern_span",
              "tlbreak_pattern_span_minutes"):
        try:
            v = int(md.get(k) or 0)
        except Exception:
            v = 0
        if v > 0:
            return v
    try:
        _pp = (md.get("render_patterns") or [])
        if _pp:
            _xs = []
            for _p in _pp:
                for _ln in (_p.get("lines") or []):
                    for _pt in (_ln.get("points") or []):
                        _xs.append(str(_pt.get("ts") or ""))
            if len(_xs) >= 2:
                _d = pd.to_datetime(pd.Series(_xs)).sort_values()
                _mins = (_d.iloc[-1] - _d.iloc[0]).total_seconds() / 60.0
                return int(_mins)
    except Exception:
        pass
    return 0


def _setup_chart_count(candidate, chart_tf: str, base: int, frame=None) -> int:
    """The chart window (bars) for a SETUP chart: the owning engine's own count
    for this TF and pattern span, floored at VIVA_SETUP_CANDLE_MIN (90), and
    never thinner than the pattern's own origin needs (his «هندسه باید دیده
    بشه» law). SPOT is not routed here (own R99q12 law)."""
    _base = int(base or 300)
    _md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
    _span = _setup_pattern_span(candidate)
    _pattern = str(_md.get("viva_pattern") or _md.get("pattern_type") or "")
    _own = 0
    _spec = _SETUP_COUNT_FN.get(str(getattr(candidate, "setup_code", "") or "").upper())
    if _spec:
        try:
            import importlib as _il14
            _fn = getattr(_il14.import_module(_spec[0]), _spec[1])
            _own = int(_fn(chart_tf, _span, _pattern) or 0)
        except Exception:
            _own = 0
    _want = max(int(_SETUP_CANDLE_MIN), _own, 0)
    # the pattern's own origin must be inside the picture: bars from the FIRST
    # pivot to now (never less than the law's floor)
    try:
        if frame is not None and len(frame) and _span > 0:
            try:
                from database.repository_v7 import TF_MINUTES as _TFM14
                _tfm = float(_TFM14.get(str(chart_tf).lower()) or 0) or 0.0
            except Exception:
                _tfm = 0.0
            if _tfm > 0:
                _bars = int(_span / _tfm) if _span > 60 else int(_span)
                _want = max(_want, min(len(frame), _bars + 24))
    except Exception:
        pass
    if frame is not None and len(frame):
        _want = min(_want, len(frame))
    # Open-ceiling framing: the selected structure and available context own
    # the picture.  The former 600-bar clamp could amputate an old major pivot.
    _floor = 90
    _want_open = max(_floor, _want, _base)
    if frame is not None and len(frame) and _want_open > len(frame):
        _want_open = len(frame)
    return max(_floor, _want_open)


def _smart_y_window(c_lo: float, c_hi: float, atr: float,
                    ov_lo: Optional[float] = None,
                    ov_hi: Optional[float] = None,
                    recent_lo: Optional[float] = None,
                    recent_hi: Optional[float] = None,
                    log_space: bool = False,
                    bars: int = 0,
                    candle_ranges=None) -> Optional[tuple]:
    """r37 SMART price zoom — «کندلها تا حد امکان در مرکز صفحه چارت قرار
    بگیرند … ابزار نصفه نیمه رسم میشه».

    r28 kept candles at 72% but CLIPPED overlays beyond 45% of the span per
    side — that is exactly the «نصفه ابزار» bug Viva re-reported 09-26 (TP
    pills sliced, stop line amputated). Stops are now hard-bounded
    (futures ≤2% / spot ≤10%) and ladders are TF-capped, so overlays can be
    included IN FULL. r37 rules:
      • the RECENT block (last ~40 bars) is CENTERED and owns ≥60% of the
        panel — dead history may pad, never shove (keeps the r32 LTC law);
      • entry/SL/TP/box overlays are included fully (the tool is never
        half-drawn any more);
      • a growth cap of max(base, 2.2× the full-frame span) still fights
        pathological far levels (the r28 DASH 13.3-vs-62 case stays dead).
    Returns (ylo, yhi) or None.

    r40 CHART-FILL (Viva 09-26, «زوم هوشمند رو کالیبره بکن»): the WHOLE
    rendered tape is a HARD bound now. The r37 base only guaranteed the
    recent-40 block, so early bars of a pumping frame rendered INVISIBLE
    below/above the window — the left half of the price panel looked EMPTY
    while volume painted full (SEI/POL 09-26). Candles may never be cut by
    the zoom; when volatility is high the axis simply grows (shorter
    candles) so the L/S tool still fits — nothing sticks out.
    """
    try:
        c_lo, c_hi = float(c_lo), float(c_hi)
    except Exception:
        return None
    if not (math.isfinite(c_lo) and math.isfinite(c_hi)) or c_hi <= c_lo:
        return None
    span = c_hi - c_lo
    mid = 0.5 * (c_lo + c_hi)
    try:
        _a = float(atr)
    except Exception:
        _a = 0.0
    if not (math.isfinite(_a) and _a > 0):
        _a = span / 10.0
    # the recent block is what the trade lives on — center THE IT
    r_lo = float(recent_lo) if (recent_lo is not None and math.isfinite(float(recent_lo))) else c_lo
    r_hi = float(recent_hi) if (recent_hi is not None and math.isfinite(float(recent_hi))) else c_hi
    r_hi = max(r_hi, r_lo)
    r_mid = 0.5 * (r_lo + r_hi)
    r_span = max(r_hi - r_lo, 1e-12)
    # R64: in log10 space the 2.5%-of-price floor is the constant log10(1.025)
    _pct_floor = math.log10(1.025) if log_space else 0.025 * mid
    base = max(r_span / 0.60, 4.0 * _a, _pct_floor, 0.35 * span)
    ylo, yhi = r_mid - 0.5 * base, r_mid + 0.5 * base
    # r37: overlays included IN FULL — the half-drawn tool is a bug, not style
    if ov_hi is not None and math.isfinite(float(ov_hi)) and float(ov_hi) > yhi:
        yhi = float(ov_hi)
    if ov_lo is not None and math.isfinite(float(ov_lo)) and float(ov_lo) < ylo:
        ylo = float(ov_lo)
    # r28 GROWTH CAP: a pathological far overlay (DASH 13.3 vs candles 55–65)
    # may NOT drag the axis to the basement — the window recenters on the
    # candle block and the far level is clipped. Nearby overlays (inside the
    # cap) stay included IN FULL (the r37 «tool never half-drawn» law).
    cap = max(base, 2.2 * span)
    if (yhi - ylo) > cap:
        ylo, yhi = r_mid - 0.5 * cap, r_mid + 0.5 * cap
    # the recent block itself may never be cut by the growth cap
    ylo = min(ylo, r_lo)
    yhi = max(yhi, r_hi)
    # r40 CHART-FILL: on the PICTURE frames (bars ≤ 220 = the dictated render
    # map) the whole tape is a HARD bound — an early candle may never fall
    # outside the window (the invisible-left-half bug). R64.1 (his 10-03
    # gallery «زوم بی منطق»): only on DEEP detection frames (bars > 220) the
    # tape bound is demoted to a SOFT far clip so dead history never drags
    # the axis; overlays stay IN FULL and the recent block never clips.
    _deep64 = int(bars or 0) > 220
    if _deep64:
        _reach64 = 2.6 * max(r_span, 4.0 * _a)
        _flo64 = max(c_lo, r_mid - _reach64)
        _fhi64 = min(c_hi, r_mid + _reach64)
        _flo64, _fhi64 = min(_flo64, r_lo), max(_fhi64, r_hi)
    else:
        _flo64, _fhi64 = c_lo, c_hi
    ylo = min(ylo, _flo64)
    yhi = max(yhi, _fhi64)
    yr = max(yhi - ylo, 1e-12)
    # r57 (Viva: «اگر ارتفاع کندلها بالاست در چارت کمی محور قیمت جمع بشه که
    # کندلهای کوتاه‌تر بشن و رسم ترندها و الگوها قشنگ‌تر دیده بشه»): a tall
    # candle block gets a TIGHT pad (less dead headroom → bigger pattern);
    # quiet tapes keep the roomy pad. (The 20% «scroll» pad of 10-06..10-11
    # violated this law and flattened every chart — retired.)
    # ── R99q14 CANDLE-HEIGHT LAW (Viva 10-15, verbatim: «راستی در چارت‌هایی که
    # می‌فرستم تعیین هوشمند ارتفاع کندل‌ها رعایت نشده، در ستاپ‌ها در همه
    # تایم‌فریم‌هاشون ارتفاع کندل‌ها نباید بیشتر ۷۰ درصد بشه»): the pane opens up
    # until no candle fills more than 70% of the price window and the TYPICAL
    # candle stays a readable share of it. Candles are never cut (r40 law) — the
    # axis simply grows, which is exactly what «محور جمع شه، کندل‌ها کوتاه‌تر بشن»
    # asked for, in the opposite direction (a spike may not flatten the tape).
    try:
        if candle_ranges is not None:
            _rr = np.asarray(candle_ranges, dtype=float)
            _rr = _rr[np.isfinite(_rr) & (_rr > 0)]
            if _rr.size >= 3:
                _max_r = float(np.percentile(_rr, 99.0))
                _med_r = float(np.median(_rr))
                _need = max(_max_r / 0.70, _med_r / 0.30)
                _cur = (yhi - 0.015 * yr) - (ylo - 0.05 * yr)
                _cur = max(_cur, yhi - ylo)
                if _need > _cur:
                    _mid14 = 0.5 * (yhi + ylo)
                    ylo, yhi = _mid14 - 0.5 * _need, _mid14 + 0.5 * _need
    except Exception as _ch14:
        print(f"candle-height law skipped: {_ch14}")
    # ── R99q14 ENVELOPE LAW (his 10-16 clarification, verbatim: «ارتفاع کندل‌های
    # اسپات … بیشتر از ۷۰ تا ۷۵ درصد نشه از کل ارتفاع چارت»): the WHOLE visible
    # candle block — not just the tallest candle — owns at most ~72% of the price
    # panel. The pane is the UNION of the current window and a ±72% environment
    # around the block's mid, so overlays keep their full-drawn guarantee (r37)
    # and nothing is ever cut (r40); only breathing room is added.
    try:
        # the block the window actually frames is the EFFECTIVE tape bound
        # (r64's soft far-clip on deep frames), never the raw full tape — else
        # a 900-bar history would blow the pane open again.
        _blk_lo, _blk_hi = float(min(_flo64, _fhi64)), float(max(_flo64, _fhi64))
        _env_need = (_blk_hi - _blk_lo) / 0.72
        _pane = yhi - ylo
        if _env_need > _pane:
            # grow about the EXISTING mid so the approved centering (r37) and
            # the full-drawn overlays (r37) and the never-cut tape (r40) all
            # survive untouched — only air is added.
            _env_mid = 0.5 * (yhi + ylo)
            ylo, yhi = _env_mid - 0.5 * _env_need, _env_mid + 0.5 * _env_need
    except Exception as _env14:
        print(f"envelope law skipped: {_env14}")
    # the r57 pad speaks the PRE-law span: the candle-height law above may only
    # OPEN the pane (more room), never re-shape the approved tight/roomy pads.
    if r_span >= 3.0 * _a:
        return ylo - 0.015 * yr, yhi + 0.025 * yr
    return ylo - 0.05 * yr, yhi + 0.06 * yr


def _infer_chart_tf(frame, candidate) -> str:
    """r44 (Viva 09-26, «هر چارتی تایم خودش رو باید بگیره»): the timeframe a
    chart STAMPS must be read from the tape actually passed to the renderer —
    never assumed from the trigger field. The median candle spacing maps onto
    the venue TF ladder; unknown/rare spacings (aggregated 3d/1w spot tapes)
    resolve against an extended map; anything still unknown falls back to the
    trigger TF. Fail-open everywhere."""
    base = str(getattr(candidate, "trigger_timeframe", "15m") or "15m").lower()
    try:
        # r52: the RENDER frame is index-by-timestamp (clean_render_frame
        # drops the column) — read the index when the column is absent, else
        # inference silently fell back to the trigger on EVERY real chart.
        if "timestamp" in getattr(frame, "columns", []):
            ts = pd.DatetimeIndex(pd.to_datetime(frame["timestamp"]))
        else:
            ts = pd.DatetimeIndex(pd.to_datetime(frame.index))
        if len(ts) >= 3:
            deltas = pd.Series(ts).diff().dt.total_seconds().div(60.0)
            deltas = deltas[deltas > 0]
            med = float(deltas.median()) if len(deltas) else 0.0
            if med > 0:
                try:
                    from database.repository_v7 import TF_MINUTES as _TFM44
                except Exception:
                    _TFM44 = {}
                ladder = {"1m": 1.0, "3m": 3.0, "5m": 5.0, "15m": 15.0, "30m": 30.0,
                          "1h": 60.0, "2h": 120.0, "4h": 240.0, "1d": 1440.0,
                          "3d": 4320.0, "1w": 10080.0}
                ladder.update({k: float(v) for k, v in (_TFM44 or {}).items()})
                best, _bd = base, float("inf")
                for _name, _mins in ladder.items():
                    _d = abs(float(_mins) - med)
                    if _d < _bd:
                        best, _bd = _name, _d
                if _bd <= 0.25 * med:
                    return best
    except Exception:
        pass
    return base


def _chart_tf_token(candidate, frame) -> str:
    """r44 — the on-chart TF stamp: the picture's OWN timeframe; when a
    no-tool-change / span step-up lifted the render above the trigger TF, the
    trigger rides in parentheses («1H (TRIG 15M)») so a member can tell the
    trigger TF from the displayed tape at one glance. On-chart text stays
    English (ledger law)."""
    trig = str(getattr(candidate, "trigger_timeframe", "") or "").upper()
    md = getattr(candidate, "metadata", None) or {}
    # r52 (SUI 09-28: a deep tape stamped «15M» because a stale chart_view_tf
    # outranked the picture): the TAPE decides first — metadata is only a
    # fallback when the frame's own spacing can't be read.
    drawn = str(_infer_chart_tf(frame, candidate)
                or md.get("chart_view_tf") or trig).upper()
    if not trig or drawn == trig:
        return drawn or trig
    return f"{drawn} (TRIG {trig})"


# Renderer fallback fitting is intentionally absent. Missing detector-owned
# geometry remains missing and chart-bearing publication fails closed.


def _count_incanvas_sloped_lines(fig) -> int:
    """Viva 10-11 honesty veto: how many VISIBLE sloped Line2D artists sit
    inside their own axes' canvas (figure-wide)? Horizontals (entry/stop/TP/
    necklines), verticals (wicks), dots and patches never count. Returns -1
    when the count itself errors (fail-open: never veto on doubt)."""
    try:
        import math
        n = 0
        for _ax in getattr(fig, "axes", []) or []:
            try:
                _xa, _xb = _ax.get_xlim()
                _ya, _yb = _ax.get_ylim()
            except Exception:
                continue
            _lox, _hix = (min(_xa, _xb), max(_xa, _xb))
            _loy, _hiy = (min(_ya, _yb), max(_ya, _yb))
            for _ln in getattr(_ax, "lines", []) or []:
                try:
                    if not _ln.get_visible():
                        continue
                    _xd = list(_ln.get_xdata())
                    _yd = list(_ln.get_ydata())
                    if len(_xd) < 2 or len(_yd) < 2:
                        continue
                    _x0, _x1 = float(_xd[0]), float(_xd[-1])
                    _y0, _y1 = float(_yd[0]), float(_yd[-1])
                    if not all(math.isfinite(v) for v in (_x0, _x1, _y0, _y1)):
                        continue
                    if abs(_x1 - _x0) < 1e-9:
                        continue                       # vertical: wicks
                    if abs((_y1 - _y0) / (_x1 - _x0)) < 1e-9:
                        continue                       # horizontal: tools
                    if max(_x0, _x1) < _lox or min(_x0, _x1) > _hix:
                        continue                       # off-canvas x
                    if max(_y0, _y1) < _loy or min(_y0, _y1) > _hiy:
                        continue                       # off-canvas y
                    n += 1
                except Exception:
                    continue
        return n
    except Exception:
        return -1


def _spot_atomic_geometry_frame(candidate: SignalCandidate,
                                df: pd.DataFrame) -> Optional[pd.DataFrame]:
    """Return the completed-candle evidence tape for a verified atomic quote.

    ``_materialize_lifecycle_event_snapshot`` appends one zero-volume quote row
    so the event price and timestamp are part of the immutable chart.  That row
    is not a completed candle and must not serve as the right-hand confirmation
    that turns the prior candle into a standard pivot.  Keep it in the drawing
    and local live-price checks; remove it only from the public pivot/envelope
    replay.  A marker without a row matching the persisted quote fails closed.
    """
    md = getattr(candidate, "metadata", None)
    md = md if isinstance(md, dict) else {}
    schema = str(md.get("chart_snapshot_schema") or "").strip().upper()
    if not schema.startswith("ATOMIC_EVENT_QUOTE"):
        return df
    try:
        if (df is None or len(df) < 3 or "timestamp" not in df.columns
                or not {"open", "high", "low", "close", "volume"}.issubset(df.columns)):
            return None
        quote = float(md.get("chart_snapshot_price") or 0.0)
        expected_at = pd.to_datetime(md.get("chart_snapshot_at"), utc=True,
                                     errors="coerce")
        actual_at = pd.to_datetime(df["timestamp"].iloc[-1], utc=True,
                                    errors="coerce")
        if (quote <= 0 or not math.isfinite(quote)
                or pd.isna(expected_at) or pd.isna(actual_at)
                or actual_at != expected_at):
            return None

        previous_close = float(df["close"].iloc[-2])
        row = df.iloc[-1]
        values = {
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
            "volume": float(row["volume"]),
        }
        if "turnover" in df.columns:
            values["turnover"] = float(row["turnover"])
        if not math.isfinite(previous_close) or previous_close <= 0:
            return None

        def _same(a, b):
            return (math.isfinite(float(a)) and math.isfinite(float(b))
                    and math.isclose(float(a), float(b), rel_tol=1e-10,
                                     abs_tol=1e-12))

        if (not _same(values["open"], previous_close)
                or not _same(values["high"], max(previous_close, quote))
                or not _same(values["low"], min(previous_close, quote))
                or not _same(values["close"], quote)
                or not _same(values["volume"], 0.0)
                or ("turnover" in values and not _same(values["turnover"], 0.0))):
            return None
        return df.iloc[:-1].copy().reset_index(drop=True)
    except Exception:
        return None


def _spot_alert_view(candidate: SignalCandidate, df: pd.DataFrame, tf: str):
    """R99q18 — THE SPOT CHART DRAWS THE ALERT'S OWN PATTERN.

    Viva 10-16 (verbatim): «در تایم‌فریم‌های اسپات بیشترشون هم هندسه خرابه هم
    توضیحات هم تشخیص پترن هم زوم خرابه هم ارتفاع ۷۲ درصد رعایت نشده». Root cause:
    the spot chart was re-detected by a SECOND engine (`engine_spot.analyze`),
    while the message spoke the LADDER's pattern — so a chart could announce a
    «Descending Channel» under a «کف دویل» alert, with geometry from neither the
    alert nor its stage. The chart now renders the alert's own render commands
    (the same lines the detection engine judged), and the stage decides whether a
    target box exists at all (his law: باکس فقط برای شکست).

    Returns the renderer's `a` dict, or None when the immutable command fails
    closed.  There is no chart-time redetection or second-engine fallback.
    """
    try:
        md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
        rps = [p for p in (md.get("render_patterns") or []) if isinstance(p, dict)]
        if (len(rps) != 1 or md.get("spot_macro")
                or str(md.get("spot_lane") or "LIVE").upper() == "MACRO"):
            return None
        primary = rps[0]
        try:
            from analysis.spot_adapter import (
                spot_local_geometry_contract, validate_spot_public_geometry,
            )
            _geometry_frame = _spot_atomic_geometry_frame(candidate, df)
            if _geometry_frame is None:
                return None
            geometry = validate_spot_public_geometry(primary, _geometry_frame)
            # Local freshness/distance is deliberately measured at the exact
            # event quote, while the public pivot law sees completed candles only.
            local = spot_local_geometry_contract(primary, df, tf)
            if not geometry.allowed or not local.allowed:
                return None
        except Exception:
            return None
        lines = [line for line in (primary.get("lines") or [])
                 if isinstance(line, dict)]
        if not lines or len(lines) != len(primary.get("lines") or []):
            return None
        from analysis.render_kit import line_y as _ly18
        import pandas as _pd18
        try:
            _stamps = _pd18.to_datetime(df["timestamp"])
        except Exception:
            _stamps = None

        def _row_of(_ts):
            try:
                if _stamps is None or _ts in (None, ""):
                    return None
                _t = _pd18.Timestamp(str(_ts))
                _i = int(_stamps.searchsorted(_t))
                return _i if 0 <= _i < len(df) else None
            except Exception:
                return None

        class _CmdLine:
            """The renderer's Line contract over a stored render command."""

            def __init__(self, cmd, side):
                self._c = cmd
                self.side = side
                _xs = []
                for _q in (cmd.get("points") or []):
                    try:
                        _r = _row_of(_q.get("ts") or _q.get("timestamp"))
                        if _r is not None:
                            _xs.append(_r)
                    except Exception:
                        pass
                _x0c = None
                try:
                    _x0c = int(cmd.get("x0")) if cmd.get("x0") is not None else None
                except Exception:
                    _x0c = None
                self.touches = tuple(sorted(set(_xs)))
                self.first_index = (min(_xs) if _xs
                                    else (_x0c if _x0c is not None else 0))
                self._x1c = None
                try:
                    self._x1c = int(cmd.get("x1")) if cmd.get("x1") is not None else None
                except Exception:
                    self._x1c = None
                self.slope = float(cmd.get("slope") or 0.0)
                self.intercept = float(cmd.get("intercept") or 0.0)

            def price_at(self, x):
                return float(_ly18(self._c, x))

            def at(self, x):
                try:
                    return math.log(max(self.price_at(x), 1e-12))
                except Exception:
                    return 0.0

        _up = _lo = None
        for L in lines:
            _side = str(L.get("side") or "").upper()
            _is_up = _side in ("HIGH", "UPPER", "")
            if _is_up and _up is None:
                _up = _CmdLine(L, "HIGH")
            elif (not _is_up) and _lo is None:
                _lo = _CmdLine(L, "LOW")
        if _up is None and _lo is None:
            return None
        _stage18 = str(md.get("spot_alert_stage") or "").upper()
        _side18 = str(md.get("spot_alert_side") or "").upper()
        _status18 = {"BREAK_UP": "BREAK_UP_CLOSED",
                     "BREAK_DOWN": "BREAK_DOWN_CLOSED",
                     "CLOSED_BREAK": "BREAK_UP_CLOSED",
                     "CONFIRM": "BREAK_UP_CLOSED"}.get(_stage18, "INSIDE")
        edge18 = "UPPER" if _side18 in ("HIGH", "UPPER") else (
            "LOWER" if _side18 in ("LOW", "LOWER") else
            ("UPPER" if str(getattr(candidate, "direction", "")).upper() == "LONG" else "LOWER"))
        _edge_ln = _up if edge18 == "UPPER" else _lo
        if _edge_ln is None:
            _edge_ln = _up or _lo
            edge18 = "UPPER" if _edge_ln is _up else "LOWER"
        _n18 = len(df) - 1
        try:
            _lvl18 = float(_edge_ln.price_at(_n18))
        except Exception:
            _lvl18 = float(getattr(candidate, "planned_entry", 0) or 0.0)
        _target18 = float(md.get("spot_box_target") or md.get("spot_box_top")
                          or md.get("spot_box_bottom") or 0.0)
        _dir_up18 = str(getattr(candidate, "direction", "")).upper() == "LONG"
        # Current lifecycle records intentionally keep spot_box_target=0 until
        # publication.  The restored pre-parallel renderer still needs the old
        # measured-move box on an ACTUAL closed break, so derive it only from
        # the alert-owned pair at LIVE—never by redetecting or touching candles.
        if _status18 != "INSIDE" and not (_target18 > 0) and _up and _lo:
            try:
                _upper18 = float(_up.price_at(_n18))
                _lower18 = float(_lo.price_at(_n18))
                _height18 = abs(_upper18 - _lower18)
                if _height18 > 0:
                    _target18 = (_lvl18 + _height18 if _dir_up18
                                 else max(_lvl18 * 0.05, _lvl18 - _height18))
            except Exception:
                _target18 = 0.0
        _target_ok18 = bool(_status18 != "INSIDE" and _target18 > 0
                            and ((_dir_up18 and _target18 > _lvl18)
                                 or ((not _dir_up18) and _target18 < _lvl18)))
        _x0s = [ln.first_index for ln in (_up, _lo) if ln is not None]
        _slug18 = str(primary.get("law_slug") or primary.get("type") or "")
        return {
            "engine": "SPOT", "tf": tf,
            "slug": _slug18,
            "name_slug": _slug18,
            "kind": "single_line" if len(lines) == 1 else "two_line",
            "upper": _up, "lower": _lo, "neckline": None,
            "x0": (min(_x0s) if _x0s else 0),
            "x1": _n18,
            "entry_side": edge18,
            "direction": "UP" if _dir_up18 else "DOWN",
            "breakout": {"edge": edge18, "status": _status18,
                         "quality": "OK", "event_index": None},
            "level": _lvl18,
            # his box law: باکس فقط برای شکست — a TOUCH/INSIDE stage must not
            # pass a target at all, or the renderer's box_drawn would paint a
            # break box under a TOUCH title.
            "target": (_target18 if _target_ok18 else None),
            "atr": float(md.get("atr") or 0.0),
            "alert_stage": _stage18,
        }
    except Exception as _e18:
        print(f"spot alert view skipped: {_e18}")
        return None


@_serialized_chart_render
def _renderer_cost_boundary(fn):
    """Attribute each expensive immutable chart render to its public lane."""
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with cost_span("renderer", lane="chart", operation=fn.__name__):
            return fn(*args, **kwargs)
    return wrapped


_KLINE_PROBE_STATE: dict = {"misses": 0, "paused_until": 0.0}


def _kline_probe_allowed() -> bool:
    return time.monotonic() >= float(_KLINE_PROBE_STATE.get("paused_until", 0.0))


def _kline_probe_result(ok: bool) -> None:
    """Circuit breaker for the forming-candle venue probe (2026-12-21):
    three consecutive misses pause the probe 5 minutes so a dead venue can
    never stall chart rendering (the synth fallback draws the live candle)."""
    state = _KLINE_PROBE_STATE
    if ok:
        state["misses"] = 0
        state["paused_until"] = 0.0
    else:
        state["misses"] = int(state.get("misses", 0)) + 1
        if state["misses"] >= 3:
            state["paused_until"] = time.monotonic() + 300.0
            state["misses"] = 0


@_renderer_cost_boundary
def _ensure_render_time_live_candle(frame: pd.DataFrame,
                                    candidate: SignalCandidate,
                                    *, interval: str,
                                    fetched: dict | None = None) -> pd.DataFrame:
    """Owner chart rule 2026-12-19 («قبلا در همه ستاپ‌ها داشتیم» — restore it
    UNIVERSALLY): every chart sent to every channel in every setup shows the
    REAL live candle at render time, tagged with the chart's own timeframe.

    Dialect-safe: works with ``timestamp`` or ``time`` frames; the candle step
    is inferred from the frame's own diffs so every timeframe tag is exact.
    If the last row is that timeframe's FORMING candle it is refit to the live
    price; otherwise the current slot's REAL candle is fetched from the venue
    (``get_klines(closed_only=False)``), falling back to a synthetic forming
    bar built from the live price (albrox LIVE-CANDLE-TOOL-ANCHOR style).
    The caller's frame is never mutated (render purity).
    """
    try:
        import pandas as pd
        if frame is None or getattr(frame, "empty", True) or len(frame) < 5:
            return frame
        time_col = ("timestamp" if "timestamp" in frame.columns
                    else ("time" if "time" in frame.columns else ""))
        if not time_col or "close" not in frame.columns:
            return frame
        live_price = float(_live_price_for_message(candidate, None) or 0.0)
        if live_price <= 0:
            # Owner 2026-12-21 («کندل لایو … کلوز کندل قبل نشون داده»): NEVER
            # fake the live candle with the last close — an unknown price
            # keeps the closed tape untouched instead of lying about LIVE.
            return frame

        def _ts_ms(value) -> int:
            """Timestamp in ms regardless of dialect (s / ms / us / ns)."""
            try:
                if hasattr(value, "value"):
                    n = int(value.value)
                else:
                    n = int(float(value))
            except Exception:
                return 0
            if n > 10**17:
                return n // 1_000_000
            if n > 10**14:
                return n // 1_000
            if n < 10**11:
                return n * 1000
            return n

        # Owner 2026-12-21 root cause: production frames carry DATETIME
        # timestamps (nanoseconds); the old int()/diffs math mixed ns with ms
        # so every production chart silently took the "refit last closed bar"
        # path and never built the real forming candle.  Normalize to ms.
        ts_vals = [_ts_ms(v) for v in frame[time_col].tolist()]
        diffs = sorted(b - a for a, b in zip(ts_vals, ts_vals[1:]) if b > a)
        step = int(diffs[len(diffs) // 2]) if diffs else 0
        if step <= 0:
            return frame
        last_ts_num = ts_vals[-1]
        if last_ts_num <= 0:
            return frame
        now_ms = int(time.time() * 1000)
        slot = now_ms - (now_ms % step)
        if slot <= last_ts_num:
            # The last row IS this timeframe's forming candle: refit its
            # close/high/low to the real live price at render time.
            out = frame.copy(deep=True)
            out.iloc[-1, out.columns.get_loc("close")] = live_price
            if "high" in out.columns:
                hi_c = out.columns.get_loc("high")
                out.iloc[-1, hi_c] = max(float(out.iloc[-1, hi_c]), live_price)
            if "low" in out.columns:
                lo_c = out.columns.get_loc("low")
                out.iloc[-1, lo_c] = min(float(out.iloc[-1, lo_c]), live_price)
            return out
        # New timeframe slot: take the venue's REAL forming candle when
        # fetchable, else synthesize it from the live price.
        row = None
        try:
            from data.fetcher import get_klines
            market = ("spot" if str((candidate.metadata or {}).get("market")
                                    or "").upper() == "SPOT" else "linear")
            tf = str(interval or "").strip() or {
                60_000: "1m", 300_000: "5m", 900_000: "15m", 1_800_000: "30m",
                3_600_000: "1h", 7_200_000: "2h", 14_400_000: "4h",
                21_600_000: "6h", 43_200_000: "12h", 86_400_000: "1d",
                259_200_000: "3d", 604_800_000: "1w",
            }.get(step, "")
            if (not tf or not _kline_probe_allowed()
                    or __import__("os").environ.get(
                        "HYPERMANY_LIVE_PRICE_NET", "1") == "0"):
                kfr = None
            else:
                kfr = get_klines(str(getattr(candidate, "symbol", "") or ""),
                                 tf, limit=3,
                                 closed_only=False, use_cache=True,
                                 category=market)
            if kfr is not None and not getattr(kfr, "empty", True):
                kcol = ("timestamp" if "timestamp" in kfr.columns
                        else ("time" if "time" in kfr.columns else ""))
                if kcol:
                    for _, krow in kfr.iterrows():
                        try:
                            if _ts_ms(krow[kcol]) == slot:
                                row = dict(krow)
                                break
                        except Exception:
                            continue
        except Exception:
            row = None
        _kline_probe_result(row is not None)
        if row is None:
            last = frame.iloc[-1]
            last_close = float(last.get("close") or 0.0)
            if last_close <= 0 or abs(live_price - last_close) / last_close > 0.35:
                return frame  # implausible jump — keep the closed tape
            row = dict(last)
            if str(frame[time_col].dtype).startswith("datetime64"):
                row[time_col] = pd.Timestamp(slot, unit="ms")
            else:
                row[time_col] = slot
            row["open"] = last_close
            row["high"] = max(last_close, live_price)
            row["low"] = min(last_close, live_price)
            for zero_col in ("volume", "turnover", "taker_buy_volume",
                             "taker_buy_turnover", "count", "quote_volume",
                             "taker_buy_quote_volume", "trades"):
                if zero_col in frame.columns:
                    row[zero_col] = 0.0
        # The close of a live candle must be the live price at render time.
        row["close"] = live_price
        try:
            if float(row.get("high") or 0.0) > 0:
                row["high"] = max(float(row["high"]), live_price)
            if float(row.get("low") or 0.0) > 0:
                row["low"] = min(float(row["low"]), live_price)
        except Exception:
            pass
        add = pd.DataFrame([{c: row.get(c) for c in frame.columns}])
        return pd.concat([frame, add], ignore_index=True)
    except Exception:
        try:
            import logging
            logging.getLogger(__name__).warning(
                "render_live_candle_failed", exc_info=True)
        except Exception:
            pass
        return frame


def generate_chart(df: pd.DataFrame, candidate: SignalCandidate, confirmed: bool = False,
                   preconfirm_tool: bool = False,
                   immutable_frame: bool = False) -> Optional[bytes]:
    # r61 CHART-DIET LAW (Viva 09-30: «چارت رو از اپلیکیشن فعلا حذف بکن ببینم
    # مصرف ریلوی پایینتر میاد»): one gate for every render in the product.
    # Off = every lane posts text-only; nothing upstream changes.
    if not bool(getattr(SETTINGS, "chart_enabled", True)):
        return None
    """Render a branded TradingView-inspired 1440×900 chart."""
    if df is None or df.empty:
        return None
    # Painter purity: every normalization, scratch key and stop-display clamp
    # happens on a render-only clone. The caller's alert-time geometry/metadata
    # is immutable and survives retries, destinations and later lifecycle stages
    # byte-for-byte.
    try:
        candidate = copy.deepcopy(candidate)
    except Exception:
        candidate = copy.copy(candidate)
        candidate.metadata = copy.deepcopy(getattr(candidate, "metadata", {}) or {})
    try:
        df = df.copy(deep=True)
    except Exception:
        pass
    # Owner rule 2026-12-19: the REAL live candle at render time belongs on
    # EVERY chart in EVERY setup, tagged with this chart's timeframe.
    df = _ensure_render_time_live_candle(
        df, candidate,
        interval=str((candidate.metadata or {}).get("timeframe")
                     or (candidate.metadata or {}).get("interval")
                     or (candidate.metadata or {}).get("trigger_timeframe") or ""),
        fetched=None)
    _cfm73 = bool(confirmed or preconfirm_tool)  # 10-10 READY-mode: a pre-confirm chart draws confirm-grade tools
    candidate = _final_stop_guard(candidate)
    # ── R99q19: the ALERT'S OWN geometry, snapshotted BEFORE any enrichment —
    # the later safety net (and the window refit) may write detected patterns
    # into the metadata mid-render; "the alert's own edges" must mean only what
    # the chain carried when the picture was asked for.
    try:
        _alert_geo99q19 = copy.deepcopy(
            (getattr(candidate, "metadata", None) or {}).get("render_patterns") or [])
    except Exception:
        _alert_geo99q19 = []
    # Persian labels (setup notes, spot charts) must shape correctly; the font
    # is bundled in assets/fonts and registered once per process.
    try:
        _fam = _fa_use_font()
        if _fam:
            import matplotlib as _mpl
            _mpl.rcParams["font.family"] = [_fam, "DejaVu Sans"]
    except Exception:
        pass
    # ── 10-11 hotfix (his missing-lines charts: QNT/UNI/DOGE/AAVE/ONDO drew
    # pivots but NO lines): spot DETECTION runs on tail(_spot_count) (300
    # bars for 4H) while the chart rendered the FULL bundle frame (340) —
    # G1 evaluated engine lines ~40 bars off, so steep lines flew off-chart
    # and shallow ones floated beside their pivots (probed + photographed).
    # R64's own law, enforced: chart ≡ scan window, BEFORE the live row
    # joins (appending first would shift every index by one).
    _is_spot = (str((candidate.metadata or {}).get("market")
                    or getattr(candidate, "market", "") or "").upper() == "SPOT"
                or bool((candidate.metadata or {}).get("is_spot")))
    if _is_spot and df is not None and not df.empty:
        try:
            from analysis.spot_engine import _spot_count as _sc73w
            _tf73w = str((candidate.metadata or {}).get("chart_view_tf")
                         or getattr(candidate, "trigger_timeframe", "") or "").lower()
            _n73w = int(_sc73w(_tf73w)) if _tf73w else 300
            _schema73w = str(
                (candidate.metadata or {}).get("chart_snapshot_schema") or "")
            # The detector owns N closed rows; an atomic lifecycle quote is a
            # distinct row N and therefore renders as N+1. tail(N) silently
            # deleted detector row zero and shifted every frozen line index.
            _render_n73w = (_n73w + 1 if _schema73w.startswith(
                "ATOMIC_EVENT_QUOTE") else _n73w)
            if _render_n73w > 0 and len(df) > _render_n73w:
                df = df.tail(_render_n73w).reset_index(drop=True)
        except Exception:
            pass
    # Ordinary interactive charts may append the venue's forming candle.  A
    # lifecycle stage artifact is evidence-bound to its persisted closed tape,
    # so network enrichment is forbidden for that render.
    if immutable_frame:
        _live_row = None
    else:
        df, _live_row = _frame_with_live_candle(df, candidate)
    # r37 (Viva 09-26, «اسپات ابزار لانگ و شورت نداره»): ONE early flag — the
    # whole futures trade-tool (fills, dashed TP guides, numbered pills, axis
    # tags, INFO box, bottom ledger) is skipped on spot; the chart keeps the
    # CryptoCave signature instead: clean tape + shape lines + ONE green box
    # above the shape's upper edge (no arrow).
    # Viva 09-17 cost ruling: one render per (alert, frame, state) — retries,
    # mirrors and cross-channel posts reuse the bytes from this cache. Round 13:
    # the state now includes the live price (see _chart_cache_key).
    _ck = _chart_cache_key(df, candidate, confirmed, "READY" if preconfirm_tool else "")
    _hit = _chart_cache_get(_ck)
    if _hit is not None:
        return _hit

    if _is_spot:
        # R99q — قانونِ تک‌رندر (Viva 10-15, verbatim: «این نشد اون… نداریم»):
        # اسپات دقیقاً یک مسیر رندر دارد — انجین واحد (engine_spot) + رندر واحد
        # (tools.render_spot_cryptocove، دیزاین قفل‌شدهٔ ENA). هیچ فالبکِ
        # زنجیره‌ای وجود ندارد: یا چارتِ درست، یا پیام بدون چارت (متن هرگز
        # قربانی نمی‌شود). رندرِ قدیمیِ spot_pattern_engine از مسیر حذف شد.
        try:
            from tools.render_spot_cryptocove import (render as _rs2,
                                                      pattern_title as _spt18)
            _tf2 = str((candidate.metadata or {}).get("chart_view_tf")
                       or getattr(candidate, "trigger_timeframe", "4h")).lower()
            # R99q18: the ALERT's own geometry owns the picture (same engine that
            # judged the stage), so title, lines, stage and zoom all agree with
            # the message. Missing/invalid commands fail closed; no chart-time
            # detector is allowed to invent a replacement.
            _a2 = _spot_alert_view(candidate, df, _tf2)
            _title18 = None
            if _a2:
                _title18 = _spt18(_a2.get("name_slug"))
            if _a2:
                _stage2 = str((candidate.metadata or {}).get("spot_alert_stage")
                              or candidate.status or "")
                # R99q30 (his 10-20): the entry/stop/target strip beside the
                # volume histogram. Display only — the detector already ruled.
                _trade30 = {}
                try:
                    _md30t = candidate.metadata if isinstance(candidate.metadata, dict) else {}
                    _tlad30, _tw30 = _render_ladder_plan(candidate)
                    _trade30 = {
                        "direction": str(getattr(candidate, "direction", "") or "LONG"),
                        "entry": float(getattr(candidate, "planned_entry", 0) or
                                       getattr(candidate, "entry_zone_top", 0) or 0),
                        "stop": float(getattr(candidate, "sl", 0) or 0),
                    }
                    for _i30t, _v30t in enumerate(list(_tlad30)[:3]):
                        _trade30[f"tp{_i30t + 1}"] = float(_v30t)
                    if not _tlad30:
                        _trade30["tp1"] = float(getattr(candidate, "tp1", 0) or 0)
                        _trade30["tp2"] = float(getattr(candidate, "tp2", 0) or 0)
                except Exception:
                    _trade30 = {}
                _spot_png = _rs2(df, _a2, None,
                                 symbol=str(getattr(candidate, "symbol", "")),
                                 stage=_stage2, title=(_title18 or ""),
                                 trade=_trade30 or None,
                                 uid=str((candidate.metadata or {}).get("public_code")
                                         or getattr(candidate, "signal_id", "") or ""))
                if _spot_png and len(_spot_png) > 1000:
                    _chart_cache_set(_ck, _spot_png)
                    return _spot_png
        except Exception as _spot_err:
            print(f"spot single render skipped: {_spot_err}")
        # «این نشد اون… نداریم»: نبودِ الگو/خطا → پیام متنی، هرگز رندر قدیمی.
        return b""
    # Always initialize chart-only price-axis tags before entering any render branch.
    # This is display state only and never affects setup detection or message format.
    _axis_tags: list = []
    # R99q33e: the bottom-right ledger now runs on WATCH cards too, and the
    # ladder used to be born INSIDE the confirmed tool block — an unconfirmed
    # chart raised UnboundLocalError and printed nothing. Born here, used by
    # both paths, identical values.
    ladder = (candidate.metadata or {}).get("target_ladder") or {}
    ladder_targets, ladder_weights = _render_ladder_plan(candidate)
    fig = None
    try:
        # Preserve enough history for real channel / wedge / range geometry;
        # the blank future panel is added separately, never by sacrificing bars.
        # Macro timeframes need LESS zoom: fewer, larger candles expose the
        # same structural swings traders see on daily/3D/weekly CryptoCove-style
        # charts. Lower TFs keep the denser view used for entries.
        _chart_tf = str((candidate.metadata or {}).get("chart_view_tf")
                        or getattr(candidate, "trigger_timeframe", "15m") or "15m").lower()
        # r52 (Viva 09-28, his EXACT CryptoCove candle dictation — «خودم بهت
        # میگم چند تا کندل»): 4h/8h → 140–200, 12h/1d → 170–250, 3d → 250–350,
        # 1w → 170–250 (mid-points below; frames with less history render
        # whatever exists). The window is a HARD CAP now: the r37 widen is
        # RETIRED — deep stored anchors older than the window are handled by
        # the r51 per-TF re-fit, and «نقطهٔ شروع زوم» must always show the
        # CryptoCove density, never a month of needle candles.
        _lookback = _CHART_CANDLE_COUNTS.get(_chart_tf, 300)
        # ── R99q14 SETUP-CHART CANDLE LAW (Viva 10-15, verbatim: «ستاپ‌ها هم از
        # ۱۲۰ به بالا باید باشه بر اساس انتخاب پترن در زوم درست … چارت‌ها اکثرا
        # نه هندسه دارن نه اینکه زوم درستی دارن»): a SETUP chart's window is the
        # OWNING setup's own count (its engine's `*_candles_for(tf, pattern_span,
        # pattern)` — the pattern selection drives the zoom), floored at
        # VIVA_SETUP_CANDLE_MIN (120) and widened to include the pattern origin.
        # SPOT keeps its own R99q12 law (handled below).
        if not _is_spot:
            try:
                _lookback = _setup_chart_count(candidate, _chart_tf, _lookback, df)
            except Exception as _lc14:
                print(f"setup candle count fallback: {_lc14}")
        # r37 (Viva 09-26, «ترندهای ماژور و مینور مهم اصلا دیده نمیشن و رسم
        # نمیشن»): the r33 identity pins a chain's geometry forever, but the
        # render window is re-cut per render — when the fetch returns fewer
        # bars than the stored anchors need, the lines clamp to x=0 and FLOAT
        # over empty space (SEI 09-26). Widen the window (bounded by the
        # fetched tape) so the stored anchors stay inside the picture.
        _stored37 = None
        try:
            from database.bot_kv import get_json as _gj37
            _stored37 = _gj37(f"render_identity:{candidate.signal_id}")
            # r52: the r37 window-WIDEN is retired (hard CryptoCove cap above).
            # The identity is still read: the safety-net below reuses it, and
            # anchors older than the window now go through the r51 per-TF
            # re-fit instead of stretching the zoom over a month of candles.
        except Exception:
            pass
        if _is_spot:
            # CryptoCove Spot Zoom Law: dynamically encompass the true macro peak.
            # R99q12 (his 10-15 verbatim on FIL 8h: «تعداد کندل ۵۰ تا است ..
            # کمه ... باید از ۱۲۵ باشه به بالا بر اساس پترن .. زیر ۱۰۰ خیلی»):
            # the frame can never be thinner than the 125-candle floor, and it
            # widens to include the pattern's own origin.
            try:
                from tools.render_spot_cryptocove import (spot_window_count as _spc12,
                                                          PAD_RIGHT_BARS as _pr12)
                _highs_all = df["high"].astype(float).to_numpy()
                _n_all = len(df)
                _search_lim = max(15, int(_n_all * 0.85))
                _peak_idx = int(np.argmax(_highs_all[:_search_lim]))
                _bars_from_peak = _n_all - _peak_idx
                _lookback = min(_n_all, max(180, _bars_from_peak + 25))
                try:
                    _md12 = candidate.metadata if isinstance(candidate.metadata, dict) else {}
                    _x0p12 = 0
                    for _k12 in ("spot_x0", "pattern_x0", "x0"):
                        try:
                            _x0p12 = int(_md12.get(_k12) or 0)
                        except Exception:
                            _x0p12 = 0
                        if _x0p12:
                            break
                    if not _x0p12:      # the drawn geometry's own origin
                        _xs12 = [int(L.get("x0") or 0)
                                 for _q12 in (_md12.get("render_patterns") or [])
                                 if isinstance(_q12, dict)
                                 for L in (_q12.get("lines") or [])
                                 if isinstance(L, dict)]
                        _x0p12 = min(_xs12) if _xs12 else 0
                    if _x0p12:
                        _lookback = max(_lookback, _spc12(_chart_tf, _x0p12, _n_all))
                except Exception:
                    pass
                _lookback = max(_lookback, min(_n_all, 125))   # the hard floor
            except Exception:
                _lookback = min(len(df), 320)
        else:
            _sm_agg_lb = bool((candidate.metadata or {}).get("smart_money_aggregate"))
            if _sm_agg_lb:
                try:
                    from smart_money.patterns import compute_smart_zoom_x_bars as _sm_x_bars
                    _lookback = int(_sm_x_bars(df, candidate.metadata, str(_chart_tf)))
                except Exception:
                    _lookback = min(len(df), 160)
            else:
                # Viva TradingView Focus Law: Frame non-spot charts strictly to the active structure (95-145 bars)
                try:
                    from analysis.candle_counts import render_count as _rc65
                    _rc_target = int(_rc65(str(_chart_tf), 110))
                    _lookback = _r65_focus_window(
                        df, candidate, _rc_target, bool(confirmed),
                        max_n=_rc_target)
                    _lookback = min(int(_lookback), _rc_target)
                except Exception:
                    _lookback = 110
        frame = _clean_render_frame(df, window=_lookback)
        if getattr(_clean_render_frame, "dropped_dead_rows", False):
            # r58: the frozen zoom was computed over dead data — discard it so
            # the r28 freeze rebuilds on the clean tape (WLD 3d stays fixed).
            try:
                (candidate.metadata or {}).pop("chart_zoom_frozen", None)
                from database.bot_kv import set_json as _sj58
                _sj58(f"zoom_freeze:{candidate.signal_id}", None)
            except Exception:
                pass
        # Geometry ownership is upstream of the renderer.  A previously frozen
        # identity may restore its exact commands here, but a missing/empty
        # detector payload is a real empty decision — never permission to run a
        # detector on the display window.  This also prevents first-render
        # zooming from choosing different pivots than the setup engine.
        try:
            _md0 = getattr(candidate, "metadata", None) or {}
            if not _md0.get("render_patterns") and not _md0.get("render_zones"):
                _stored33 = _stored37
                if isinstance(_stored33, dict):
                    candidate.metadata["render_patterns"] = _stored33.get("render_patterns") or []
                    candidate.metadata["render_zones"] = _stored33.get("render_zones") or []
        except Exception:
            pass
        # ── R63 SNAPSHOT-LOCK (Viva 10-01, verbatim): «اون کد یکتا باید اسنپ‌شات
        # بگیره از الگو و ترندش و تا پایان اون پوزیشن دیگه نباید نواحی جدید رسم
        # بشه یا ترندلاین روی پیوت‌های جدید امتداد پیدا کنه». The FIRST chart of
        # a code stamps its drawn geometry; every later chart of the SAME code
        # restores it (a later scan's re-fit can no longer extend a line or add
        # a zone). G1: a chain with trade lines paints ONLY the traded edges.
        _plan_guard63 = _capture_render_plan(candidate)
        try:
            from analysis.snapshot_lock import lock_render_geometry as _lock63
            _lock_res37 = _lock63(candidate, frame=frame)
            if os.getenv("VIVA_Q37_DEBUG"):
                print(f"[q37] lock={_lock_res37} sid={candidate.signal_id}")
        except Exception as _l63:
            print(f"R63 snapshot-lock warning: {_l63}")
        finally:
            # render_identity owns pattern/zone equations only. It may contain
            # legacy alert-time trade fields, but READY/CONFIRMED execution
            # state always wins after geometry restoration.
            _restore_render_plan(candidate, _plan_guard63)
        market_colors = _make_market_colors(
            mpf, str(getattr(candidate, "setup_code", "") or ""))
        style = mpf.make_mpf_style(
            marketcolors=market_colors,
            base_mpf_style="nightclouds",
            gridstyle=":",
            gridcolor=CHART_THEME["grid"],
            facecolor=CHART_THEME["panel"],
            figcolor=CHART_THEME["figure"],
            edgecolor=CHART_THEME["grid"],
            rc={
                "axes.labelcolor": CHART_THEME["muted"],
                "xtick.color": CHART_THEME["muted"],
                "ytick.color": CHART_THEME["muted"],
                "font.size": 8,
            },
        )
        fig, axes = mpf.plot(
            frame,
            type="candle",
            volume=True,
            style=style,
            returnfig=True,
            figsize=(15, 8.5),
            panel_ratios=(5.2, 1.05),
            update_width_config={"candle_linewidth": 0.72, "candle_width": 0.62, "volume_width": 0.62},
            datetime_format="%m-%d  %H:%M",
            xrotation=0,
            ylabel="",
            ylabel_lower="VOLUME",
            warn_too_much_data=500,
        )
        # ── SPOT charts are LOG-scale (Viva 09-22, verbatim: «اسپات لاگ‌اسکیل»).
        # The scale is applied AFTER mplfinance draws, so candles, zones, lines,
        # the ladder and the corner notes — all painted in DATA coordinates —
        # are re-projected through the log transform in one go. Volume stays
        # linear, and no futures chart is ever touched.
        if bool((candidate.metadata or {}).get("log_scale")):
            try:
                for _a9 in axes:
                    _pos9 = _a9.get_position()
                    _yl9 = list(_a9.get_ylim())
                    if _pos9.height > 0.30 and _yl9[0] > 0 and _yl9[1] > _yl9[0]:
                        _a9.set_yscale("log")
            except Exception as exc:
                print(f"Chart log-scale warning: {exc}")
        elif bool(getattr(SETTINGS, "chart_log_all", False)):
            # ── Viva 09-22 round 16 (his question, YES with a guard): log on
            # EVERY price panel — pivots/trendlines/zones fit the percent
            # reality better even on 1h–4h. When the visible span is tiny
            # (<3%) log and linear are identical, so linear stays (cleaner
            # ticks); anything non-positive (impossible for USDT pairs) also
            # stays linear.
            try:
                for _a9 in axes:
                    _pos9 = _a9.get_position()
                    _yl9 = list(_a9.get_ylim())
                    if (_pos9.height > 0.30 and _yl9[0] > 0
                            and _yl9[1] > _yl9[0]
                            and _yl9[1] / _yl9[0] > 1.03):
                        _a9.set_yscale("log")
                        _log_axis_decorate(_a9)
            except Exception as exc:
                print(f"Chart log-all warning: {exc}")
        # mplfinance creates manually positioned axes, so set the panel geometry
        # directly: wide price area, compact volume, and a small branded footer.
        # Wide candle-free future area: at 120dpi this is ~7cm from the last
        # candle to the price ladder, leaving every chart label readable.
        # Viva 09-23: «مثل چارت تریدینگ ویو کامل باشه» — the tape owns the
        # width; only a slim right margin stays for the price ladder.
        # ── R99q36a (his 10-20, verbatim: «پشت محور قیمت در چارت‌های ستاپ‌ها
        # مثل ایرادی که دور قبل برای اسپات گفتم حاشیه خالی گذاشتی که بیهوده
        # است و باید فضای نمودار اضافه بشه»). The panel stopped at 0.885 of the
        # figure; the column to its right carried nothing but the ladder — the
        # same dead white band he made me delete from spot. The tape now runs to
        # the canvas edge and the ladder is printed INSIDE it (ENA reference),
        # so the candles get that width back. The ledger and the value pills
        # anchor to the ladder's MEASURED left edge, never to a guessed x.
        price_position = [SETUP_PANEL_LEFT, 0.235, SETUP_PANEL_W, 0.665]
        volume_position = [SETUP_PANEL_LEFT, 0.085, SETUP_PANEL_W, 0.125]
        for index, chart_ax in enumerate(axes):
            chart_ax.set_position(price_position if index < 2 else volume_position)
            chart_ax.set_facecolor(CHART_THEME["panel"])
            chart_ax.grid(True, color=CHART_THEME["grid"], alpha=0.34, linewidth=0.65, linestyle=":")
            chart_ax.yaxis.tick_right()
            chart_ax.yaxis.set_label_position("right")
            chart_ax.tick_params(colors=CHART_THEME["muted"], labelsize=7.5)
            for spine in chart_ax.spines.values():
                spine.set_color(CHART_THEME["grid"])
                spine.set_alpha(0.55)

        ax = axes[0]
        # mplfinance otherwise applies its default blue histogram edge. Keep
        # volume borders in the same muted nude family as their fill.
        if len(axes) > 2:
            for bar in getattr(axes[2], "patches", []):
                face = bar.get_facecolor()
                bar.set_edgecolor(face)
                bar.set_linewidth(0.35)
        from matplotlib.ticker import NullFormatter as _NF
        for _price_ax in axes[:2]:
            _price_ax.yaxis.set_major_formatter(FuncFormatter(_axis_price))
            # log-scale minor ticks otherwise print scientific snippets (9×10¹)
            _price_ax.yaxis.set_minor_formatter(_NF())
        # ── Viva 09-23 («ستون‌های حجم خراب شده و کل محور زمانی نابود شده» +
        # «در کندل لایو حتماً تاریخ و ساعت مشخص باشه»): the time axis carries
        # REAL UTC dates — majors on UTC-day boundaries, plus a bold LIVE tag
        # under the youngest candle; the live PRICE gets a TV-style tag on the
        # price ladder; volume ticks go compact K/M with no scientific offset.
        # (registered BEFORE the volume try: the right-column registry must
        # exist on every path — chips/LIVE/pattern labels all reserve slots)
        _right_slots: List[float] = []
        _right_texts: List[Any] = []
        _right_specs: list = []      # (level, label, color) → pills built AFTER ylim finalize
        _tool_label_x = None         # fixed right anchor; never follows LIVE
        _vol_ax = axes[2]
        try:
            for _va in axes[2:]:
                _va.yaxis.offsetText.set_visible(False)
                _va.yaxis.offsetText.set_text("")
            _vol_ax = axes[2]
            def _fmt_vol(v, pos):
                v = float(v)
                if v >= 1e9: return f"{v / 1e9:.0f}B"
                if v >= 1e6: return f"{v / 1e6:.0f}M"
                if v >= 1e3: return f"{v / 1e3:.0f}K"
                return f"{v:.0f}"
            _vol_ax.yaxis.set_major_formatter(FuncFormatter(_fmt_vol))
            # mplfinance appends the ScalarFormatter offset («$10^{6}$») INTO
            # the ylabel — strip it; the K/M formatter already carries magnitude
            _vol_ax.set_ylabel("VOLUME")
        except Exception:
            pass
        _times = list(frame.index)
        def _fmt_time(x, pos):
            i = int(round(float(x)))
            if 0 <= i < len(_times):
                # r31 (Viva 09-26, «هنوز ساعت چارت روی محور زمان UTC است»):
                # axis ticks render in TEHRAN wall time (UTC+3:30, no DST).
                _tk = pd.Timestamp(_times[i])
                try:
                    if _tk.tzinfo is None:
                        _tk = _tk.tz_localize("UTC")
                    _tk = _tk.tz_convert("Asia/Tehran")
                except Exception:
                    pass
                return _tk.strftime("%m-%d\n%H:%M")
            return ""
        _day_ticks = []
        _seen_days = set()
        _min_gap = max(1, len(_times) // 9)
        _last_i = -10 ** 9
        for _i, _t in enumerate(_times):
            _d = pd.Timestamp(_t).date()
            if _d not in _seen_days and _i - _last_i >= _min_gap:
                _day_ticks.append(_i)
                _seen_days.add(_d)
                _last_i = _i
        # NOTE: the youngest candle does NOT get a tick — the dark LIVE stamp
        # (figure-level, below) IS its label; two labels would overlap.
        _vol_ax.set_xticks(_day_ticks)
        _vol_ax.xaxis.set_major_formatter(FuncFormatter(_fmt_time))
        # (مهر زمان لایو سطح فیگور کشیده می‌شود — بعد از قطعی‌شدن xlim؛ پایین فایل)
        # TV-style LIVE tag ON the in-panel label column (Viva 09-23/24: the
        # old x=1.0 anchor sat ON the price-axis numbers — «لیو روی اعداد»).
        try:
            _live_px = float(frame["close"].iloc[-1])
            if not _is_spot:
                # LIVE always owns one exact black tag ON the price axis.  The
                # slot reservation prevents tool pills from covering it; the
                # axis value itself is materialized after final y-framing.
                _right_slots.append(float(_live_px))
                _axis_tags.append((float(_live_px), _price(_live_px), "#000000"))
        except Exception as _exc:
            print(f"Chart live-price tag warning: {_exc}")
        ax.tick_params(
            axis="y",
            colors=CHART_THEME["text"],
            labelsize=9.0,
            labelright=True,
            right=True,
            pad=12,
            length=4,
            width=0.8,
        )
        # TradingView-like readable price ladder: measured major intervals,
        # light minor guides, precise plain-number formatting on the right.
        ax.yaxis.set_major_locator(MaxNLocator(nbins=8, min_n_ticks=6))
        if ax.get_yscale() == "linear":   # AutoMinorLocator is linear-only
            ax.yaxis.set_minor_locator(AutoMinorLocator(2))
        ax.grid(which="minor", axis="y", color=CHART_THEME["grid"], alpha=0.16, linewidth=0.45)
        ax.set_ylabel("")
        for label in ax.get_yticklabels():
            label.set_fontweight("bold")
        # mplfinance creates twin axes; keep only the primary price labels to
        # prevent dim duplicates on the right edge.
        if len(axes) > 1:
            axes[1].tick_params(axis="y", labelleft=False, labelright=False)
        if len(axes) > 3:
            axes[3].tick_params(axis="y", labelleft=False, labelright=False)
        # ── R99q36a: print the ladder INSIDE the panel. How far inside is
        # measured from the widest label the axis will actually render (BTC's
        # «81,766.50» is three times wider than a 0.07904) — a guessed pad is
        # what put digits on top of the tape on cheap symbols.
        _ladder_x0 = None
        try:
            from matplotlib import font_manager as _fm36
            _prop36 = _fm36.FontProperties(size=7.5)
            _rend36 = fig.canvas.get_renderer()
            _w36 = 0.0
            for _t36 in axes[0].get_yticklabels():
                _s36 = (_t36.get_text() or "").strip()
                if not _s36:
                    continue
                try:
                    _w36 = max(_w36, float(_rend36.get_text_width_height_descent(
                        _s36, _prop36, False)[0]))
                except Exception:
                    pass
            # R99q36g: the digits live in the white band, NOT on the tape — a
            # small positive pad, right-aligned inside the 3.5 % margin.
            _pad36 = 5.0
            for _price_ax in axes[:2]:
                _price_ax.tick_params(axis="y", labelsize=7.5, pad=_pad36)
            fig.canvas.draw()
            _rend36b = fig.canvas.get_renderer()
            _xs36 = [float(_t36.get_window_extent(_rend36b).x0)
                     for _t36 in axes[0].get_yticklabels()
                     if (_t36.get_text() or "").strip()]
            if _xs36:
                _ladder_x0 = min(_xs36) / float(fig.bbox.width)
        except Exception as _lad36:
            print(f"setup ladder warning: {_lad36}")
            for _price_ax in axes[:2]:
                _price_ax.tick_params(axis="y", labelsize=7.5, pad=-26)
        if _ladder_x0 is None:
            _ladder_x0 = SETUP_PANEL_RIGHT - 0.045

        count = len(frame)
        # 30–34 bars of blank future space keeps the last candle roughly seven
        # centimetres from the price ladder / labels on the 12-inch render.
        # ── Viva 09-23 (his marker on the probe chart): the huge reserved
        # future margin read as «یک سوم خالی» — HALVE it and let real
        # candles fill the reclaimed width (his reference charts keep
        # only a slim right margin for the pills).
        # ── R99q37b (his 10-20 15:20 — THE «یک آیدی، دو چارت» BUG) ───────
        # The blank strip was a FIXED 16–18 BARS. On a 60-bar window that is
        # 21 % of the panel, on a 130-bar window 11 % — and the paths do not
        # chop the same number of candles (analysis vs ready vs confirm, the
        # r65 focus window, a frozen zoom). So the SAME unique id came out
        # with a narrow strip on one card and a third of the panel empty on
        # the next: «یکی پر از کندل یکی تا آخر سفید». The strip is now a
        # constant FRACTION of the panel — screen space, never bar space.
        # 2026-12-04 adds a hard floor: >=18 future columns, which also leaves
        # sixteen clear box columns plus two price-axis guard columns.
        # Spot keeps its own window (R99q35 law, untouched).
        future = 45 if _is_spot else _setup_future_space_bars(count)
        # ── R99q37d (his 10-20 15:20, the proof he handed me: ONE unique id,
        # TWO charts minutes apart). q37b fixed the SIZE of the strip; this
        # fixes the WINDOW itself. The visible span (bars from the left edge
        # to the last candle) and the pad are stamped on the first card of a
        # chain and restored on every later card of the SAME id — analysis,
        # ready and confirm now draw the identical x geometry, and a later
        # update keeps that zoom while the tape advances into it. Spot keeps
        # its own R99q35 window and is exempt.
        _xfroz = None
        if not _is_spot:
            try:
                _mdx37 = candidate.metadata if isinstance(candidate.metadata, dict) else {}
                _fx37 = _mdx37.get("chart_x_frozen")
                if not (_fx37 and len(_fx37) == 2):
                    from database.bot_kv import get_json as _gjx37
                    _fx37 = _gjx37(f"zoom_freeze_x:{candidate.signal_id}")
                if _fx37 and len(_fx37) == 2:
                    _nv37 = int(float(_fx37[0])); _pd37 = int(float(_fx37[1]))
                    if 20 <= _nv37 <= 600 and 3 <= _pd37 <= 90:
                        # Upgrade old 8–17-column freezes without sacrificing a
                        # single historical candle: extend both total span and
                        # right pad by the same delta, so the frozen left edge is
                        # unchanged while the price axis moves right.
                        _safe_pd37 = _setup_future_space_bars(count, _pd37)
                        _safe_nv37 = _nv37 + max(0, _safe_pd37 - _pd37)
                        _xfroz = (_safe_nv37, _safe_pd37)
                        future = _safe_pd37
            except Exception:
                _xfroz = None
        # R99o/R99p (Viva 10-15, R99i-pattern consult): TC/ALBROX own their
        # windows (r65 widens the FRAME to the earliest stored anchor — a
        # far-major context line would hold the VIEW at 6 weeks; the view
        # follows the LEAD pattern's span instead) — the
        # shared count ignored tc_candles_for/tc_zoom_window (ZERO callers).
        # xlim only (coords intact, no remap); fail-open to shared behavior.
        _xlim99o = None
        if bool((candidate.metadata or {}).get("smart_money_aggregate")) and not _is_spot:
            # Smart Money already sliced ``frame`` to the exact calibrated
            # pattern span + left lead-in (so candle width, date ticks, and
            # future right strip stay balanced); keep the full slice visible.
            _xlim99o = (-1.0, float(count + future))
        try:
            _setup99o = str(getattr(candidate, "setup_code", "") or "").upper()
            # R99q v2 (his 10-15 «هر ستاپ در انجین خودش»): all FOUR setups own
            # their frame numbers — the other two are consulted here, never
            # copied from a sibling engine.
            if _xlim99o is None and _setup99o in ("TECHCLASSIC", "ALBROX", "TLBREAK", "PINVAL") \
                    and not _is_spot:
                if _setup99o == "TECHCLASSIC":
                    from analysis.techclassic import tc_candles_for as _tcc99o
                    from analysis.techclassic import tc_zoom_window as _tcz99o
                    _span99o = (candidate.metadata or {}).get("tc_pattern_span") or 0
                elif _setup99o == "ALBROX":
                    from analysis.albrox import albrox_candles_for as _tcc99o
                    from analysis.albrox import albrox_zoom_window as _tcz99o
                    _span99o = (candidate.metadata or {}).get("albrox_pattern_span") or 0
                elif _setup99o == "TLBREAK":
                    from analysis.tlbreak import tlbreak_candles_for as _tcc99o
                    from analysis.tlbreak import tlbreak_zoom_window as _tcz99o
                    _span99o = (candidate.metadata or {}).get(
                        "tlbreak_pattern_span",
                        (candidate.metadata or {}).get("tl_pattern_span")) or 0
                else:
                    from analysis.pinval import pinval_candles_for as _tcc99o
                    from analysis.pinval import pinval_zoom_window as _tcz99o
                    _md99p = (candidate.metadata or {})
                    _span99o = _md99p.get("pinval_pattern_span") or 0
                    if not _span99o:
                        # R99q9: PINVAL does not mint a span of its own — derive
                        # it from the drawn geometry (longest edge in view), so
                        # the frame stays honest («سقف با توجه ... ترندلاین»).
                        try:
                            _sp99p = [int(L.get("x1") or 0) - int(L.get("x0") or 0)
                                      for _q in (_md99p.get("render_patterns") or [])
                                      if isinstance(_q, dict)
                                      for L in (_q.get("lines") or [])
                                      if isinstance(L, dict)]
                            _span99o = max(_sp99p) if _sp99p else 0
                        except Exception:
                            _span99o = 0
                _tf99o = str(((candidate.metadata or {}).get("chart_view_tf")
                               or getattr(candidate, "trigger_timeframe", "")
                               or "15m")).lower()
                # R99q9: the pattern family rides along — a trendline/channel
                # earns a fuller frame (his «سقفش با توجه ... ترندلاین»).
                _pat99o = str((candidate.metadata or {}).get("render_htf_pattern")
                              or (candidate.metadata or {}).get("pattern_type")
                              or (candidate.metadata or {}).get("tl_pattern") or "")
                try:
                    _cnt99o = int(_tcc99o(_tf99o, _span99o, _pat99o) or 0)
                except TypeError:            # older 2-arg engines
                    _cnt99o = int(_tcc99o(_tf99o, _span99o) or 0)
                _n99o = int(count or 0)
                if _n99o > 10 and _cnt99o > 10:
                    _xlim99o = _tcz99o(_n99o, min(_cnt99o, _n99o))
                    # ── R99q20 PATTERN-COMPLETENESS ZOOM (his 10-16, verbatim:
                    # «کندل‌ها و وج از بالای وسط چارت وارد شده بودند .. در این
                    # مواقع باید تعداد بیشتری کندل وارد چارت کرد .. زوم رو طوری
                    # تنظیم کرد که … حتی اگر از بالا وارد می‌شه از گوشهٔ بالای
                    # سمت چپ وارد بشه تا اون پترن بهترین نما رو داشته باشه و
                    # کامل باشه»). LIT 1H (T700976): the wedge's first pivot sat
                    # 18 bars LEFT of the window edge, so the upper edge entered
                    # the picture mid-frame at the top border — a half pattern.
                    # Law: the window MUST contain every drawn edge's first
                    # anchor (+ a few candles of context); extra candles are
                    # added on the LEFT until the pattern stands whole.
                    try:
                        _off20 = int((candidate.metadata or {}).get("pattern_frame_offset") or 0)
                        _fb20 = int((candidate.metadata or {}).get("pattern_frame_bars") or 0)
                        if not _fb20:
                            _fb20 = max(0, _n99o + 1 - _off20) if _off20 else 0
                        # Anchors live by TIME, never by fit-space index (see
                        # pattern_frame_anchors): the stored x0/x1 belong to the
                        # DETECTION frame, while the painter maps pivot times
                        # against THIS frame — a fit-space offset lands in the
                        # wrong place and the widen silently no-ops.
                        try:
                            _stamps20 = frame["timestamp"] if "timestamp" in frame.columns \
                                else frame.index
                        except Exception:
                            _stamps20 = None
                        _anchors20 = pattern_frame_anchors(candidate.metadata, _stamps20)
                        if _anchors20:
                            _left20 = max(0, int(min(_anchors20)) - 6)
                            if _left20 < int(min(_xlim99o[0], _xlim99o[1])):
                                _xlim99o = (float(_left20),
                                            float(max(_xlim99o[0], _xlim99o[1])))
                                if os.getenv("VIVA_Q20_DEBUG"):
                                    print(f"[q20] window widened left: first anchor="
                                          f"{min(_anchors20)} -> from={_left20} "
                                          f"(span={int(_xlim99o[1] - _xlim99o[0])})")
                    except Exception as _e20:
                        if os.getenv("VIVA_Q20_DEBUG"):
                            print(f"[q20] widen skipped: {_e20}")
        except Exception:
            _xlim99o = None
        if _xfroz:
            # same id -> same window: the newest candle keeps its frozen pad
            _r37 = float(count + future)
            _l37 = max(-1.0, _r37 - float(_xfroz[0]))
            try:
                _anc37 = pattern_frame_anchors(
                    candidate.metadata,
                    frame["timestamp"] if "timestamp" in frame.columns else frame.index)
                if _anc37:
                    # a frozen window may never cut a drawn shape
                    _l37 = min(_l37, max(0.0, float(min(_anc37)) - 6.0))
            except Exception:
                pass
            for chart_ax in axes:
                chart_ax.set_xlim(_l37, _r37)
        else:
            for chart_ax in axes:
                if _xlim99o is not None:
                    chart_ax.set_xlim(_xlim99o[0], count + future)
                else:
                    chart_ax.set_xlim(-1, count + future)
        if _is_spot:
            try:
                _mid_y = math.sqrt(float(frame["low"].min()) * float(frame["high"].max()))
                ax.text(count * 0.46, _mid_y, f"{candidate.symbol}, {_chart_tf.upper()}",
                        color="#DDD7CA", fontsize=46, fontweight="bold",
                        ha="center", va="center", alpha=0.35, zorder=1)
            except Exception:
                pass

        # ── Viva 09-20 time-axis law ─────────────────────────────────────
        # Every drawing command that carried a timestamp is re-anchored to
        # THAT time on the current frame, so a tool drawn yesterday keeps the
        # same x-position today (no sliding). When a lifecycle render steps
        # up to a higher TF, `chart_tf_scale` converts trigger-TF slopes into
        # view-TF bars (price per bar is 4× larger on 1h than on 15m).
        _tfscale = float((candidate.metadata or {}).get("chart_tf_scale") or 1.0)
        if not math.isfinite(_tfscale) or _tfscale <= 0:
            _tfscale = 1.0

        def _anchored_x(ts_value, fallback: float) -> float:
            if not ts_value:
                return float(fallback)
            try:
                _x = float(np.searchsorted(frame.index,
                                           pd.Timestamp(str(ts_value))))
            except Exception:
                return float(fallback)
            return float(min(max(_x, 0.0), float(count)))

        # higher-context charts (TLBREAK 4h/1h or any 1d frame) render on a
        # log price axis so long-term trendline touches/breaks stay visible.
        notes = []
        md0 = candidate.metadata or {}
        _pin_owned_zone = pin_setup_owned_zone_contract(
            md0, getattr(candidate, "setup_code", ""))
        # ── Viva 09-22: the SPOT signature on the canvas corner — «لیبل spot
        # در چارت … و لیبل VIVA-SPOT-MON در پیام‌های اسپات فراموش نشه»
        if str(md0.get("market") or "").upper() == "SPOT":
            notes.append(("VIVA-SPOT-MON · SPOT", CHART_THEME["muted"]))
        # r57 (Viva: «چارت حتماً لگاریتمی باشه، در اسپات و فیوچرز»): the price
        # axis is LOG on EVERY chart of BOTH systems — no TF/span conditions
        # left. Percent-distance is what a trend/pattern eye needs.
        use_log = True
        if use_log:
            try:
                ax.set_yscale("log")
                # r52: locator + plain formatter + silent minors, one kit.
                _log_axis_decorate(ax)
            except Exception:
                use_log = False

        # The POI / entry box keeps its ORIGINAL time origin (stamped once at
        # alert time) and still extends into the candle-free margin — the
        # origin never slides right as candles print.
        # ── R99q36b ENTRY-BOX LAW (his 10-20, verbatim: «جای درست باکس ورود به
        # پوزیشن رو مقابل پنل ولوم نذاشتی میاد روی کندل ها»). The POI/ENTRY band
        # started 55 bars back — i.e. it hosed a third of the tape — because its
        # left edge was the tool anchor. The band now lives where he wants it:
        # in the candle-free strip opposite the volume panel (right of the live
        # candle), so it can never sit on a candle on any timeframe. The price
        # levels are unchanged; only the painted span moved.
        zone_start = int(_anchored_x((candidate.metadata or {}).get("tool_anchor_ts"),
                                     max(0, count - 55)))
        # Every box/rail ends on the dedicated sixteen-column boundary, never
        # on the price axis. The remaining columns are genuinely empty ladder
        # guard space rather than a box painted underneath the price labels.
        zone_end = _setup_box_right_x(count, float(count + future))
        zone_start = max(int(zone_start), int(count) - 1)
        if zone_start >= zone_end:
            zone_start = int(count) - 1
        # The drawn tool span (futures path) — computed here so that no zone or
        # area label ever lands on the tool.  Pure: no mutation of state.
        _tool_span38 = None
        try:
            if not _is_spot:
                _ts38, _te38 = _position_tool_x_bounds(candidate, frame.index)
                _te38_span = min(float(_te38), float(zone_end))
                if _te38_span > float(_ts38):
                    _tool_span38 = (float(_ts38), float(_te38_span))
        except Exception:
            _tool_span38 = None
        # r58: an update chart is analysis, not a trade — no POI/entry band
        # (Viva: «آپدیت‌ها هم با چارت زنده» + spot no-trade-tools r37), so its
        # chip can never sit on the live candles.
        if (candidate.metadata or {}).get("update_event") or _is_spot:
            zone_start = None  # CryptoCove Law: NO POI / DEMAND / ENTRY boxes on spot!
        # Viva Strict S/D Law: Never paint Demand above price or Supply below price!
        _cl_now = float(frame["close"].iloc[-1])
        _poi_mid = 0.5 * (float(candidate.entry_zone_bottom) + float(candidate.entry_zone_top))
        _effective_side = (pin_zone_presentation_bias(
            md0, getattr(candidate, "direction", ""), _poi_mid, _cl_now)
            if _pin_owned_zone else
            ("SUPPLY" if _poi_mid >= _cl_now else "DEMAND"))
        _dir_key = "SHORT" if _effective_side == "SUPPLY" else "LONG"
        _poi = str((candidate.metadata or {}).get("poi_type") or "").upper()
        _fam = _zone_family(_poi)
        _fill, _ztxt = ZONE_PALETTE.get((_fam, _dir_key), ZONE_PALETTE[("DEF", _dir_key)])
        zone_color, zone_text_color = (None, None) if zone_start is None else (_fill, _ztxt)
        _zone_tok = _effective_side
        zone_name = f"{_zone_tok}  ·  POI / ENTRY"
        if zone_start is None:
            zone_name = None
        if zone_start is not None:
            # R64.1d (his 10-03 NEAR/WLD: «باکس غول‌پیکر», «ارتفاع کندلا
            # زیاد شده»): the DRAWN POI box is capped at a trade-sized band —
            # max(1.6×ATR_chart, |entry−stop|) — anchored on the edge nearest
            # the live price. Detection math is untouched; this is draw-side.
            if not _pin_owned_zone:
                try:
                    _atz64 = float((frame["high"] - frame["low"]).tail(14).mean() or 0.0)
                    _zbz64, _ztz64 = float(candidate.entry_zone_bottom), float(candidate.entry_zone_top)
                    _capz64 = max(1.6 * _atz64, abs(float(candidate.planned_entry or _ztz64)
                                                    - float(candidate.sl or 0.0)),
                                  0.004 * float(candidate.planned_entry or _ztz64))
                    if _ztz64 - _zbz64 > _capz64 > 0:
                        _clz64 = float(frame["close"].iloc[-1])
                        if abs(_clz64 - _zbz64) <= abs(_ztz64 - _clz64):
                            _ztz64 = _zbz64 + _capz64
                        else:
                            _zbz64 = _ztz64 - _capz64
                        candidate.entry_zone_bottom, candidate.entry_zone_top = _zbz64, _ztz64
                except Exception:
                    pass
            ax.fill_between(
                [zone_start, zone_end],
                candidate.entry_zone_bottom,
                candidate.entry_zone_top,
                color=zone_color,
                alpha=0.26,
                zorder=1,
                linewidth=0,
            )
        # CHART-8 (Viva 09-16 night-3): zone NAMES live INSIDE their own box,
        # in a candle-free spot at the box right end / middle / left end —
        # never floating in mid-air, never over candles.  Only when every
        # in-box spot is occupied does the chip anchor to the box top edge.
        _zone_items = ([] if zone_start is None else
                       [{"x0": zone_start, "x1": zone_end,
                         "bottom": float(candidate.entry_zone_bottom),
                         "top": float(candidate.entry_zone_top),
                         "text": zone_name, "color": zone_text_color}])
        # CHART-8 unified kit: every setup stores detect→render commands in
        # metadata; the renderer obeys them (fallback: detect on this frame).
        # r35 CryptoCave-clean (defined HERE — the first use site; the FVG
        # gate below reuses it): spot charts draw no POI zone boxes.
        _spot_clean35 = str((candidate.metadata or {}).get("market") or "").upper() == "SPOT"
        _rz = (candidate.metadata or {}).get("render_zones")
        if _spot_clean35:
            _rz = []                    # CryptoCave-clean: no POI boxes on spot
        if _rz is None:
            try:
                from analysis.render_kit import detect_zones as _dz8
                _rz = _dz8(frame.reset_index(drop=True), candidate.direction,
                           float(candidate.entry_zone_bottom),
                           float(candidate.entry_zone_top))
            except Exception:
                _rz = []
        # Viva 09-22: «نواحی مهم، فقط مهم‌ترینهاش … باکس‌های عرضه و تقاضای مهم
        # در سقف‌ها و کف‌های مشخص» — the clutter box-stack becomes a diet: at
        # most two zones per side, chosen by importance = near the live price
        # AND tall (a real base/ceiling), never every imbalance on the tape.
        # r59.2 (Viva 09-29: «باکسها در هر تایم فریم باید ریفاین همون تایم
        # باشن» + his hand-drawn ONDO reference): stored zones came from the
        # DETECTION TF — the chart re-refines on ITS OWN tape, every time.
        _sm_zones_locked = bool(
            (candidate.metadata or {}).get("smart_money_aggregate")
            and (candidate.metadata or {}).get("smart_money_zones_locked")
        )
        _rz_list = [dict(z) for z in (_rz or []) if isinstance(z, dict)]
        if _rz_list and str(_chart_tf or "") and not _pin_owned_zone and not _sm_zones_locked:
            # r59.3 Railway-diet: the per-render refinement is MEMOIZED per
            # (candidate, tf, newest bar) — 28 update-charts per spot pass no
            # longer re-run a full zone detection on an unchanged tape.
            try:
                from analysis.render_kit import detect_zones as _dz59
                _zkey59 = (f"zrefine:{candidate.signal_id}:{_chart_tf}:"
                           f"{str(frame.index[-1])[:16]}")
                from database.bot_kv import get_json as _zg, set_json as _zs
                _zmem = _zg(_zkey59)
                if _zmem is None:
                    _zmem = _dz59(frame.reset_index(drop=True),
                                  candidate.direction,
                                  float(candidate.entry_zone_bottom),
                                  float(candidate.entry_zone_top)) or []
                    _zs(_zkey59, _zmem)
                _rz_list = list(_zmem)
            except Exception:
                pass
        # ── R99q31c SAME-TF ZONE REFINEMENT (his 10-20: «اصلا نمی‌خوام یک زون
        # تایم یا تایم‌های بالاتر بیاد توی تایم‌های کوچیک‌تر ... هر تایم پایین‌تر
        # که میاد ریفاین بشه ... نه اینکه یه باکس خیلی عریض بپره وسط چارت»).
        # A stored zone carries the DETECTION frame's bar INDEX; painting that
        # on a 15m chart puts a 16×-too-wide band mid-canvas. Every zone is now
        # re-anchored by TIME and its edges re-measured from THIS frame's tape.
        # Fail-open: any problem leaves the list exactly as it was.
        try:
            from analysis.zone_refine import prepare_zones as _pz31, zone_report as _zr31
            if _rz_list and not _pin_owned_zone and not _sm_zones_locked:
                _rz_new31 = _pz31(_rz_list, frame.reset_index(drop=True))
                if _rz_new31:
                    _rz_list = _rz_new31
                    if os.getenv("VIVA_ZONE_DEBUG"):
                        print(f"[q31 zones] {_zr31(_rz_list)} tf={_chart_tf}")
        except Exception as _z31e:
            print(f"zone refine skipped: {_z31e}")
        # r59.2 TARGET LAW: a LONG trades UP → the ≤2 nearest zones ABOVE the
        # live price are its probable final targets (his «اونجا خودش میشه
        # تارگت احتمالی نهایی»); a SHORT mirrors below. Marked in the margin.
        try:
            _clT = float(frame["close"].iloc[-1])
            _tgt_above = sorted([z for z in _rz_list
                                 if float(z.get("bottom", 0)) > _clT],
                                key=lambda z: float(z["bottom"]))
            _tgt_below = sorted([z for z in _rz_list
                                 if float(z.get("top", 0)) < _clT],
                                key=lambda z: -float(z["top"]))
            _target_zone_ids = set()
            _tgt_cap = 3 if _sm_zones_locked else 2
            if str(candidate.direction).upper() == "LONG":
                _target_zone_ids = {id(z) for z in _tgt_above[:_tgt_cap]}
            elif str(candidate.direction).upper() == "SHORT":
                _target_zone_ids = {id(z) for z in _tgt_below[:_tgt_cap]}
        except Exception:
            _target_zone_ids = set()
        _clean_zone_view = str(os.getenv("CHART_CLEAN_ZONES", "1")).strip().lower() \
            in {"1", "true", "on", "yes"}
        if _rz_list:
            _live8z = float(frame["close"].iloc[-1])
            # Final diet is genuinely PER SIDE: two supply boxes above plus two
            # demand boxes below.  A combined [:2] silently deleted one whole
            # side whenever its nearest boxes happened to rank third/fourth.
            if _sm_zones_locked:
                _rz_list = _select_render_zones(_rz_list, _live8z, per_side=3)
            else:
                _rz_list = _select_render_zones(_rz_list, _live8z, per_side=2)
            _cl_now_z = float(frame["close"].iloc[-1])
            if not _pin_owned_zone:
                for _z8 in _rz_list:
                    _z8["bias"] = "SUPPLY" if float(
                        _z8.get("bottom", _z8.get("lo", 0))) >= _cl_now_z else "DEMAND"
        # ── r60.4 THE box law (Viva 09-30, verbatim): «فقط ساپلای و دیمندِ
        # همون تایم. اگر در چارت تریگر وجود داره رسم بشه» — ONLY trigger-TF
        # (refined) boxes render. A giant 1–2-TF-higher box on a 15m chart
        # (his BTC case) is noise; the higher-TF inventory feeds the TP/stop
        # anchor in pattern_engine when the trigger TF shows nothing — it is
        # a CALCULATION input, never a drawing.
        for _z in _rz_list:
            # timestamp-anchored when the zone carries its origin time (every
            # zone detected since 09-20 does); legacy rows keep the old rule.
            if _z.get("ts0"):
                _x0 = max(0, int(_anchored_x(_z.get("ts0"), zone_start)) - 2)
            else:
                _x0 = max(zone_start, int(_z.get("x0", zone_start)) - 2)
            _x0 = _zone_left_edge(zone_end, _x0)
            _bias8 = _z.get("bias") or ("DEMAND" if _dir_key == "LONG" else "SUPPLY")
            _fam8 = _zone_family(_z.get("kind", ""))
            _zb9, _zt9 = float(_z["bottom"]), float(_z["top"])
            # R64.1d: same drawn-band cap as the POI box — clamp BEFORE the
            # side/legend decision so labels always describe the drawn band.
            if not _pin_owned_zone:
                try:
                    _atz9 = float((frame["high"] - frame["low"]).tail(14).mean() or 0.0)
                    _capz9 = max(1.6 * _atz9, 0.004 * max(_zt9, 1e-12))
                    if _zt9 - _zb9 > _capz9 > 0:
                        _clz9 = float(frame["close"].iloc[-1])
                        if abs(_clz9 - _zb9) <= abs(_zt9 - _clz9):
                            _zt9 = _zb9 + _capz9
                        else:
                            _zb9 = _zt9 - _capz9
                except Exception:
                    pass
            _cl9z = float(frame["close"].iloc[-1])
            _away9 = (_zb9 > _cl9z) or (_zt9 < _cl9z)
            if _away9:
                # r59: a zone ABOVE or BELOW the price is a faint guide —
                # red family above, green family below, one shade per kind;
                # NO border (fill only) and the NAME lives in the right-hand
                # notes margin like a legend, never on the candles.
                _side9 = "above" if _zb9 > _cl9z else "below"
                _f8 = _t8 = _ZONE_SHADES[_side9].get(_fam8, _ZONE_SHADES[_side9]["SR"])
            else:
                _f8, _t8 = ZONE_PALETTE[("SR", _bias8 if _bias8 in ("SUPPLY", "DEMAND")
                                         else ("DEMAND" if _dir_key == "LONG" else "SUPPLY"))]
                if (_fam8, _dir_key) in ZONE_PALETTE and _fam8 != "DEF":
                    _f8, _t8 = ZONE_PALETTE[(_fam8, _dir_key)]
            ax.fill_between([_x0, zone_end], _zb9, _zt9, color=_f8,
                            alpha=0.10 if _clean_zone_view else 0.16,
                            linewidth=0, zorder=1)
            if _away9:
                _lbl9 = str(_z.get("kind") or "")
                if id(_z) in _target_zone_ids:
                    # r59.2: the trade's probable final target box
                    # R99k: diamond glyph (DejaVu-safe; the emoji drew tofu).
                    _lbl9 = ("◆ TARGET · " + _lbl9) if _dir_key == "LONG" \
                        else ("◆ TARGET · " + _lbl9)
                # ── R99q38h (his 10-21: «هیچ لیبل و برچسبی نباید روی کندل‌ها و
                # هیستوگرام و قیمت‌ها رو بپوشونه»): the TARGET tag used to be
                # centred in the future strip, so on a short strip it landed
                # over the live candles. It now sits at the RIGHT end of its
                # own box, hard against the price ladder — always in the empty
                # strip, never on a candle.  R99q38a: it must never land on
                # the Long/Short tool either — the label is dropped when its
                # x-range overlaps the drawn tool span (the zone fill stays).
                _lbl_wb9 = 1.4 + 0.52 * len(str(_lbl9))
                _lbl_x0 = float(zone_end) - 0.35 - _lbl_wb9
                _lbl_ok = True
                if _tool_span38 is not None:
                    _lbl_ok = bool(float(zone_end) - 0.35 < _tool_span38[0]
                                   or _lbl_x0 > _tool_span38[1])
                if _lbl_ok:
                    ax.text(zone_end - 0.35, 0.5 * (_zb9 + _zt9),
                            _lbl9, color=_t8, fontsize=6.5,
                            va="center", ha="right", fontweight="bold", zorder=12,
                            bbox={"boxstyle": "round,pad=0.24",
                                  "facecolor": CHART_THEME["panel"],
                                  "edgecolor": "none", "alpha": 0.82})
            else:
                _zone_items.append({"x0": float(_x0), "x1": float(zone_end),
                                    "bottom": _zb9, "top": _zt9,
                                    "text": str(_z.get("kind") or ""),
                                    "color": _t8})
        _yr9 = max(float(frame["high"].max()) - float(frame["low"].min()), 1e-9)
        _hi9 = frame["high"].to_numpy(float)
        _lo9 = frame["low"].to_numpy(float)
        _n9 = int(len(frame))

        _chip_taken: list = []

        def _place_in_box(_it):
            _wb = 1.4 + 0.52 * len(_it["text"])
            _mid = 0.5 * (_it["bottom"] + _it["top"])
            _hh = max(0.35 * (_it["top"] - _it["bottom"]), 0.015 * _yr9)
            _x0, _x1 = _it["x0"], min(_it["x1"], _n9 - 0.2)
            for _cx in (_x1 - _wb - 0.6, 0.5 * (_x0 + _x1) - _wb * 0.5,
                        _x0 + 0.6):
                _cx = min(max(_cx, 0.0), max(0.0, _n9 - _wb - 0.2))
                _a, _b = int(_cx), int(min(_n9, _cx + _wb + 1))
                if _b <= _a:
                    continue
                if not np.any((_hi9[_a:_b] >= _mid - _hh) &
                              (_lo9[_a:_b] <= _mid + _hh)):
                    if any((abs(_mid - _ty) < 0.030 * _yr9)
                           and (_cx < _tx1 + 1.0) and (_cx + _wb + 1.0 > _tx0)
                           for _tx0, _tx1, _ty in _chip_taken):
                        continue   # a sibling chip already lives here (FLIP↔DEMAND)
                    return _cx, _mid, "center"
            return None

        # Viva 09-23 polish («FLIP↔DEMAND overlap»): one occupancy registry for
        # every placed zone chip — an in-box spot that would touch an already
        # drawn chip (FLIP over DEMAND POI, etc.) is rejected, so the chip
        # falls through to the staggered top-edge anchors instead.
        _anchored = []
        # r57 (Viva: «روی کندلها اصلاً لیبل‌های نواحی نیاد — تنظیم هوشمند در
        # جای خالی»): zone chips are DEFERRED to after the FINAL y-zoom — the
        # old in-render placement measured clearance against the pre-zoom
        # range, so the r28/r37 smart zoom could then drag candles UNDER an
        # already-placed chip. Placement now runs against the final window:
        # in-box → walk-up → SKY slot, always a candle-free band.
        _deferred_chips: list = []
        for _it in _zone_items:
            _spot = _place_in_box(_it)
            if _spot:
                _deferred_chips.append({"x": float(_spot[0]), "y": float(_spot[1]),
                                        "text": _it["text"], "color": _it["color"],
                                        "va": _spot[2], "alpha": 1.0})
            else:
                _anchored.append(_it)
        # fallback: chip anchored to the box TOP edge at its left end
        _anchored.sort(key=lambda _it: -_it["top"])
        _prev9 = None
        for _it in _anchored:
            _y9 = float(_it["top"])
            if _prev9 is not None and _prev9 - _y9 < 0.035 * _yr9:
                _y9 = _prev9 - 0.035 * _yr9
            # r29c (Viva 09-25, «نوشته‌ها روی کندلها می‌افته»): the top-edge
            # fallback used to stack chips straight over the tape. Walk the
            # chip UP in slot steps until its band is clear of the candle
            # envelope across its own x-range (the in-box chooser already
            # does this; now the fallback obeys the same law).
            _wb9 = 1.4 + 0.52 * len(_it["text"])
            _a9 = int(max(0, float(_it["x0"])))
            _b9 = int(min(_n9, float(_it["x0"]) + _wb9 + 1))
            if _b9 > _a9:
                for _try9 in range(8):
                    if not np.any((_hi9[_a9:_b9] >= _y9 - 0.012 * _yr9)
                                  & (_lo9[_a9:_b9] <= _y9 + 0.012 * _yr9)):
                        break
                    _y9 += 0.035 * _yr9
            _prev9 = _y9
            _deferred_chips.append({"x": float(_it["x0"]) + 0.6, "y": float(_y9),
                                    "text": _it["text"], "color": _it["color"],
                                    "va": "bottom", "alpha": 0.78})
        _chip_ys8 = []
        for _bl8 in ((candidate.metadata or {}).get("brooks_labels") or []):
            notes.append((str(_bl8), CHART_THEME["muted"]))
        _htfp = (candidate.metadata or {}).get("render_htf_pattern")
        if _htfp:
            # ── 10-12 STALE-BAR PACK (F7): the pill cited a hardcoded «4H»
            # while htf_df can be 1h (or anything another caller passed) —
            # cite the stamped TF, and say HTF (the header PAT is the line's
            # own context TF, a different honest thing).
            _htf_tf = str((candidate.metadata or {}).get("render_htf_tf") or "4H").upper()
            notes.append((f"HTF {_htf_tf} · {str(_htfp)}", CHART_THEME["muted"]))
        # pattern render commands: wedge / triangle / channel / flag / range
        from analysis.render_kit import line_xy as _line_xy, line_y as _line_y_cal
        # r51 MULTI-TF-TREND LAW: foreign patterns (anchors outside THIS
        # frame's time span) are re-fitted on the frame's own tape instead of
        # fanning out of x≈0 — «هر تایمی که میره باید خطوطِ خودش رو نشون بده».
        _md65 = candidate.metadata or {}
        _spot65 = bool(str(_md65.get("market") or "").upper() == "SPOT"
                       or _md65.get("is_spot"))
        _setup65 = str(getattr(candidate, "setup_code", "") or "").upper()
        _tl_display65 = (_md65.get("tlbreak_display_pattern")
                         if _setup65 == "TLBREAK" else None)
        # Immutable for every setup and timeframe: later tape may project the
        # stored timestamps, never fit replacement pivots. A detector-owned
        # principal command bypasses every replacement/append overlay below.
        # TLBREAK deliberately uses its own namespaced DISPLAY command so chart
        # calibration cannot rewrite any detector/trade field.
        _principal_only65 = bool(isinstance(_tl_display65, dict)
                                 or _md65.get("principal_geometry_locked")
                                 or isinstance(_md65.get("owned_pattern"), dict))
        if isinstance(_tl_display65, dict):
            _draw_pats = [copy.deepcopy(_tl_display65)]
        elif _principal_only65:
            try:
                from analysis.principal_geometry import detached_principal_patterns
                _draw_pats = detached_principal_patterns(_md65)
                if not _draw_pats and isinstance(_md65.get("owned_pattern"), dict):
                    _draw_pats = [copy.deepcopy(_md65["owned_pattern"])]
            except Exception:
                _draw_pats = ([copy.deepcopy(_md65["owned_pattern"])]
                              if isinstance(_md65.get("owned_pattern"), dict) else [])
        else:
            _draw_pats = _native_patterns_for_frame(
                frame, getattr(candidate, "direction", ""), _chart_tf,
                candidate.signal_id,
                copy.deepcopy(_md65.get("render_patterns") or []),
                log_axis=bool(use_log),
                locked=bool(_md65.get("snapshot_locked")),
                allow_refit=False)
        # ── R99q39c (his 10-21 evening, verbatim: «باید بفهمی چرا تکنو کلاسیک
        # کلا توی هندسه گیجه؟؟ چرا یک پترن درست هم نمیده؟»). MEASURED: the break
        # family stores its OWN fitted edges (pattern_geo / break_line_geo) but
        # never stores render_patterns — so the card re-fitted the shape from
        # scratch on the chart frame. Two fits, two geometries: the engine
        # waited for a close beyond line A while the picture drew shape B (or
        # nothing at all). That is the «گیجه». The engine's own edges are now
        # drawn (they are timestamp-anchored, so a TF change re-anchors them
        # exactly); a fresh refit is used only when the chain has no geometry.
        try:
            _geo39c = (_md65.get("pattern_geo") or {})
            _setup39c = str(getattr(candidate, "setup_code", "") or "").upper()
            _ctx39c = str(_md65.get("tl_context_tf") or "").lower()
            _trg39c = str(getattr(candidate, "trigger_timeframe", "") or "").lower()
            _native39c = (not _ctx39c) or (not _trg39c) or (_ctx39c == _trg39c)
            if (not _principal_only65
                    and not os.getenv("VIVA_LEGACY_CHART_REFIT")
                    and _setup39c in ("TECHCLASSIC", "TLBREAK", "ALBROX")
                    and _native39c            # R99q40c: trigger-TF geometry only
                    and isinstance(_geo39c, dict) and _geo39c):
                from analysis.confirm_r62 import project_line_geo as _plg39c
                _eng39c = []
                for _side39c, _key in (("HIGH", "upper"), ("LOW", "lower")):
                    _g39c = _geo39c.get(_key) or {}
                    if not isinstance(_g39c, dict) or not _g39c.get("ts"):
                        continue
                    _ts39c, _p139c = str(_g39c["ts"]), float(_g39c.get("price") or 0.0)
                    _a39c = str(_g39c.get("a_ts") or _ts39c)
                    _pa39c = float(_plg39c(_g39c, _a39c) or 0.0)
                    if not (_p139c > 0 and _pa39c > 0):
                        continue
                    _eng39c.append({"side": _side39c,
                                    "log_fit": bool(_g39c.get("log")),
                                    "points": [{"ts": _a39c, "price": _pa39c},
                                               {"ts": _ts39c, "price": _p139c}]})
                if _eng39c:
                    # the engine's OWN label first: `pattern_type` is rewritten
                    # by the naming layer, and a renamed FLAG would make the
                    # painter treat a validated channel as a mini-flag (skipped).
                    # NEVER `pattern_type`: the chart refit rewrites it, so it
                    # carries the shape the refit guessed, not the one the
                    # engine validated.
                    # The LABEL is the law's verdict on the ENGINE'S OWN two
                    # lines (never a stale name the refit left in metadata):
                    # the same two lines the engine traded, named by the same
                    # classifier every other lane uses.
                    # Classification belongs to the alert-time owning engine.
                    # Reclassifying the same equations against a later frame can
                    # rename one identifier at confirmation time.
                    _ptype39c = str(_md65.get("law_slug") or _md65.get("pattern_type")
                                    or _md65.get("tl_pattern") or "TRENDLINE").upper()
                    if _ptype39c in {"", "NONE", "RANGE"}:
                        _ptype39c = "TRENDLINE"
                    _draw_pats = ([{"type": _ptype39c, "lines": _eng39c,
                                    "engine_geometry": True}]
                                  if len(_eng39c) >= 2 else
                                  [{"type": "TRENDLINE", "child": True,
                                    "lines": _eng39c, "engine_geometry": True}])
        except Exception as _e39c:
            print(f"[q39c] engine geometry skipped: {_e39c}")
        if os.getenv("VIVA_Q39C_DEBUG"):
            print(f"[q39c] setup={locals().get('_setup39c')} ptype={locals().get('_ptype39c')} n_eng={len(locals().get('_eng39c') or [])} "
                  f"geo={(list((_md65.get('pattern_geo') or {}).keys()) if isinstance(_md65.get('pattern_geo'), dict) else None)} "
                  f"draw={[(p.get('type'), len(p.get('lines') or []), p.get('engine_geometry')) for p in _draw_pats]}")
        # r59 FAR-MAJOR PRESERVE (Viva: «الگوی ماژورِ دورتر معتبرتر است» +
        # «الگوهای ماژور آبی کشیده بشن»): when the r51 window-refit replaced
        # the stored set, a classic shape FAR from the live price (>2.5×ATR,
        # ts-anchored) must SURVIVE next to the near reference — it paints as
        # the blue far pattern, thin, never dropped by the window cut.
        try:
            _clM = float(frame["close"].iloc[-1])
            _atrM = float((frame["high"] - frame["low"]).tail(14).mean())
            _nFar59 = 0
            for _pm in ([] if _principal_only65 else
                        ((candidate.metadata or {}).get("render_patterns") or [])):
                if _nFar59 >= 2 or len(_draw_pats) >= 4:
                    break
                _tM = str(_pm.get("type") or "").upper()
                _lnsM = list(_pm.get("lines") or [])
                if (_tM in ("TRENDLINE", "NONE", "RANGE", "")
                        or not _lnsM or _pm.get("child")):
                    continue
                try:
                    _dM = min(abs(_clM - _line_y_cal(
                        _ln, int(_ln.get("x1") or len(frame)))) for _ln in _lnsM)
                except Exception:
                    continue
                if _atrM > 0 and _dM > 2.5 * _atrM:
                    _draw_pats.append({**_pm, "far_major": True})
                    _nFar59 += 1
        except Exception:
            pass
        # ── r61.3-R62 BOTH-EDGES GUARANTEE (zone lane / no stored points):
        # a chart may carry no stored edge points (ALBROX zone lane) AND the
        # refit may return nothing → zones with zero structure lines. Any
        # missing side is fitted on THIS frame (the trigger-TF chart). The
        # VIVA_TLBREAK shell guarantees its own two edges downstream.
        # R68 (CryptoCove Spot Signature): For SPOT charts, use the dedicated
        # spot macro pattern engine (Falling Wedge / Channel) instead of
        # random crossed last resort edges!
        if _is_spot and not _principal_only65:
            try:
                from analysis.spot_pattern_engine import detect_spot_macro_pattern as _dsmp68
                _smp68 = _dsmp68(frame, symbol=candidate.symbol)
                if _smp68 and _smp68.get("upper") and _smp68.get("lower"):
                    _up68 = _smp68["upper"]
                    _lo68 = _smp68["lower"]
                    _kind68 = _smp68.get("pattern", "WEDGE_FALLING")
                    fa_names = {
                        "WEDGE_FALLING": "وج نزولی",
                        "CHANNEL": "کانال نزولی",
                        "TRIANGLE_DESCENDING": "مثلث نزولی",
                        "TRIANGLE_SYMMETRICAL": "مثلث متقارن",
                    }
                    _draw_pats = [{
                        "type": _kind68,
                        "lines": [_up68, _lo68],
                        "name": _kind68,
                        "name_fa": fa_names.get(_kind68, "وج نزولی"),
                        "shape": "converging" if _kind68 != "CHANNEL" else "parallel",
                        "target_price": _smp68.get("target_price"),
                    }]
                    if candidate.metadata is None:
                        candidate.metadata = {}
                    if _smp68.get("target_price"):
                        candidate.metadata["spot_box_top"] = float(_smp68["target_price"])
            except Exception as _e_smp:
                print(f"spot macro pattern engine warning: {_e_smp}")

        # An empty frozen set stays empty.  The painter is not allowed to run a
        # live detector as a fallback; that would give the same signal id new
        # pivots at confirmation/TP time.

        # Two-edge integrity is validated at detection.  Missing edges are
        # demoted/dropped, never fitted by the painter.
        # R66 DEDUPLICATION OF OVERLAPPING TRENDLINES (Viva 10-03: «حذف ترندلاین‌های
        # همپوشان تکراری»): if two trendlines on the same side (HIGH/LOW) are nearly
        # identical across the visible window (|y1 - y2| <= 0.40 * ATR everywhere),
        # keep only the primary one and drop the overlapping duplicate.
        def _dedupe_draw_patterns(pats: list, frame_df, atr_val: float) -> list:
            if not pats or len(pats) <= 1 or atr_val <= 0:
                return pats
            kept = []
            seen_lines = []
            cnt = len(frame_df)
            for p in pats:
                lns = p.get("lines") or []
                if not lns:
                    kept.append(p)
                    continue
                filtered_lns = []
                for ln in lns:
                    side = str(ln.get("side") or "").upper()
                    try:
                        y0 = float(_line_y_cal(ln, 0))
                        ym = float(_line_y_cal(ln, cnt // 2))
                        ye = float(_line_y_cal(ln, cnt))
                    except Exception:
                        filtered_lns.append(ln)
                        continue
                    is_dup = False
                    for s_prev, y0_p, ym_p, ye_p in seen_lines:
                        if s_prev == side:
                            d0 = abs(y0 - y0_p)
                            dm = abs(ym - ym_p)
                            de = abs(ye - ye_p)
                            if max(d0, dm, de) <= 0.40 * atr_val:
                                is_dup = True
                                break
                    if not is_dup:
                        seen_lines.append((side, y0, ym, ye))
                        filtered_lns.append(ln)
                if filtered_lns:
                    kept.append({**p, "lines": filtered_lns})
            return kept

        _draw_pats = _dedupe_draw_patterns(
            _draw_pats, frame, float((frame["high"] - frame["low"]).tail(14).mean()))
        # ── R99q19 EXACT-TWIN DROP (his 10-16 DASH 4H: the SAME triangle was
        # stored three times — identical type, identical line commands — and
        # painted three times). The painter draws a shape once per geometry;
        # detection/setups are untouched (this is a canvas rule).
        try:
            _seen19 = set()
            _uniq19 = []
            for _p19 in _draw_pats:
                try:
                    _sig19 = (str(_p19.get("type") or _p19.get("name") or "").upper(),
                              tuple(sorted(
                                  (str(L.get("side") or "").upper(),
                                   int(L.get("x0") or 0), int(L.get("x1") or 0),
                                   round(float(L.get("slope") or 0.0), 10),
                                   round(float(L.get("intercept") or 0.0), 6))
                                  for L in (_p19.get("lines") or []) if isinstance(L, dict))))
                except Exception:
                    _sig19 = None
                if _sig19 is not None and _sig19 in _seen19:
                    continue
                if _sig19 is not None:
                    _seen19.add(_sig19)
                _uniq19.append(_p19)
            _draw_pats = _uniq19
        except Exception:
            pass
        # The painter may filter invalid commands for this canvas, but it may
        # never write that display decision back into the alert snapshot.

        for _pat in _draw_pats:
            if _pat.get("type") == "RANGE":
                # anchored to its oldest tested pivot when it carries a time
                _range_start = _zone_left_edge(
                    zone_end, int(_anchored_x(_pat.get("ts0"), zone_start)))
                _atrR9 = float((frame["high"] - frame["low"]).tail(14).mean())
                _clR9 = float(frame["close"].iloc[-1])
                _r_height = float(_pat["hi"]) - float(_pat["lo"])
                # Viva Law: Do NOT draw massive HTF/weekly range boxes that drown the trigger timeframe!
                if _atrR9 > 0 and _r_height > 2.5 * _atrR9:
                    continue
                if _atrR9 > 0 and (_clR9 > float(_pat["hi"]) + 1.2 * _atrR9 or _clR9 < float(_pat["lo"]) - 1.2 * _atrR9):
                    continue  # Retired range: price has completely moved past this structure
                # r59: NEAR-price range = «بالا قرمز، پایین سبز» (top edge
                # red, bottom edge green); a FAR range box paints BLUE as
                # every classic pattern does.
                _atrR9 = float((frame["high"] - frame["low"]).tail(14).mean())
                _clR9 = float(frame["close"].iloc[-1])
                _rgfar9 = bool(_atrR9 > 0 and min(
                    abs(_clR9 - float(_pat["lo"])),
                    abs(_clR9 - float(_pat["hi"]))) > 2.0 * _atrR9)
                # R67.1: a far range box also keeps the side hues (faint),
                # never blue — «همون قرمز و سبز با کمرنگ»
                _cTop9, _cBot9 = CHART_THEME["supply"], CHART_THEME["demand"]
                ax.fill_between([_range_start, zone_end], float(_pat["lo"]),
                                float(_pat["hi"]), color=_cTop9,
                                alpha=0.05, linewidth=0, zorder=1)
                ax.plot([_range_start, zone_end], [float(_pat["hi"])] * 2,
                        color=_cTop9, linewidth=STRUCTURE_LINE_WIDTH,
                        alpha=0.55 if _rgfar9 else 0.8, zorder=2)
                ax.plot([_range_start, zone_end], [float(_pat["lo"])] * 2,
                        color=_cBot9, linewidth=STRUCTURE_LINE_WIDTH,
                        alpha=0.55 if _rgfar9 else 0.8, zorder=2)
                _mid8 = (float(_pat["lo"]) + float(_pat["hi"])) / 2
                # R64.6 (his 10-03 AVAX/NEAR: a lone dashed line floating
                # mid-chart read as a broken trendline) — the range MIDLINE
                # is noise on the CryptoCove-clean spot canvas: edges carry
                # the range, the mid says nothing.
                if not _spot_clean35:
                    ax.hlines(_mid8, _range_start, zone_end,
                              colors=_cTop9, linestyles="--",
                              linewidth=STRUCTURE_LINE_WIDTH, alpha=0.55,
                              zorder=2)
                # R67 (Viva 10-03: «یک الگوی مستطیل داریم چرا رسم نشده؟؟») —
                # a range the setup just BROKE out of is named RECTANGLE with
                # its continuation bias; an intact range stays RANGE.
                _rng_txt67 = "RANGE"
                if _pat.get("broken"):
                    _rng_txt67 = "RECTANGLE " + ("BULL" if _pat.get("broken") == "UP" else "BEAR")
                _rg = _place_in_box({"x0": float(_range_start),
                                     "x1": float(zone_end),
                                     "bottom": float(_pat["lo"]),
                                     "top": float(_pat["hi"]),
                                     "text": _rng_txt67})
                if _rg:
                    ax.text(_rg[0], _rg[1], _rng_txt67, color=CHART_THEME["muted"],
                            fontsize=7, va=_rg[2], ha="left", fontweight="bold",
                            zorder=12,
                            bbox={"boxstyle": "round,pad=0.26",
                                  "facecolor": CHART_THEME["panel"],
                                  "edgecolor": "none", "alpha": 0.78})
                else:
                    ax.text(zone_start + 0.6, float(_pat["hi"]), _rng_txt67,
                            color=CHART_THEME["muted"], fontsize=7,
                            va="bottom", ha="left", fontweight="bold",
                            zorder=12,
                            bbox={"boxstyle": "round,pad=0.26",
                                  "facecolor": CHART_THEME["panel"],
                                  "edgecolor": "none", "alpha": 0.78})
                continue
            # ── R63 P4: a TRADED pivot pattern (double top/bottom, H&S ±,
            # cup & handle) is painted from the SAME pivots the trade was
            # built on: the M/W/H&S polyline + its neckline, time-projected
            # (identical on every chart of the code — snapshot lock).
            if _pat.get("pivots_ts"):
                _drew63 = False
                try:
                    _pv63 = [p for p in (_pat.get("pivots_ts") or []) if p.get("timestamp")]
                    _xs63 = _viva_points_xs(_pv63, frame)
                    _ys63 = [float(p["price"]) for p in _pv63]
                    _bear63 = str(_pat.get("type") or "").upper() in (
                        "DOUBLE_TOP", "TRIPLE_TOP", "HEAD_SHOULDERS", "HEAD_AND_SHOULDERS",
                    )
                    _c63 = CHART_THEME["supply"] if _bear63 else CHART_THEME["demand"]
                    if len(_xs63) >= 3 and all(math.isfinite(v) for v in _xs63 + _ys63):
                        ax.plot(_xs63, _ys63, color=_c63,
                                linewidth=STRUCTURE_LINE_WIDTH, alpha=0.85, zorder=6)
                        _draw_techclassic_pivot_circles(
                            ax, candidate, _xs63, _ys63, s=22, facecolors="none",
                            edgecolors=_c63, linewidths=1.0, zorder=7)
                        _nk_pts63 = [p for p in (_pat.get("neckline_points") or [])
                                     if isinstance(p, dict) and (p.get("timestamp") or p.get("ts"))]
                        _xterm63 = float(zone_end)
                        _xsolid63 = (float(count - 0.5)
                                     if str(candidate.setup_code or "").upper() == "TECHCLASSIC"
                                     else projection_solid_end(float(count) - 1.0,
                                                               _xterm63))
                        _nk_drawn63 = False
                        if len(_nk_pts63) >= 2:
                            try:
                                _nkp_norm = [{"timestamp": (p.get("timestamp") or p.get("ts")),
                                              "price": p.get("price")} for p in _nk_pts63[:2]]
                                _nkx = _viva_points_xs(_nkp_norm, frame)
                                _nky = [float(p["price"]) for p in _nk_pts63[:2]]
                                if (all(math.isfinite(v) for v in _nkx + _nky)
                                        and _nky[0] > 0 and _nky[1] > 0
                                        and abs(float(_nkx[1]) - float(_nkx[0])) > 1e-6):
                                    _nk_ls = (math.log10(_nky[1]) - math.log10(_nky[0])) / (float(_nkx[1]) - float(_nkx[0]))
                                    _nk_li = math.log10(_nky[0]) - _nk_ls * float(_nkx[0])
                                    _nk_ln = {"log_fit": True, "log_slope": _nk_ls, "log_intercept": _nk_li}
                                    _xn0s = max(0.0, float(min(_nkx[0], _nkx[1])))
                                    _nxsA, _nysA = _line_xy(_nk_ln, _xn0s, _xsolid63)
                                    ax.plot(_nxsA, _nysA, color=_c63, linestyle="-",
                                            linewidth=STRUCTURE_LINE_WIDTH, alpha=0.9, zorder=6)
                                    if _xterm63 > _xsolid63:
                                        _nxsB, _nysB = _line_xy(_nk_ln, _xsolid63, _xterm63)
                                        ax.plot(_nxsB, _nysB, color=_c63, linestyle="--",
                                                linewidth=STRUCTURE_LINE_WIDTH, alpha=0.7, zorder=6)
                                    _nk_drawn63 = True
                            except Exception:
                                _nk_drawn63 = False
                        _nk63 = float(_pat.get("neckline") or 0.0)
                        if not _nk_drawn63 and _nk63 > 0:
                            _xn0 = max(0.0, float(min(_xs63[1:-1] or _xs63)))
                            ax.hlines(_nk63, _xn0, _xsolid63, colors=_c63,
                                      linestyles="-", linewidth=STRUCTURE_LINE_WIDTH,
                                      alpha=0.9, zorder=6)
                            if _xterm63 > _xsolid63:
                                ax.hlines(_nk63, _xsolid63, _xterm63, colors=_c63,
                                          linestyles="--",
                                          linewidth=STRUCTURE_LINE_WIDTH,
                                          alpha=0.7, zorder=6)
                        try:
                            fig._viva_pattern_geometry = True
                        except Exception:
                            pass
                        _lab63 = str(_pat.get("type") or "").replace("_", " ")
                        _hi63 = max(range(len(_ys63)), key=lambda k: _ys63[k]) if _bear63 \
                            else min(range(len(_ys63)), key=lambda k: _ys63[k])
                        ax.text(max(0.5, _xs63[_hi63]), _ys63[_hi63], _lab63, color=_c63,
                                fontsize=7, fontweight="bold", ha="center",
                                va="bottom" if _bear63 else "top", zorder=12,
                                bbox={"boxstyle": "round,pad=0.22", "facecolor": CHART_THEME["panel"],
                                      "edgecolor": "none", "alpha": 0.78})
                        _drew63 = True
                except Exception as _e63:
                    print(f"R63 pivot draw warning: {_e63}")
                # R99q14: a TWO-pivot pattern (the pre-break early-alert lane
                # hands the owning engine's own two-pivot line/edge) has no
                # M/W/H&S polyline to paint. Falling through to the standard
                # edge painter below keeps its geometry ON the canvas — the
                # unconditional `continue` here is what left the photo with
                # ZERO sloped lines and tripped the honesty veto
                # («cites TRENDLINE but 0 in-canvas sloped lines»).
                if _drew63:
                    continue
            # Viva 09-18 placement law: lines are re-anchored by PIVOT
            # TIMESTAMP onto THIS frame (the fit window and the chart frame
            # are different slices — index coords misplaced every line) and
            # painted in the approved TLBREAK valid-line style: solid colored
            # edge through LIVE, dashed to the canvas edge, hollow circles on
            # every touch pivot.
            _lns = []
            # Viva 10-11 MTF RESCALE (AERO class: a 4H slope painted per 1H
            # bar = 4× too steep, and the pivot re-anchor multiplies the
            # error by the pivot's (huge, negative) x — old-pattern lines
            # flew to the sky): a LOCKED (stored) slope speaks per
            # PATTERN-TF bar, so the effective scale also divides by
            # pattern_tf/trigger_tf. Fresh chart-native refits (unlocked)
            # already speak per chart bar and keep _tfscale untouched.
            _pscale8 = _tfscale
            try:
                _ptf8 = str(_pat.get("pattern_tf")
                            or (candidate.metadata or {}).get("tl_context_tf")
                            or "").lower()
                _ttf8 = str(getattr(candidate, "trigger_timeframe", "") or "").lower()
                if _ptf8 and _ttf8 and _ptf8 != _ttf8 \
                        and (candidate.metadata or {}).get("snapshot_locked"):
                    _mp8 = float(_tf_minutes(_ptf8) or 0)
                    _mt8 = float(_tf_minutes(_ttf8) or 0)
                    if _mp8 > 0 and _mt8 > 0:
                        _pscale8 = _tfscale * (_mp8 / _mt8)
            except Exception:
                _pscale8 = _tfscale
            for _ln0 in (_pat.get("lines") or []):
                # ── R99q14: a line that arrives as its PIVOT POINTS (the
                # pre-break early-alert lane hands the engine's own geometry,
                # never a fitted number) has no slope yet. Derive it on THIS
                # frame — the true angle of the rendered tape — instead of
                # exploding the whole chart with a KeyError (UNI pre-break
                # watch: «Chart generation error: 'slope'», no picture at all).
                if "slope" not in _ln0 or _ln0.get("intercept") is None:
                    try:
                        _pp0 = list(_ln0.get("points") or [])
                        # R99q14: the RENDER contract speaks {"ts","price"} (r59)
                        # while _viva_points_xs reads {"timestamp"} — feeding it
                        # the raw "ts" points returned NaN for BOTH ends, the
                        # slope then collapsed to 0.0 (the `except` below) and
                        # the edge was painted as a FLAT supply/demand band. The
                        # honesty veto then killed the whole photo («cites
                        # TRENDLINE but 0 in-canvas sloped lines») — the exact
                        # «هندسه نداره» class. Normalise the key, never trust it.
                        _pp0x = [{"timestamp": (_p.get("timestamp") or _p.get("ts")
                                                or _p.get("bar_ts")),
                                  "price": _p.get("price")} for _p in _pp0]
                        _xs0 = _viva_points_xs(_pp0x, frame)
                        _ys0 = [float(_p.get("price")) for _p in _pp0]
                        _ok0 = [(x, y) for x, y in zip(_xs0, _ys0)
                                if math.isfinite(float(x)) and math.isfinite(float(y))]
                        if len(_ok0) >= 2:
                            (_xa0, _ya0), (_xb0, _yb0) = _ok0[0], _ok0[-1]
                            if abs(float(_xb0) - float(_xa0)) > 1e-9:
                                _sl0 = (float(_yb0) - float(_ya0)) / (float(_xb0) - float(_xa0))
                            else:
                                _sl0 = 0.0
                            _ln0 = dict(_ln0)
                            _ln0["slope"] = float(_sl0) / float(_pscale8 or 1.0)
                            _ln0["intercept"] = float(_ya0) - float(_ln0["slope"]) * float(_xa0)
                    except Exception as _drv0:
                        print(f"line-slope derive skipped: {_drv0}")
                # the stored slope is price per TRIGGER-TF bar; on a stepped-up
                # display TF a bar spans more time, so the slope rescales by
                # 1/scale (15m→1h: ×4) — the line keeps its true angle.
                try:
                    _sl8 = float(_ln0["slope"]) / _pscale8
                except Exception:
                    _sl8 = 0.0
                _pt8 = _ln0.get("points") or []
                _ts8 = None
                try:
                    if _pt8:
                        _ts8 = (_pt8[0].get("ts") or _pt8[0].get("timestamp")
                                or _pt8[0].get("bar_ts"))
                        if _ts8 is None and _pt8[0].get("index") is not None:
                            _ix8 = int(_pt8[0].get("index") or 0)
                            if _is_spot and _ix8 < len(frame.index):
                                _ts8 = frame.index[_ix8]
                except Exception:
                    _ts8 = None
                if _pt8 and _ts8 is not None:
                    # R63: TIME projection (a pre-window pivot extrapolates to
                    # a negative x instead of clamping to 0 — the clamp is what
                    # bent stored lines and forced the r51 per-TF re-fit).
                    try:
                        _x0f = float(_viva_points_xs(
                            [{"timestamp": _ts8}], frame)[0])
                        if not math.isfinite(_x0f):
                            raise ValueError("nan x")
                    except Exception:
                        try:
                            _x0f = float(np.searchsorted(
                                frame.index, pd.Timestamp(str(_ts8))))
                        except Exception:
                            _x0f = 0.0
                    _ic8 = float(_pt8[0].get("price")) - _sl8 * _x0f
                elif _pt8:
                    # R99q9: a points list that carries NO usable stamp used to
                    # crash the whole chart here (pd.Timestamp('None')) — the
                    # webapp demo 404. Anchor on the line's own x0 instead.
                    if _is_spot:
                        _x0f = max(0.0, float(_ln0.get("x0", 0)))
                    else:
                        _x0f = max(0.0, (float(_ln0.get("x0", 0))
                                         - max(0, len(df) - len(frame))) * _pscale8)
                    _ic8 = float(_ln0.get("intercept") or 0.0)
                else:
                    if _is_spot:
                        _x0f = max(0.0, float(_ln0.get("x0", 0)))
                    else:
                        _x0f = max(0.0, (float(_ln0.get("x0", 0))
                                         - max(0, len(df) - len(frame))) * _pscale8)
                    _ic8 = float(_ln0["intercept"])
                _ln8 = {**_ln0, "slope": _sl8, "intercept": _ic8, "x0": _x0f}
                # R16 phase 3: a log-calibrated line rescales in LOG space
                # (log_slope/scale, re-anchored on the same pivot) — scaling
                # the linear tangent would bend it away from its pivots.
                if _ln0.get("log_fit"):
                    try:
                        import math as _m8
                        _ls8 = float(_ln0.get("log_slope") or 0.0) / _pscale8
                        _anch = ((_pt8[0].get("price") if _pt8 else None)
                                 or 10.0 ** (float(_ln0.get("log_slope") or 0.0)
                                             * float(_ln0.get("x0") or 0.0)
                                             + float(_ln0.get("log_intercept") or 0.0)))
                        _li8 = _m8.log10(float(_anch)) - _ls8 * _x0f
                        _y_now = 10.0 ** (_ls8 * float(zone_end) + _li8)
                        _ln8["log_slope"] = _ls8
                        _ln8["log_intercept"] = _li8
                        _ln8["slope"] = _m8.log(10.0) * _ls8 * _y_now
                        _ln8["intercept"] = _y_now - _ln8["slope"] * float(zone_end)
                    except Exception:
                        _ln8["log_fit"] = False
                _lns.append(_ln8)
            _atr9 = float((frame["high"] - frame["low"]).tail(14).mean())
            # r59 (Viva: «همه الگوها مثل کانالها .. وج . مستطیل . مثلث .
            # تریدینگ رنج با رنگ آبی رسم بشه و ترندها و الگوهای نزدیکِ قیمت با
            # همین روش فعلی بالا قرمز و پایین سبز») — a classic shape whose
            # edges both sit FAR from the live price (>2×ATR) is BLUE; the
            # near-price reference structure stays red-above/green-below.
            _pblue9 = bool(_pat.get("far_major"))
            if not _pblue9 and str(_pat.get("type") or "").upper() not in (
                    "TRENDLINE", "NONE", "RANGE"):
                try:
                    _cl9 = float(frame["close"].iloc[-1])
                    _d9 = [abs(_cl9 - _line_y_cal(_ln, int(count))) for _ln in _lns]
                    _pblue9 = bool(_atr9 > 0 and _d9 and min(_d9) > 2.0 * _atr9)
                except Exception:
                    _pblue9 = False
            # R99p (his R67.1 «پررنگ/کمرنگ», completed for the main set): a
            # far SHAPE (>2 ATR, the _pblue9 test — singles excluded) paints
            # faint, same hue. Paint-only key: ylim-framing (4523) untouched.
            if _pblue9 and not _pat.get("far_major"):
                try:
                    _pat["far_faint99p"] = True
                except Exception:
                    pass
            # ── R99q15 APEX-CLIP LAW (his 10-16, verbatim: «هنوز یک خط بی‌سر و
            # ته می‌کشه»). His UNI 30M TECHCLASSIC: both falling-wedge edges ran
            # PAST their own intersection into the empty margin as two dashes
            # that crossed in mid-air — a line with no head and no tail, and a
            # red dash pointing DOWN under a LONG signal. A pattern ENDS where
            # its two edges meet: every converging pair is solved for its apex
            # (bisection on the y-gap) and each edge is clipped there; when the
            # apex is at/before the live bar no dashed tail is painted at all.
            _apex99q15 = None
            try:
                if len(_lns) >= 2:
                    def _yy99(q, xx):
                        try:
                            return float(_line_y_cal(q, xx))
                        except Exception:
                            return float(q["slope"]) * xx + float(q["intercept"])
                    _best99 = None
                    for _i9 in range(len(_lns)):
                        for _j9 in range(_i9 + 1, len(_lns)):
                            _a99, _b99 = _lns[_i9], _lns[_j9]
                            if abs(float(_a99["slope"]) - float(_b99["slope"])) <= 1e-12:
                                continue
                            # R99q15: the search starts at the canvas head, not
                            # at the live bar — his UNI chart's apex sat LEFT of
                            # the live candle (the pair had already converged),
                            # so a [count-2 …] window found no crossing at all.
                            _lo99, _hi99 = 0.0, float(zone_end)
                            _glo99 = _yy99(_a99, _lo99) - _yy99(_b99, _lo99)
                            _ghi99 = _yy99(_a99, _hi99) - _yy99(_b99, _hi99)
                            if _glo99 == 0.0:
                                _xr99 = _lo99
                            elif _glo99 * _ghi99 > 0:
                                continue           # never meet inside the span
                            else:
                                for _k9 in range(48):
                                    _md99 = 0.5 * (_lo99 + _hi99)
                                    _gm99 = _yy99(_a99, _md99) - _yy99(_b99, _md99)
                                    if _gm99 * _glo99 > 0:
                                        _lo99 = _md99
                                    else:
                                        _hi99 = _md99
                                _xr99 = 0.5 * (_lo99 + _hi99)
                            if _best99 is None or _xr99 < _best99:
                                _best99 = _xr99
                    _apex99q15 = _best99
            except Exception:
                _apex99q15 = None
            try:
                if os.getenv("VIVA_Q15_DEBUG"):
                    print(f"[q15] nlns={len(_lns)} apex={_apex99q15} "
                          f"count={count} future={future} "
                          f"slopes={[round(float(q['slope']), 6) for q in _lns]}")
            except Exception:
                pass
            _flat8 = []
            _brk8 = []
            for _ln in _lns:
                _sl, _ic = float(_ln["slope"]), float(_ln["intercept"])
                # Steep-slope guard: allow rescaled multi-TF trendlines up to 2.5 ATR/bar
                if _atr9 > 0 and abs(_sl) > 2.50 * _atr9:
                    continue
                _pts_x = []
                for q in (_ln.get("points") or []):
                    try:
                        _qx = float(np.searchsorted(frame.index, pd.Timestamp(str(q.get("ts") or q.get("timestamp")))))
                        if 0 <= _qx < len(frame):
                            _pts_x.append(_qx)
                    except Exception:
                        pass
                if _pts_x:
                    _xa = max(0.0, min(_pts_x) - 1.0)
                else:
                    # R99q15 HEADLESS-LINE LAW: a stored line whose pivots are all
                    # off-frame must not enter the canvas as a bold line from
                    # x=0 — head it at its own time-projected first pivot (clamped)
                    # and let the far-faint path carry it as context.
                    try:
                        _hx = [float(_x) for _x in _viva_points_xs(
                            [{"timestamp": (q.get("ts") or q.get("timestamp"))}
                             for q in (_ln.get("points") or [])], frame)
                               if math.isfinite(float(_x))]
                    except Exception:
                        _hx = []
                    _xa = max(0.0, (min(_hx) - 1.0) if _hx else float(_ln.get("x0", 0) or 0.0))
                    if not _hx or (min(_hx) < -1.5 if _hx else False):
                        # (a) NO in-frame pivot at all, or (b) its head is off
                        # the left edge — both read as «خط بی‌سروته» when bold.
                        _ln["_headless99q15"] = True
                _xe = float(zone_end)
                if _apex99q15 is not None and _apex99q15 > _xa - 1.0:
                    # R99q15: an edge may not run past the pattern's own apex —
                    # that is where the pattern ends (and where the old chart
                    # grew its two headless dashes). Guarded: an apex BEHIND the
                    # head describes another pair, never this edge's tail.
                    _xe = min(_xe, _apex99q15 + 0.5)
                # R67.1 (Viva 10-03: «آبی نازک خوب نبود همون قرمز و سبز ..
                # با پررنگ و کمرنگ اگر چند ترند بود تغییرش مشخص باشه») — the
                # far/blue law is RETIRED: every edge keeps its own side hue
                # and the near/far hierarchy is BOLD vs FAINT weight.
                # CryptoCove Signature: spot channel and wedge lines are crisp dark mono (#1F2328)
                # R99q14: the render contract speaks {upper, lower} while the
                # detectors speak {HIGH, LOW} — an "upper" edge used to fall
                # through to the DEMAND hue (a red-above/green-below law
                # violation: the short edge painted green).
                _side8 = str(_ln.get("side") or "").upper()
                _is_upper8 = _side8 in ("HIGH", "UPPER")
                _col8 = "#1F2328" if _is_spot else (CHART_THEME["supply"] if _is_upper8 else CHART_THEME["demand"])
                _col8, _setup_lw8 = _setup_pattern_line_style(
                    str(getattr(candidate, "setup_code", "") or ""),
                    _side8, _col8, 2.0)
                # Viva 09-18 (his AAVE ruling): a FLAT «trendline» is not a
                # trend — it is the supply/demand box of the base it came
                # from, so paint it as a zone band instead of a line.
                # r59: a FAR-MAJOR edge is exempt — it is a LINE of the big
                # pattern, never a zone band.
                # R64.6 (his 10-03, ARB 4h: the descending triangle's FLAT
                # lower edge turned into a full-width green band — the channel
                # look died): the flat→band law is for a STANDALONE flat
                # trendline (AAVE, single line). A line that belongs to a
                # SHAPE (2+ edges) is the pattern's boundary — it stays a LINE
                # so the shape reads as a shape, CryptoCove-style.
                if (len(_lns) == 1 and not _pat.get("far_major") and _atr9 > 0
                        and abs(_sl) * max(1.0, count - _xa) < 0.5 * _atr9):
                    _y8 = _line_y_cal(_ln, count)
                    ax.fill_between([_xa, _xe], _y8 - 0.12 * _atr9,
                                    _y8 + 0.12 * _atr9, color=_col8,
                                    alpha=0.10, linewidth=0, zorder=1)
                    ax.text(_xe - 1.0, _y8,
                            "SUPPLY" if _is_upper8 else "DEMAND",
                            color=_col8, fontsize=6.5, va="center", ha="right",
                            fontweight="bold", zorder=12)
                    # R99q14: an HONEST flat edge is painted as a band, so the
                    # honesty veto must know geometry WAS drawn (a horizontal
                    # TRENDLINE is a level, not a missing line — ETH 4h TLBREAK
                    # was vetoed for exactly this).
                    try:
                        fig._viva_pattern_geometry = True
                    except Exception:
                        pass
                    _flat8.append(True)
                    _brk8.append(False)
                    continue
                _flat8.append(False)
                # a BROKEN leg-trend paints only UP TO its break bar (his
                # AAVE blue ends where price crossed it); a live trend runs
                # solid to LIVE and dashed to the canvas edge.
                # the break bar is anchored by TIME when known (a bare index
                # would land on the wrong candle after a TF step-up)
                if _ln.get("break_ts"):
                    _bx8 = _anchored_x(_ln.get("break_ts"), 0.0) or None
                elif _ln.get("break_x") is not None and _tfscale != 1.0:
                    _bx8 = float(_ln.get("break_x")) * _tfscale
                else:
                    _bx8 = _ln.get("break_x")
                # r59.2 SMART-BREAK FALLBACK: if no stored break but the tape
                # has CLOSED beyond this line for ≥3 bars by ≥0.8×ATR, the
                # break is a FACT — end the solid leg at the crossing bar and
                # continue faint-dotted («بعضی ترندها نباید اکستند بشه»).
                if _bx8 is None and _atr9 > 0:
                    try:
                        _ys = np.array([_line_y_cal(_ln, int(k))
                                        for k in range(max(0, count - 8), count + 1)])
                        _cl = frame["close"].iloc[max(0, count - 8):count + 1].to_numpy(float)
                        _op = frame["open"].iloc[max(0, count - 8):count + 1].to_numpy(float)
                        _beyond = (_cl > _ys + 0.8 * _atr9) | (_cl < _ys - 0.8 * _atr9)
                        if _beyond.size >= 4 and _beyond[-3:].all():
                            _k = int(np.argmax(_beyond))
                            _bx8 = max(0.0, count - 8.0 + _k)
                            _ln["_xbreak_est"] = True
                    except Exception:
                        pass
                _brk8.append(_bx8 is not None)
                # r59.2 (PENGU 15m: the green trend ended MID-AIR — stored x1
                # is a detection-window artifact). A line price hasn't broken
                # runs to the LIVE bar, never to a stale stored end.
                # ── R99q36c (his 10-20, verbatim: «ترندهای پترن‌ها هم بالا هم
                # پایین و ترندلاین‌ها رو گفتم تا اندازه ۶ کندل بعد از کندل لایو
                # بصورت خط ممتد و کامل رسم بکن و بعدش نقطه چین بشه»). The solid
                # edge used to stop exactly ON the live candle and switch to a
                # dash there — so the actionable six bars ahead of the live bar
                # (where the break happens) were drawn as a guess. The solid run
                # now continues six bars PAST live and only then goes dashed.
                _xend8 = (min(float(count), float(_bx8))
                          if _bx8 is not None
                          else projection_solid_end(float(count) - 1.0, float(_xe)))
                # ── R99q39b context retirement. The former stale-evidence
                # limiter could turn a still-valid owned edge dashed *before*
                # LIVE, producing the rejected all-dashed projection. The
                # superseding shared contract keeps every UNBROKEN edge solid
                # through LIVE+6. A factual historical break can still end the
                # solid evidence at its break bar; that is not a live projection.
                try:
                    if _pts_x and float(count) > 0:
                        _ev_span39 = max(_pts_x) - min(_pts_x)
                        _solid_lim39 = max(_pts_x) + max(6.0, _ev_span39)
                        # Superseded by the shared projection contract: an
                        # UNBROKEN owned edge may be de-emphasised by alpha, but
                        # it may not turn dashed before LIVE+6. Broken edges keep
                        # their factual break endpoint through the branch above.
                        if _bx8 is not None and _xend8 > _solid_lim39:
                            _xend8 = float(max(_solid_lim39, min(_pts_x) + 4.0))
                except Exception:
                    pass
                # spec §13: parent patterns thick & solid, children thin;
                # r59 far-majors sit between (a thin BLUE background major)
                # R67.1: faint far / thin child / bold parent — same hue
                _head99q15 = bool(_ln.get("_headless99q15"))
                _target_pattern_chart = str(getattr(candidate, "setup_code", "") or "").upper() \
                    in {"TLBREAK", "TECHCLASSIC"}
                # far_faint99p is kept in this weight/alpha path as a faint guide.
                _faint_major8 = bool(_pat.get("far_major") or _pat.get("far_faint99p")
                                     or _head99q15)
                # ── R99q36e (his 10-20, verbatim: «خط یکی کلفته یکی نازکه»). The
                # weight used to be decided PER LINE, so one side of a shape
                # could be bold while its twin was a hair — the same pattern
                # read as two different drawings. The weight is now a property
                # of the PATTERN: both sides identical, de-emphasis only via
                # alpha (the far/child hierarchy still exists, per shape).
                _pat["_lw36"] = STRUCTURE_LINE_WIDTH
                _lw8 = float(_pat["_lw36"])
                _al8 = 0.55 if _faint_major8 else (
                    0.60 if _pat.get("child") else 0.95)
                # R16 phase 3: draw calibrated detector geometry. A log fit is
                # sampled in price-space so, once the universally logarithmic
                # price transform is applied, every edge is a straight screen
                # segment through its pivots (including the terminal dashes).
                # Linear fits retain their original two-point segment.
                _ln["x1"] = float(count)      # r59.2: paint THROUGH live
                # Viva Anti-Vertical & Mini-Pattern Guard:
                # A detector-locked flag is not a generic mini overlay: it is
                # the setup's one immutable principal structure.  SUI K131379
                # carried a valid locked FLAG_BEAR and was rendered blank solely
                # because the former guard ignored ownership.
                _is_mini_flag = _suppress_mini_pattern_rails(
                    _pat, _principal_only65)
                # Relax slope limit to 2.2 ATR per bar to allow authentic momentum breakout lines
                _is_too_steep = (_atr9 > 0 and abs(_sl) > 2.2 * _atr9)
                _is_too_short = (_xend8 - _xa < 12 and not _ln.get("points"))

                if _is_mini_flag or _is_too_steep or _is_too_short:
                    continue  # Do not paint vertical or mini-flag artifact lines!

                _xsA, _ysA = _line_xy(_ln, _xa, _xend8)
                try:
                    fig._viva_pattern_geometry = True
                except Exception:
                    pass
                ax.plot(_xsA, _ysA,
                        color=_col8, linewidth=_lw8, alpha=_al8, zorder=7,
                        solid_capstyle="round")

                if _bx8 is None and _xend8 < _xe - 0.6:
                    _xsB, _ysB = _line_xy(_ln, _xend8, _xe)
                    ax.plot(_xsB, _ysB,
                            color=_col8,
                            linewidth=STRUCTURE_LINE_WIDTH,
                            alpha=(0.38 if _target_pattern_chart else _al8 * 0.75),
                            zorder=6, linestyle=(0, (6, 4)),
                            solid_capstyle="butt")
                elif _bx8 is not None and _bx8 < _xe - 0.6 and not (_is_mini_flag or _is_too_steep or _is_too_short):
                    _xsC, _ysC = _line_xy(_ln, _xend8, _xe)
                    ax.plot(_xsC, _ysC,
                            color=_col8,
                            linewidth=STRUCTURE_LINE_WIDTH,
                            alpha=(0.40 if _target_pattern_chart else 0.85),
                            zorder=6, linestyle=(0, (5, 3)),
                            solid_capstyle="butt")
                _px8, _xs8 = [], []
                for q in (_ln.get("points") or []):
                    try:
                        _qts8 = q.get("ts") or q.get("timestamp")
                        if _qts8 is None:
                            continue
                        _qx = float(np.searchsorted(
                            frame.index, pd.Timestamp(str(_qts8))))
                    except Exception:
                        continue
                    if _qx <= _xend8 + 0.5:
                        _xs8.append(_qx); _px8.append(float(q.get("price")))
                if _xs8:
                    _draw_techclassic_pivot_circles(
                        ax, candidate, _xs8, _px8, s=30,
                        color=CHART_THEME["panel"], edgecolors=_col8,
                        linewidths=1.4, zorder=9)
            # Viva 09-20 (his XRP/ASTER/AAVE/RENDER correction charts): on a
            # CONFIRMED chart the pattern's measured-move box was painted
            # straight into the red risk zone of a short tool — two geometries
            # fighting on one canvas. The trade tool owns a confirmed chart;
            # the pattern projection stays on analysis/alerts charts only.
            # Viva 09-21 (round 15 phase 2), repeated: «باکس سبز برای اسپات
            # است، روی فیوچرز نه». A switch is not a guarantee — a second render
            # path could still paint it. So the renderer itself refuses unless
            # the candidate declares the SPOT market: for futures the box is
            # hard-None, whatever CHART_MEASURE_BOX says.
            _mkt8 = str((candidate.metadata or {}).get("market")
                        or getattr(candidate, "market", "") or "").upper()
            _spot8 = bool(_mkt8 == "SPOT" or (candidate.metadata or {}).get("is_spot"))
            # ── Viva 09-22: the green measured-move box is a SPOT signature
            # («باکس‌های عمودی برای معاملات اسپات هستن») — so on a spot chart it
            # is always allowed (the feature flag is irrelevant, and spot cards
            # are born confirmed), while futures can never reach this branch.
            _spot8_box = bool(_spot8 and (not confirmed
                                          or (candidate.metadata or {}).get("spot_measured_box")))
            # R64.6 (his 10-03, DOT 4h: the green box floated as a detached
            # square ABOVE the live candle) — the measured box is the move
            # FROM the breakout; when the shape's upper edge has already left
            # the live price far below (edge − live > 1.2 ATR), price has NOT
            # broken that edge and there is no measured move to project.
            if _spot8_box and len(_lns) == 2:
                try:
                    _atrB8 = float((frame["high"] - frame["low"]).tail(14).mean() or 0.0)
                    _lcB8 = float(frame["close"].iloc[-1])
                    def _eval_tmp(ln, x_val):
                        if ln.get("log_fit") and "log_slope" in ln:
                            return 10.0 ** (float(ln["log_slope"]) * x_val + float(ln["log_intercept"]))
                        return float(ln["slope"]) * x_val + float(ln["intercept"])
                    _upB8 = max(_eval_tmp(_lns[0], count - 1), _eval_tmp(_lns[1], count - 1))
                    # Allow target box whenever price is near or breaking the pattern
                    if _atrB8 > 0 and (_upB8 - _lcB8 > 1.2 * _atrB8 and not (candidate.metadata or {}).get("is_spot")):
                        _spot8_box = False
                except Exception:
                    pass
            if _spot8_box and len(_lns) == 2 and not any(_flat8):
                # CryptoCove measured-move box: pattern height projected from
                # the live price into the future panel — translucent green,
                # double-arrow spine, small value label on top.
                try:
                    _a8, _b8 = _lns[0], _lns[1]
                    _x8 = max(float(_a8.get("x0", 0)), float(_b8.get("x0", 0)))
                    _ya8 = float(_a8["slope"]) * _x8 + float(_a8["intercept"])
                    _yb8 = float(_b8["slope"]) * _x8 + float(_b8["intercept"])
                    # ── r37 (Viva 09-26, «فقط باکس سبز رنگ شبیه کریپتوکاو
                    # بالای ضلع بالای الگو یا ترند به سمت بالا رسم میشه وسطش
                    # هم فلش نمیخواد»): the box anchors at the shape's UPPER
                    # edge AT THE LAST CANDLE (a rising wedge's edge at the
                    # pattern's start x is its LOWEST point — that anchor made
                    # the box crawl under price) and projects UP to the
                    # structural target. No arrow inside it.
                    _lc8 = float(frame["close"].iloc[-1])
                    def _eval_ln8(ln, x_val):
                        if ln.get("log_fit") and "log_slope" in ln:
                            return 10.0 ** (float(ln["log_slope"]) * x_val + float(ln["log_intercept"]))
                        return float(ln["slope"]) * x_val + float(ln["intercept"])
                    _up8 = max(float(_a8["slope"]) * (count - 1) + float(_a8["intercept"]),
                               float(_b8["slope"]) * (count - 1) + float(_b8["intercept"])) if not (_a8.get("log_fit") or _b8.get("log_fit")) else max(_eval_ln8(_a8, count - 1), _eval_ln8(_b8, count - 1))
                    _sbt8 = float((candidate.metadata or {}).get("spot_box_top") or 0.0)
                    _bt8 = _up8  # CryptoCove Law 5: anchored EXACTLY on upper trendline
                    # Never invent a +15% destination in the painter.  Use only
                    # detector/frozen-plan targets; absent evidence means no box.
                    _box_targets8 = [_sbt8] + [float(x) for x in
                        (((candidate.metadata or {}).get("target_ladder") or {})
                         .get("targets") or [])]
                    _box_targets8 = [x for x in _box_targets8 if x > _bt8]
                    _tp8 = max(_box_targets8) if _box_targets8 else 0.0
                    if _tp8 > _bt8 and _lc8 > 0:
                        _h8 = _tp8 - _bt8
                        # r37: NO panel clamp — the smart zoom now reserves room for spot_box_top
                        _bx0 = max(0, count - 1)
                        _bx1 = min(float(zone_end), count + 35)
                        # CryptoCove horizontal baseline at breakout level
                        ax.hlines(_bt8, _bx0, _bx1, colors="#1F2328", linewidth=1.4, zorder=5)
                        # Render CryptoCove translucent green target box
                        ax.fill_between([_bx0, _bx1], _bt8, _tp8,
                                        facecolor="#A5D6A7",
                                        alpha=0.60, linewidth=0, zorder=3)
                        ax.plot([_bx0, _bx0, _bx1, _bx1, _bx0],
                                [_bt8, _tp8, _tp8, _bt8, _bt8],
                                color="#388E3C", linewidth=1.1,
                                alpha=0.85, zorder=4)
                        _mx8 = (_bx0 + _bx1) / 2
                        # No arrow inside the box; baseline and target edge are
                        # sufficient and preserve the approved clean design.
                        # CryptoCove profit percentage label at the top
                        _diff = _tp8 - _bt8
                        _pct_gain = (_tp8 / _bt8 - 1.0) * 100.0
                        _ticks = int(round(_diff * 1000)) if _diff < 10 else int(round(_diff))
                        ax.text(_mx8, _tp8 * 1.025,
                                f"{_diff:.4g} ({_pct_gain:.2f}%) {_ticks:,}",
                                color="#1F2328", fontsize=9.0, fontweight="bold",
                                ha="center", va="bottom", zorder=9)
                except Exception:
                    pass
            elif _spot8_box and _lns and str((candidate.metadata or {}).get("engine") or "") == "SPOT":
                # ── Viva 09-22: a spot signal built on ONE broken line (his
                # «شکست خط روند نزولی») carries no wedge width, so the measured
                # box is the trade's own path: live price → last ladder target,
                # drawn the same way (upward, green, value + % label).
                try:
                    _lc9 = float(frame["close"].iloc[-1])
                    _tg9 = [float(x) for x in ((candidate.metadata or {}).get("target_ladder") or {})
                            .get("targets") or []]
                    if _tg9 and _lc9 > 0:
                        _tp9 = max(_tg9)
                        # Round 16: the structural top outranks the ladder's own
                        # last rung when the chart carries one (his CryptoCove law)
                        _sbt9 = float((candidate.metadata or {}).get("spot_box_top") or 0.0)
                        if _sbt9 > _lc9:
                            _tp9 = _sbt9
                        # r37: the box anchors at the broken line's upper edge
                        # (not the live price) and projects UP — never an arrow.
                        try:
                            _bt9 = float(_lns[0]["slope"]) * (count + 2) + float(_lns[0]["intercept"])
                        except Exception:
                            _bt9 = _lc9
                        _bt9 = max(_bt9, _lc9)
                        _tp9 = max(_tp9, _bt9 * 1.004)
                        _h9 = _tp9 - _bt9
                        if _h9 > 0:
                            _bx0, _bx1 = count + 2, count + 2 + max(8, int(future * 0.55))
                            ax.fill_between([_bx0, _bx1], _bt9, _tp9,
                                            color=CHART_THEME["demand"],
                                            alpha=0.30, linewidth=0, zorder=2)
                            ax.plot([_bx0, _bx0, _bx1, _bx1, _bx0],
                                    [_bt9, _tp9, _tp9, _bt9, _bt9],
                                    color=CHART_THEME["demand"], linewidth=0.7,
                                    alpha=0.55, zorder=3)
                            _mx9 = (_bx0 + _bx1) / 2
                            _rng9l = (float(frame["high"].max()) - float(frame["low"].min())) or 1.0
                            _va9l, _yy9l = "bottom", _tp9
                            if _tp9 > float(frame["high"].max()) - 0.05 * _rng9l:
                                _va9l, _yy9l = "top", _tp9 - 0.014 * _rng9l
                            # r37: NO arrow inside the spot box
                            ax.text(_mx9, _yy9l, f"{_price(_h9)} ({_h9 / _lc9 * 100:.1f}%)",
                                    color=CHART_THEME["muted"], fontsize=6.5,
                                    ha="center", va=_va9l, zorder=9)
                except Exception:
                    pass
            # r37 (Viva 09-26, «برچسب ترندلاین نمیخواد و اسم الگوها رو بزنی
            # بردار»): the dark name pills on the right column — TRENDLINE,
            # WEDGE_RISING, CHANNEL_ASCENDING, … — are GONE on every engine.
            # The geometry itself (lines + pivots) still draws; the words live
            # in the Telegram text, not over the chart.

        # TLBREAK: draw the dynamic channel/trendline + parallel bound with
        # thin solid lines (Viva's chart style) using pivot timestamps.
        md = candidate.metadata or {}
        if (not _principal_only65 and md.get("tl_a_ts") and md.get("tl_b_ts")):
            try:
                idx = frame.index
                xa = float(np.searchsorted(idx, pd.Timestamp(str(md["tl_a_ts"]))))
                xb = float(np.searchsorted(idx, pd.Timestamp(str(md["tl_b_ts"]))))
                xanc = float(np.searchsorted(idx, pd.Timestamp(str(md.get("tl_anchor_ts") or md["tl_b_ts"]))))
                pa, pb = float(md["tl_a_price"]), float(md["tl_b_price"])
                if xb > xa:
                    slope = (pb - pa) / (xb - xa)
                    x_end = float(zone_end)
                    # Solid and projected portions share the same canonical
                    # structure weight; dashes/alpha alone identify projection.
                    _tl_target = str(getattr(candidate, "setup_code", "") or "").upper() \
                        in {"TLBREAK", "TECHCLASSIC"}
                    _xlv9 = projection_solid_end(float(count) - 1.0, x_end)
                    ax.plot([xa, _xlv9], [pa, pa + slope * (_xlv9 - xa)],
                            color=CHART_THEME["trend"],
                            linewidth=STRUCTURE_LINE_WIDTH,
                            alpha=0.98 if _tl_target else 0.92, zorder=8,
                            solid_capstyle="round", antialiased=True)
                    if count < x_end - 0.6:
                        ax.plot([_xlv9, x_end],
                                [pa + slope * (_xlv9 - xa), pa + slope * (x_end - xa)],
                                color=CHART_THEME["trend"],
                                linewidth=STRUCTURE_LINE_WIDTH,
                                alpha=0.38 if _tl_target else 0.7,
                                zorder=7, linestyle=(0, (6, 4)), solid_capstyle="butt",
                                antialiased=True)
                    p_anc = float(md["tl_anchor_price"])
                    _xla9 = max(xanc, projection_solid_end(float(count) - 1.0,
                                                            x_end))
                    ax.plot([xanc, _xla9], [p_anc, p_anc + slope * (_xla9 - xanc)],
                            color=CHART_THEME["trend"],
                            linewidth=STRUCTURE_LINE_WIDTH,
                            alpha=0.86 if _tl_target else 0.75, zorder=8,
                            solid_capstyle="round", antialiased=True)
                    if _xla9 < x_end - 0.6:
                        ax.plot([_xla9, x_end],
                                [p_anc + slope * (_xla9 - xanc), p_anc + slope * (x_end - xanc)],
                                color=CHART_THEME["trend"],
                                linewidth=STRUCTURE_LINE_WIDTH,
                                alpha=0.32 if _tl_target else 0.55,
                                zorder=7, linestyle=(0, (6, 4)), solid_capstyle="butt",
                                antialiased=True)
                    stage = md.get("tl_stage", "")
                    pattern_en = (md.get("tl_pattern") or "CHANNEL").upper()
                    if "TECHCLASSIC" in pattern_en:
                        # Viva 2026-09-13 «چرا دوتا تکنوکلاسیک داریم؟» — the badge
                        # chip brands the chart; the corner note must not repeat it.
                        pattern_en = str(md.get("tc_pattern") or "EDGE").upper()
                    lbl = {"JUST_BROKE": f"{pattern_en} BREAK • {md.get('tl_context_tf','').upper()}",
                           "PRE_BREAK": f"{pattern_en} WATCH • {md.get('tl_context_tf','').upper()}"}.get(stage, pattern_en)
                    notes.append((lbl, CHART_THEME["trend"]))
            except Exception as exc:
                print(f"TLB chart line warning: {exc}")

        line_start = max(0, count - 34)
        line_end = count + (5 if _cfm73 else 1)
        # r58: an UPDATE chart is pure structure analysis — the synthetic
        # stop of the render stub («سیگنال ورود نیست») draws no line/label.
        if not (candidate.metadata or {}).get("update_event") and not _is_spot:
            ax.hlines(
                candidate.sl,
                line_start,
                line_end,
                color=CHART_THEME["invalidation"],
                linewidth=1.15,
                linestyles=(0, (6, 3)),
                zorder=7,
            )
            notes.append((f"FIRST STOP  {_price(candidate.sl)}",
                          CHART_THEME["invalidation"]))
        # PINWALL-specific second/risk entry: same candidate metadata and same
        # chart coordinates used by Telegram, so WebApp mirrors the exact line.
        try:
            _pw_e2 = float((candidate.metadata or {}).get("pinwall_entry2") or 0.0)
            if candidate.setup_code in {"PINVAL", "PINWALLQ"} and _pw_e2 > 0:
                ax.hlines(_pw_e2, line_start, line_end,
                          color=CHART_THEME["entry"], linewidth=1.05,
                          linestyles=(0, (3, 2)), zorder=7)
                notes.append((f"PINWALL ENTRY 2  {_price(_pw_e2)}", CHART_THEME["entry"]))
        except Exception:
            pass
        live_price = float(frame["close"].iloc[-1])
        # The forming/event candle is part of ``frame`` and is drawn by the
        # ordinary candle painter.  Its only clock is the bottom-axis tag below;
        # lifecycle stages derive that tag from ``chart_snapshot_at`` so no
        # second wall-clock value can disagree with the candle or price tag.
        # Viva 09-23 («این قیمت نیاز به لیبل جداگانهٔ لایو روی چارت نداره؛ روی
        # همون ستون قیمت‌ها مشخص بشه»): NO floating live pill on the canvas —
        # the live price lives ON the price ladder as a TV-style tag (drawn
        # with the time-axis block below) and the live CLOCK lives on the time
        # axis under the youngest candle, so a glance answers «لایوه یا قدیمی؟».

        sweep_level = candidate.metadata.get("sweep_level")
        if sweep_level:
            ax.hlines(
                float(sweep_level),
                max(0, count - 65),
                count,
                color=CHART_THEME["liquidity"],
                linestyle=(0, (2, 3)),
                linewidth=1.0,
                alpha=0.80,
            )
            notes.append((f"LIQUIDITY SWEEP  {_price(float(sweep_level))}", CHART_THEME["liquidity"]))
        structure_level = candidate.metadata.get("structure_level")
        if structure_level:
            ax.hlines(
                float(structure_level),
                max(0, count - 55),
                count,
                color=CHART_THEME["structure"],
                linestyle=(0, (4, 3)),
                linewidth=0.95,
                alpha=0.78,
            )
            notes.append((f"MSS / BOS  {_price(float(structure_level))}", CHART_THEME["structure"]))

        # Viva 2026-09-14 «این چه استاپ‌هایی هست گذاشتی روی ستاپ‌ها؟!» — an
        # UNCONFIRMED chart shows zone + trendline + invalidation ONLY.
        # Targets/trailing belong to the Confirmed chart; before confirmation
        # a TP line is a rumor painted over someone's plan. (This also removes
        # the TP1-vs-entry-label collision he flagged on ATOM/XLM/BCH.)

        if _cfm73 and not _is_spot:
            # Two immutable TIME anchors own the position tool.  The old painter
            # rebuilt ``count + 4.5`` on every render and then moved the left
            # edge with the zone-width clamp, so the whole tool ran away from
            # the candles.  Projecting persisted timestamps makes later candles
            # enter and eventually leave the original rectangle instead.
            tool_start, tool_end = _position_tool_x_bounds(candidate, frame.index)
            # R99q38i/j (his 10-21, verbatim: «ابزار لانگ و شورت در ابتدای تایید
            # باید به کندل لایو لنگر بشه»): at CONFIRMATION the immutable
            # anchors still own the WIDTH, but the drawn tool is anchored to
            # the live candle — the frame's last row is the forming bar, so the
            # live candle is the FIRST candle inside the tool.  Later lifecycle
            # charts keep the immutable confirmation-bucket rectangle.
            if bool(confirmed) and not (candidate.metadata or {}).get("update_event"):
                _live_x38 = float(count - 1)
                _min_start38 = _live_x38 - 0.5
                if _live_x38 >= 0 and float(tool_start) < _min_start38:
                    _w38 = max(0.5, float(tool_end) - float(tool_start))
                    tool_start = _min_start38
                    tool_end = _min_start38 + _w38
            # Persisted time anchors still own the left edge/width, but no
            # position rectangle may enter the price-ladder guard columns.
            tool_end = min(float(tool_end), float(zone_end))
            if tool_end <= float(tool_start):
                # A stale persisted tool entirely to the right is no longer
                # drawable without violating the ladder guard. Keep its time-
                # based width, but shift that width left of the hard boundary.
                _tool_width = max(0.5, abs(float(tool_end) - float(tool_start)))
                tool_end = float(zone_end)
                tool_start = max(float(count) - 1.0, tool_end - _tool_width)
            _tool_label_x = min(float(tool_end) + 0.35,
                                float(zone_end) + 0.35)

            ladder = (candidate.metadata or {}).get("target_ladder") or {}
            ladder_targets, ladder_weights = _render_ladder_plan(candidate)
            if len(ladder_targets) != 3 or len(ladder_weights) != 3:
                raise ValueError("position tool requires canonical TP1/TP2/TP3")
            _tool_entry = float(candidate.planned_entry)
            _tool_stop = _initial_tool_stop(candidate)
            if _tool_stop <= 0:
                raise ValueError("position tool requires frozen initial stop")

            # The profit slab is three explicit, equal price sections.  It is
            # drawn from the same immutable ladder that execution/lifecycle use;
            # candidate.tp2 is never a private renderer boundary again.
            _profit_edges = [_tool_entry, *[float(x) for x in ladder_targets]]
            _profit_alphas = (0.060, 0.078, 0.096)
            for _seg, (_lo_tp, _hi_tp) in enumerate(
                    zip(_profit_edges[:-1], _profit_edges[1:])):
                ax.fill_between(
                    [tool_start, tool_end], _lo_tp, _hi_tp,
                    color=(CHART_THEME["tp1"] if _seg == 0 else CHART_THEME["tp2"]),
                    alpha=_profit_alphas[_seg], zorder=1,
                )
            ax.fill_between(
                [tool_start, tool_end], _tool_entry, _tool_stop,
                color=CHART_THEME["invalidation"], alpha=0.095, zorder=1,
            )

            _chart_hit = int(ladder.get("hit_index")
                             or (candidate.metadata or {}).get("hit_index") or 0)
            _chart_trailing = float((candidate.metadata or {}).get("current_trailing_sl") or 0)
            _sm_e2 = 0.0
            if (candidate.metadata or {}).get("smart_money_aggregate"):
                try:
                    _cand_e2 = float((candidate.metadata or {}).get("aggregate_entry_2") or 0)
                    if (min(_tool_entry, _tool_stop) < _cand_e2 < max(_tool_entry, _tool_stop)):
                        _sm_e2 = _cand_e2
                        ax.hlines(
                            _sm_e2, tool_start, tool_end,
                            colors=CHART_THEME["entry"], linestyles=(0, (4, 3)),
                            linewidth=1.15, alpha=0.80, zorder=3,
                        )
                except (TypeError, ValueError):
                    _sm_e2 = 0.0
            levels = ([] if (candidate.metadata or {}).get("update_event") else [
                (_tool_entry, "ENTRY 1" if _sm_e2 > 0 else "ENTRY", CHART_THEME["entry"]),
                (_tool_stop, "FIRST STOP", CHART_THEME["invalidation"]),
            ])
            if _sm_e2 > 0 and not (candidate.metadata or {}).get("update_event"):
                levels.insert(1, (_sm_e2, "ENTRY 2", CHART_THEME["entry"]))
            _tpg = (candidate.metadata or {}).get("tp_gates") or {}
            _tp_locked = set(_tpg.get("locked") or [])
            # Display labels are ranked by actual price path, not by the
            # storage order of legacy ladders. LONG: low→high; SHORT: high→low.
            # This fixes charts such as INJ where TP labels appeared 2,5,4,3,1
            # while preserving the underlying target values and lifecycle IDs.
            _display_targets = sorted(
                [(idx, float(level)) for idx, level in enumerate(ladder_targets)],
                key=lambda item: item[1], reverse=(str(candidate.direction).upper() == "SHORT"))
            for _rank, (_idx, level) in enumerate(_display_targets, start=1):
                label = f"TP{_rank}"
                levels.append((float(level), label,
                               CHART_THEME["tp1"] if _rank == 1 else CHART_THEME["tp2"]))
            # Viva 09-23/24 night (13-chart audit): ONE pill per level. The old
            # 3%-merge produced mega-chips («TP4 INFO … · TP5 INFO …») that
            # spilled over the price axis, and near-level pills overlapped.
            # Now: every level gets its own pill; the slot allocator spaces
            # them (LIVE + pattern chips keep their already-taken slots), the
            # guide line always stays at the TRUE level, and the x-clamp below
            # widens the panel so nothing ever crosses the ladder.
            _yr0 = max(float(frame["high"].max()) - float(frame["low"].min()), 1e-9)
            _tol = 0.004 * _yr0          # collapse only near-identical levels
            _tags = list(levels)
            hit_index = int(ladder.get("hit_index") or (candidate.metadata or {}).get("hit_index") or 0)
            trailing_sl = float((candidate.metadata or {}).get("current_trailing_sl") or 0)
            if (hit_index > 0 and trailing_sl > 0
                    and abs(trailing_sl - _tool_stop) > _tol):
                _tags.append((trailing_sl, "SL", CHART_THEME["liquidity"]))
            _groups: list = []
            for level, label, color in _tags:
                for grp in _groups:
                    if abs(grp[0] - float(level)) <= _tol:
                        grp[1].append((label, float(level), color))
                        break
                else:
                    _groups.append([float(level), [(label, float(level), color)]])
            _groups.sort(key=lambda g: float(g[0]))
            # Pills are SPECs here and materialize AFTER the final y-limits
            # exist (the in-render ylim is still autoscale garbage — that was
            # the «pills in the sky» bug). The guide line always draws NOW at
            # the true level. (The interleave idea from the parallel branch —
            # dropping the pills entirely — was tried and Viva rejected it:
            # the pills ARE the tool, 09-23/24.)
            for _lvl, _items in _groups:
                for label, level, color in _items:
                    # r32 (Viva 09-26, «با یک خطچین کمرنگ وصل بشه به عددش»):
                    # every tool level is a FAINT DASHED connector from the
                    # tool to its number/value on the price axis — the old
                    # solid bars boxed the candles in.
                    _is_sl9 = str(label) == "SL"
                    ax.hlines(level, tool_start, tool_end, color=color,
                              linewidth=1.25 if _is_sl9 else 1.0,
                              linestyle=(0, (3, 2)), alpha=0.55,
                              zorder=9 if _is_sl9 else 8)
                # Viva 09-24: numeric tags ride the column; the VALUES print ON
                # the price axis in the TP line's own colour (or live in the
                # confirmation message) — no big labels over candles/tool.
                # r32 (Viva 09-26, «ابزار لانگ فقط شماره داشته باشه …
                # لیبل‌های اطراف ابزار لانگ و شورت رو بردار»): the column next
                # The owner now requires the three sections to be named
                # explicitly: TP1 / TP2 / TP3. ENTRY/FIRST STOP remain in the
                # ledger/axis while the TP pills stay attached to the frozen
                # right edge of the position tool.
                def _is_tp_rank(_value) -> bool:
                    _text = str(_value)
                    return _text.startswith("TP") and _text[2:].isdigit()
                if all(_is_tp_rank(_lb) for _lb, _pc, _c in _items):
                    _right_specs.append((
                        float(_lvl),
                        "  ·  ".join(str(_lb) for _lb, _pc, _c in _items),
                        _items[-1][2]))
                for _lb, _pc, _c in _items:
                    if (_is_tp_rank(_lb)
                            or str(_lb) in ("SL", "ENTRY", "ENTRY 1", "ENTRY 2", "FIRST STOP")):
                        _axis_tags.append((float(_pc), _price(_pc), _c))
            # (Viva 2026-09-11) slanted PROJECTED-SCENARIO arrows removed from
            # confirmed charts too — the tagged TP ladder lines above are the
            # direction, drawn at true price levels, not guessed angles.

            # Viva 09-20 round 10: the R:R read-out is gone from the chart
            # panel too (his charts carried stale/negative ratios like
            # "R:R -0.13 / 0.38", which he crossed out — R:R is not part of
            # the decision any more, so it is not part of the picture).
            # Viva 09-21: «PATH 0.00%» on a confirmed chart was one of the
            # broken read-outs — a path that does not exist is not printed.
            _pathp8 = float(((candidate.metadata or {}).get("target_ladder") or {})
                            .get("path_pct") or 0.0)
            # r32 (Viva 09-26, «SCORE 0/10 در باکس» vs «امتیاز ۹ در متن»):
            # lifecycle/legacy rows can carry score=0 — show the publish-time
            # snapshot, and print NO score line at all rather than a wrong 0.
            _sc32 = (int(getattr(candidate, "score", 0) or 0)
                     or int((candidate.metadata or {}).get("publish_score") or 0))
            info = (
                f"{candidate.direction}  •  {_style_disp(candidate)}\n"
                f"SETUP  {public_setup_name(candidate.setup_code)}"
            )
            _sm_tier = str((candidate.metadata or {}).get("aggregate_tier_label") or "").strip().upper()
            if (candidate.metadata or {}).get("smart_money_aggregate"):
                if _sm_tier:
                    info += f"\nTIER  {_sm_tier}"
            elif _sc32 > 0:
                info += f"\nSCORE  {_sc32}/10"
            if _pathp8 >= 0.5:
                info += f"\nPATH  {_pathp8:.2f}%  → 3 PARTS"
            _posi = ax.get_position()
            fig.text(
                _posi.x0 + 0.012,
                _posi.y0 + _posi.height - 0.028,
                info,
                ha="left",
                va="top",
                color=CHART_THEME["text"],
                fontsize=7.4,
                linespacing=1.4,
                zorder=25,
                bbox={
                    "boxstyle": "round,pad=0.55",
                    "facecolor": CHART_THEME["figure"],
                    "edgecolor": CHART_THEME["grid"],
                    "alpha": 0.88,
                },
            )

        # Swing highs/lows of the visible window — «سقف و کف» printed as clean
        # dotted guides (no text over candles, label goes to the corner stack).
        try:
            from analysis.indicators import pivots as _piv
            ph, pl = _piv(frame.reset_index(), 2, 2)
            if ph:
                hi = max(p["price"] for p in ph[-6:])
                ax.hlines(float(hi), max(0, count - 50), count - 0.5,
                          color=CHART_THEME["invalidation"], linestyle=(0, (1, 3)),
                          linewidth=0.8, alpha=0.5, zorder=4)
                notes.append((f"SWING HIGH  {_price(float(hi))}", CHART_THEME["invalidation"]))
            if pl:
                lo = min(p["price"] for p in pl[-6:])
                ax.hlines(float(lo), max(0, count - 50), count - 0.5,
                          color=CHART_THEME["demand"], linestyle=(0, (1, 3)),
                          linewidth=0.8, alpha=0.5, zorder=4)
                notes.append((f"SWING LOW  {_price(float(lo))}", CHART_THEME["demand"]))
        except Exception:
            pass

        # ── Viva v7.6 · valid trading range overlay ──────────────────────
        # If the frame contains a real range (top & bottom validated by >=2
        # pivot touches each), draw both boundaries across the chart and say
        # plainly whether price is INSIDE it (entry blocked until a break).
        if _CHART_RANGE_OVERLAY and not md.get("tc_clean"):
            try:
                from analysis.indicators import pivots as _rng_piv

                _reset = frame.reset_index()
                _rph, _rpl = _rng_piv(_reset, 3, 3)
                _tr = (frame["high"] - frame["low"]).tail(14)
                _atr_now = float(_tr.mean()) if len(_tr) else 0.0
                last_close = float(frame["close"].iloc[-1])
                if _atr_now > 0 and len(_rph) >= 2 and len(_rpl) >= 2:
                    def _validated(piv_list):
                        levels = []
                        for piv in piv_list:
                            price = float(piv["price"])
                            if any(abs(price - lv) <= 0.45 * _atr_now for lv in levels):
                                continue
                            touches = sum(
                                1 for p2 in piv_list
                                if abs(float(p2["price"]) - price) <= 0.55 * _atr_now
                            )
                            if touches >= 2:
                                levels.append(price)
                        return levels

                    his = _validated(_rph)
                    los = _validated(_rpl)
                    if his and los:
                        rhi = min(his, key=lambda v: abs(v - last_close))
                        rlo = min(los, key=lambda v: abs(v - last_close))
                        if rlo < rhi and (rhi - rlo) >= 2.2 * _atr_now:
                            # ── Viva 09-22 (round 16): the full-width RANGE
                            # hlines are GONE — «یک خط طوسی ادامه میده اونم
                            # باز می‌افته روی کندل لایو و دید رو کور میکنه ..
                            # اونم حذف بشه». The corner notes + the INSIDE/
                            # OUTSIDE verdict keep the information; the candles
                            # keep the view.
                            notes.append((f"RANGE HIGH  {_price(rhi)}", CHART_THEME["invalidation"]))
                            notes.append((f"RANGE LOW  {_price(rlo)}", CHART_THEME["demand"]))
                            if rlo <= last_close <= rhi:
                                notes.append(("INSIDE RANGE · wait for a valid break", CHART_THEME["muted"]))
                            else:
                                notes.append(("RANGE BROKEN · outside the range", CHART_THEME["muted"]))
            except Exception as exc:
                print(f"Range overlay warning: {exc}")

        # ── VIVA-TLBREAK validated geometry overlay ─────────────────────
        # r613: the ALBROX zone lane carries the same two-edge guarantee —
        # «یک ترند میکشه بالایی رو نمیکشه» applies to every break lane.
        # R99q14 (his 10-16 question: «چرا بعضی چارت‌های پینوال پترن و ترندلاین
        # نمی‌کشه روش؟»): the validated-edge overlay used to run ONLY for the
        # TLBREAK / ALBROX_ZONE variants, so a PINVAL chain that carries its own
        # viva_upper_points / viva_lower_points (47/60 of the live chains DO)
        # never had them painted. It now runs for ANY futures chain that carries
        # an edge set — the anti-clutter rule inside keeps it honest (an edge
        # already drawn by the pattern painter is skipped).
        _has_edges9 = bool(md.get("viva_upper_points") or md.get("viva_lower_points"))
        # Legacy point-to-line coordinate fitting is retained only for the
        # frozen TECHCLASSIC reference renderer. Every other setup must arrive
        # with the exact detector-owned equation painted by the principal
        # pattern branch above; no display-window refit/fallback is permitted.
        if (not _principal_only65 and _has_edges9
                and str(candidate.setup_code or "").upper() == "TECHCLASSIC"):
            try:
                _atr_ov9 = float((frame["high"] - frame["low"]).tail(14).mean() or 0.0)

                def _covered9(_key, _y_now, _y_prev=None):
                    """True when a DRAWN pattern line of the same side already sits
                    on this level (his «دید رو کور می‌کنه»): never paint an edge
                    twice. 0.45 ATR at the live bar — plus, since R99q17, a
                    RELATIVE tolerance (0.35 % of price): on a 15m frame the ATR
                    is a fraction of a percent, so the detector's own fit of an
                    edge and the validated-pivots fit of the SAME edge sat a
                    whole trendline apart and both were painted (his ETH 15M
                    PINVAL showed one trendline twice)."""
                    try:
                        if _atr_ov9 <= 0:
                            return False
                        # R99q17 (his ETH 15M PINVAL: the SAME upper trendline
                        # painted twice, 0.6 % apart): two fits of one edge
                        # (the detector's and the validated-pivots fit) never
                        # agree to the cent, so a cents-tight tolerance could
                        # not see them. The test is now a STRUCTURAL one — same
                        # side within 2 % of price — and the 60-bar witness
                        # below keeps genuinely different edges alive.
                        _tol9 = max(0.9 * _atr_ov9, 0.02 * float(frame["close"].iloc[-1]))
                        _want = (("HIGH", "UPPER") if _key == "viva_upper_points"
                                 else ("LOW", "LOWER"))
                        for _pp9 in (_draw_pats or []):
                            for _ll9 in (_pp9.get("lines") or []):
                                if str(_ll9.get("side") or "").upper() not in _want:
                                    continue
                                if abs(float(_line_y_cal(_ll9, int(count))) - float(_y_now)) > _tol9:
                                    continue
                                # R99q17: a coincidence at ONE bar is not enough —
                                # the two fits of the same edge stay close along
                                # the tape, a genuinely different edge diverges.
                                if _y_prev is not None:
                                    try:
                                        if abs(float(_line_y_cal(_ll9, int(count) - 60))
                                               - float(_y_prev)) > _tol9:
                                            continue
                                    except Exception:
                                        pass
                                return True
                    except Exception:
                        return False
                    return False
                def _wild_line9(_mode, _sl, _ic, _fr, _sides):
                    """R99q19 WILD-LINE GATE (his 10-16: «ترندلاین‌های ول از گذشته»).

                    A fitted edge must live near the tape WHERE IT IS DRAWN. The
                    test is LOCAL: at each end of the drawn segment, the line's
                    value is compared with the candle envelope of that stretch
                    (±20 bars) plus 2 ATR. The global envelope was not enough —
                    his DASH 4H carried a hull that started 25 points (18 ATR)
                    above the local highs while still passing the whole-window
                    check, because an older peak sat inside the frame.
                    The alert's OWN pattern lines never come through here: this
                    gate guards the fitted fallbacks only.
                    """
                    try:
                        _n9 = int(count)
                        _a9 = float((_fr["high"] - _fr["low"]).tail(14).mean() or 0.0)
                        if _a9 <= 0:
                            return False
                        _hi = _fr["high"].to_numpy(dtype=float)
                        _lo = _fr["low"].to_numpy(dtype=float)
                        for _x9 in (int(max(0, _sides)), _n9):
                            _i0 = max(0, _x9 - 20)
                            _i1 = min(len(_hi), _x9 + 21)
                            if _i1 <= _i0:
                                continue
                            _lv = float(_hi[_i0:_i1].max())
                            _ll = float(_lo[_i0:_i1].min())
                            _y9 = (10 ** (_sl * _x9 + _ic)) if _mode == "log" \
                                else (_sl * _x9 + _ic)
                            if _y9 > _lv + 2.0 * _a9 or _y9 < _ll - 2.0 * _a9:
                                return True
                    except Exception:
                        return False
                    return False

                _up0 = md.get("viva_upper_points") or []
                _lo0 = md.get("viva_lower_points") or []
                # r51 (Viva 09-27): on a chart TF whose window predates the
                # stored pivots, the timestamp re-anchor collapses them onto
                # x≈0 and the channel's LOWER line vanishes into a fan of
                # steep red lines. Each TF re-fits BOTH edges on its own tape.
                # r60.3 law: the stored pattern-TF pivots are PROJECTED by
                # time onto this frame (THE same line everywhere). The old
                # per-TF refit replaced the 4h/1h pattern with a foreign LTF
                # line — his «ترندلاین‌ها گاهی بی‌منطق/تاریخ‌گذشته» complaint.
                # Refit remains ONLY as the fallback when nothing was stored.
                _proj_up = _proj_lo = False
                def _frozen_points(_raw):
                    _out = []
                    for _p in (_raw or []):
                        _ts = _p.get("timestamp") or _p.get("ts") or _p.get("bar_ts")
                        if _ts is None or str(_ts).strip().lower() in {"", "none", "null", "nat", "nan"}:
                            return []
                        try:
                            _stamp = pd.Timestamp(_ts)
                            if pd.isna(_stamp):
                                return []
                            _out.append({"timestamp": _stamp.isoformat(),
                                         "price": float(_p.get("price"))})
                        except Exception:
                            return []
                    return _out if len(_out) >= 2 else []
                _up0 = _frozen_points(_up0)
                _lo0 = _frozen_points(_lo0)
                _proj_up = bool(_up0) and not _viva_points_native(_up0, frame)
                _proj_lo = bool(_lo0) and not _viva_points_native(_lo0, frame)
                # The VALID UPPER/LOWER draw loop below re-reads the metadata;
                # it must paint the SAME per-TF refit points — the foreign
                # originals are what killed the lower line (tz/clamp crash
                # aborted the whole overlay, WLD 09-27).
                md["viva_upper_points"] = _up0
                md["viva_lower_points"] = _lo0
                if len(_up0) >= 2 and len(_lo0) >= 2:
                    try:
                        def _fitpts(pts):
                            xs_ = [float(np.searchsorted(frame.index, pd.Timestamp(str(p.get("timestamp"))))) for p in pts]
                            ys_ = [float(p["price"]) for p in pts]
                            if not all(math.isfinite(v) for v in xs_ + ys_) \
                                    or max(xs_) - min(xs_) < 1e-9:
                                raise ValueError("degenerate fit span")
                            s_, b_ = _least_squares_pair(xs_, ys_)
                            return s_, b_
                        # Viva 09-18: the grey-blue band between the two
                        # valid lines («سایه آبی پشتش») is GONE — lines only.
                    except Exception:
                        pass
                _fits9 = {}
                for key, color, label in (("viva_upper_points", CHART_THEME["supply"], "VALID UPPER LINE"), ("viva_lower_points", CHART_THEME["demand"], "VALID LOWER LINE")):
                    points = md.get(key) or []
                    if len(points) < 2:
                        continue
                    # r60.3: xs come from TIME PROJECTION of the pattern's own
                    # pivots (outside-window pivots extrapolate, never clamp)
                    # — searchsorted here used to pin pre-window pivots to x=0
                    # and bend the line into a fan.
                    ys = [float(p["price"]) for p in points]
                    xs = _viva_points_xs(points, frame)
                    if len(xs) < 2 or not all(math.isfinite(v) for v in xs + ys) \
                            or max(xs) - min(xs) < 1e-9:
                        continue
                    # Phase-3: log-space fit when the log axis is live & span>3%
                    _mode9, slope, intercept = _pivot_line_fit(ax, frame, xs, ys)
                    # Viva Steep-Slope Guard: A trendline cannot be vertical!
                    _atr_chk = float((frame["high"] - frame["low"]).tail(14).mean() or 0.0)
                    if _atr_chk > 0 and _mode9 != "log" and abs(slope) > 1.25 * _atr_chk:
                        continue  # skip vertical artifact lines
                    if _mode9 == "log" and abs(slope) > 0.025:
                        continue  # skip vertical artifact in log space
                    # R99q14 anti-clutter: the pattern painter may already have
                    # drawn this very edge — then the validated line adds noise.
                    _y_now9 = (10 ** (slope * count + intercept)) if _mode9 == "log" \
                        else (slope * count + intercept)
                    _y_prev9 = None
                    try:
                        _y_prev9 = (10 ** (slope * max(0, count - 60) + intercept)) \
                            if _mode9 == "log" else (slope * max(0, count - 60) + intercept)
                    except Exception:
                        _y_prev9 = None
                    if _covered9(key, _y_now9, _y_prev9):
                        continue
                    if _wild_line9(_mode9, slope, intercept, frame, min(xs)):
                        continue
                    _fits9[key] = (xs, ys, _mode9, slope, intercept, color, label)
                # No zone-lane hull and no missing-side shell is fitted here.
                # A setup with no alert-time edge draws no edge; a one-sided
                # setup remains one-sided.  Detection owns geometry.
                # r54 (his «ترند بالا و پایین دو تا روی هم افتاده»): a converging
                # pair must END AT ITS APEX — projecting both dashed edges to
                # the canvas edge paints collapsed overlapping lines across the
                # live candles (LIT 09-28). Converging lines stop where they
                # meet; diverging pairs keep the full canvas.
                _apex9 = None
                if "viva_upper_points" in _fits9 and "viva_lower_points" in _fits9:
                    _u9, _l9 = _fits9["viva_upper_points"], _fits9["viva_lower_points"]
                    if _u9[2] == _l9[2] and abs(_u9[3] - _l9[3]) > 1e-12:
                        try:
                            _ax9 = (_l9[4] - _u9[4]) / (_u9[3] - _l9[3])
                            _canvas9 = float(zone_end)
                            if max(0.0, min(_u9[0][0], _l9[0][0])) < _ax9 < _canvas9:
                                _apex9 = _ax9
                        except Exception:
                            _apex9 = None
                # R99q15: the algebra above needs BOTH edges in the SAME fit mode
                # (log/log or lin/lin). On his UNI 30M the pair was mixed, so the
                # apex was None and the projection ran to the canvas edge as two
                # headless dashes. The meeting point is now solved by bisection on
                # the painter's own y-function — mode-agnostic.
                if _apex9 is None and len(_fits9) >= 2:
                    try:
                        _ks9 = sorted(_fits9)
                        _u9b = _fits9["viva_upper_points"] if "viva_upper_points" in _fits9 else _fits9[_ks9[-1]]
                        _l9b = _fits9["viva_lower_points"] if "viva_lower_points" in _fits9 else _fits9[_ks9[0]]
                        _fu9 = (lambda _x: 10 ** (_u9b[3] * _x + _u9b[4])) if _u9b[2] == "log" \
                            else (lambda _x: _u9b[3] * _x + _u9b[4])
                        _fl9 = (lambda _x: 10 ** (_l9b[3] * _x + _l9b[4])) if _l9b[2] == "log" \
                            else (lambda _x: _l9b[3] * _x + _l9b[4])
                        _lo9b, _hi9b = float(max(0.0, min(_u9b[0][0], _l9b[0][0]))), \
                            float(zone_end)
                        _ga9 = _fu9(_lo9b) - _fl9(_lo9b)
                        _gb9 = _fu9(_hi9b) - _fl9(_hi9b)
                        if _ga9 == 0.0:
                            _apex9 = _lo9b
                        elif _ga9 * _gb9 < 0:
                            for _ in range(48):
                                _md9b = 0.5 * (_lo9b + _hi9b)
                                if (_fu9(_md9b) - _fl9(_md9b)) * _ga9 > 0:
                                    _lo9b = _md9b
                                else:
                                    _hi9b = _md9b
                            _apex9 = 0.5 * (_lo9b + _hi9b)
                    except Exception:
                        _apex9 = None
                # ── R64.1f CHANNEL GUIDE (his 10-03 ADA 4h: «کانال این چارت
                # چرا رسم نشده؟») ── only ONE structural edge validated, yet a
                # true parallel through the strongest OPPOSITE extreme makes
                # it a channel. Synthesize the far edge ONCE as a faint guide
                # line (same family styling), never as a trade line: 1.2–9×ATR
                # wide only, and it is skipped entirely when a converging
                # pair would fight the apex law.
                # Law G1: Never fabricate artificial parallel lines (CHANNEL GUIDE) out of thin air.
                # Only genuine validated pivot-backed lines are drawn.
                for key, (xs, ys, _mode9, slope, intercept, color, label) in _fits9.items():
                    def _fy9(_x9, _s=slope, _b=intercept, _m=_mode9):
                        return 10 ** (_s * _x9 + _b) if _m == "log" else _s * _x9 + _b
                    def _fx9(_p9, _s=slope, _b=intercept, _m=_mode9):
                        return (math.log10(_p9) - _b) / _s if _m == "log" else (_p9 - _b) / _s
                    # Viva 2026-09-11 (v2, the «هرچی میگم انجام نمیشه» fix): the
                    # edge spans the WHOLE frame — from the first bar where it
                    # is inside the visible price range (major-pivot start),
                    # solid through LIVE, dashed past it to the canvas edge
                    # (r54: or to the APEX of the converging pair).
                    x_edge = float(zone_end)
                    if _apex9 is not None:
                        x_edge = min(x_edge, max(0.0, _apex9))
                    _pmin = float(frame["low"].min())
                    _pmax = float(frame["high"].max())
                    # Viva Trendline Clean Drawing Law: A trendline / pattern edge MUST strictly
                    # start from its own first defining pivot (min(xs)), NEVER extrapolated to chart floor/ceiling!
                    # R99l: AT the first pivot (the 3% air contradicted
                    # the law above it).
                    # ── R99q15 HEADLESS-LINE LAW (his 10-16, verbatim: «تکنوکلاسیک
                    # هنوز … یک خط بی‌سرو ته میکشه»): a stored edge whose oldest
                    # pivots sit BEFORE the visible window used to be clamped to
                    # x=0 — a bold line entering the frame from nowhere, with no
                    # pivot anywhere near its head (UNI 30M TECHCLASSIC). The
                    # solid line now starts at the first pivot INSIDE the frame;
                    # an edge with NO in-frame pivot at all is context, not the
                    # trade line, so it paints faint (far style).
                    _in_xs9 = [float(_x) for _x in xs if -1.5 <= float(_x) <= count + 0.5]
                    if _in_xs9:
                        x0 = max(0.0, min(_in_xs9) - 1.0)
                    else:
                        x0 = max(0.0, min(xs))
                    # Projection law: solid through LIVE + 6 bars, dashed after.
                    _solid_to36 = projection_solid_end(float(count) - 1.0, x_edge)
                    x1 = min(max(xs) + 0.15 * max(1.0, max(xs) - min(xs)), x_edge, _solid_to36)
                    _xr = max(x1, min(x_edge, _solid_to36))
                    # r61.3-R62 FAR-FLOAT LAW (Viva 09-30, STX 15M/30M: the
                    # «trendline» floated FAR BELOW the whole window — a bold
                    # red main line nobody touched in days): a stored edge
                    # whose value at LIVE is >2.5×ATR away from the close AND
                    # whose newest pivot is ≥40 bars old is CONTEXT, not the
                    # trade line — it paints thin/faint (far-major style).
                    _far9 = False
                    try:
                        _atr9v = float((frame["high"] - frame["low"]).tail(14).mean() or 0.0)
                        _cl9v = float(frame["close"].iloc[-1])
                        _y9v = _fy9(min(_xr, count))
                        _far9 = bool(_atr9v > 0 and max(xs) < count - 40
                                     and abs(_y9v - _cl9v) > 2.5 * _atr9v)
                        if not _in_xs9:
                            _far9 = True       # headless (R99q15): context only
                    except Exception:
                        _far9 = False
                    # R67 (Viva 10-03: «چرا نازک و خاکستری و ادامه خط چین
                    # سبز؟»): a FAR edge keeps its OWN hue at a readable
                    # weight — the trade's own pattern may never fade into a
                    # gray hair (INJ/RENDER/FIL round-7 charts). De-emphasis
                    # is alpha + a thinner projection dash, never recoloring.
                    _col9 = color
                    _refit99q17 = "REFIT" in str(label)
                    _lw9 = STRUCTURE_LINE_WIDTH
                    _al9 = 0.72 if _far9 else 0.95
                    if _refit99q17:
                        _al9 = 0.5      # context, not a trade line

                    # ── R99q20 EDGE-HEAD AT THE WINDOW EDGE (his 10-16: «حتی اگر
                    # از بالا وارد می‌شه از گوشهٔ بالای سمت چپ وارد بشه تا اون
                    # پترن بهترین نما رو داشته باشه»). The r-99q15 head law stops
                    # a line at its oldest pivot — right for a HEADLESS line, but
                    # it also leaves a live edge entering the picture 30 % across
                    # the top border. When the head IS inside the window and the
                    # line's value at the window's left edge stays within the ATR
                    # envelope, the edge is drawn from that left edge: it enters
                    # at the top-left corner, TradingView-style. Off by default
                    # until he approves the test render (VIVA_PATTERN_EXTEND_LEFT).
                    try:
                        if str(os.getenv("VIVA_PATTERN_EXTEND_LEFT", "0") or "0").strip() \
                                in ("1", "true", "True") and _in_xs9:
                            _xw9 = float(ax.get_xlim()[0])
                            if x0 > _xw9 + 1.0:
                                _yw9 = float(_fy9(_xw9))
                                _atr9w = float((frame["high"] - frame["low"]).tail(14).mean() or 0.0)
                                _cap9w = _atr9w * float(os.getenv("VIVA_PATTERN_TOP_ATR", "8.0") or 8.0)
                                if (math.isfinite(_yw9) and _yw9 > 0
                                        and (not _atr9w or _yw9 <= _pmax + _cap9w)
                                        and (not _atr9w or _yw9 >= _pmin - _cap9w)):
                                    x0 = _xw9
                    except Exception:
                        pass
                    ax.plot([x0, _xr], [_fy9(x0), _fy9(_xr)],
                            color=_col9, linewidth=_lw9, alpha=_al9, zorder=7, solid_capstyle="round")
                    _resolved99 = bool(_apex9 is not None and _apex9 <= count + 0.6)
                    if _resolved99:
                        # ── R99q15 RESOLVED-PATTERN NO-TAIL LAW (his 10-16,
                        # verbatim: «هنوز یک خط بی‌سر و ته می‌کشه»). Once the two
                        # edges have MET (apex at/before LIVE) the pattern is
                        # finished: the old code fanned BOTH edges from the apex
                        # to LIVE and, on a mixed fit mode, on to the canvas
                        # edge — two headless dashes crossing the live candles
                        # (UNI 30M TECHCLASSIC: a red dash descending under a
                        # LONG signal). The trade tool owns the forward story;
                        # the pattern now STOPS at its apex.
                        pass
                    elif _xr < x_edge - 0.6:
                        # r60.6 (his ONDO note): the projection past LIVE is
                        # the actionable half of a broken line — draw it BOLD
                        # so the break + projection read at a glance.
                        # R99q15: reached only when the pair is STILL converging
                        # ahead of LIVE (apex > count) — the dash then has a head
                        # at LIVE and a tail AT the apex.
                        ax.plot([_xr, x_edge], [_fy9(_xr), _fy9(x_edge)],
                                color=_col9, linewidth=STRUCTURE_LINE_WIDTH,
                                alpha=.95 if not _far9 else 0.5, zorder=6,
                                linestyle=(0, (5, 3)), solid_capstyle="butt")
                    try:
                        if os.getenv("VIVA_Q15_DEBUG"):
                            print(f"[q15ov] {label} x0={x0:.1f} xr={_xr:.1f} count={count} "
                                  f"x_edge={x_edge:.1f} apex={_apex9} far={_far9} "
                                  f"fits={sorted(_fits9)}")
                    except Exception:
                        pass
                    # r61.3-R62 legacy: «the structure must still REACH LIVE» drew a
                    # dash from the apex to the live bar. R99q15 RETIRES it — on a
                    # resolved pair that dash is exactly his «خط بی‌سر و ته» (no head
                    # at the apex, no tail in the future). A converging pair ahead of
                    # LIVE keeps its projection through the branch above.
                    _draw_techclassic_pivot_circles(
                        ax, candidate, xs, ys, s=42, color=CHART_THEME["panel"],
                        edgecolors=_col9, linewidths=1.7, zorder=9)
                    _gr29 = str((candidate.metadata or {}).get("pattern_grade") or "")
                    _tp29 = (candidate.metadata or {}).get("pattern_taps") or {}
                    _tp29s = ""
                    if _tp29:
                        _tp29s = " · %s/%s" % (_tp29.get("upper", "?"), _tp29.get("lower", "?"))
                    notes.append((f"{label} · {len(xs)} PIVOTS" + (" · FAR" if _far9 else "")
                                  + (f" · GRADE {_gr29}" if _gr29 else "") + _tp29s, _col9))
                # ── r61.3-R62 SHELL GUARANTEE: a stored set may still paint
                # fewer than TWO edges (a one-sided range break, a side lost
                # to a degenerate fit — DOT 15M / ETHFI 1H / STX 1H). The
                # missing side is fitted on THIS frame and drawn here.
                # Law G1: Single-line breakouts are legitimate; do not synthesize a fake second edge
                # through a renderer-side fallback that floats in mid-air.
                line = md.get("viva_breakout_line") or md.get("viva_break_line")
                if line:
                    _bl_term = float(zone_end)
                    _bl_solid = projection_solid_end(float(count) - 1.0, _bl_term)
                    ax.hlines(float(line), max(0, count - 45), _bl_solid,
                              color=CHART_THEME["structure"],
                              linewidth=STRUCTURE_LINE_WIDTH,
                              linestyles="-", zorder=6)
                    if _bl_term > _bl_solid:
                        ax.hlines(float(line), _bl_solid, _bl_term,
                                  color=CHART_THEME["structure"],
                                  linewidth=STRUCTURE_LINE_WIDTH,
                                  linestyles=(0, (5, 3)), alpha=0.55, zorder=6)
                    notes.append((f"BREAK LINE  {_price(float(line))}", CHART_THEME["structure"]))
                zone = md.get("viva_retest_zone")
                # ── R99q36f (his 10-20, the thousandth time: «من اصلا درک نمی‌کنم
                # کدوم گیتی وجود داره که جلوی تایید های تکنوکلاسیک و تی ال بریک
                # و آلبروکس رو بعد از بریک ها میگیره؟؟ نواحی مختص پینوال هستن»).
                # The CONFIRM law was already right (TC/TLBREAK confirm on the
                # line close only — quality_engine's pure-break lane skips the
                # zone edge entirely), but the CHART still painted a RETEST ZONE
                # band and a «RETEST ZONE» chip on every TC/TLBREAK card, so the
                # picture told him zones were deciding. Zones are drawn (and
                # named) only for the zone family and ALBROX — the two lanes he
                # himself gave to zone confirmation.
                _zone_fam36 = str(getattr(candidate, "setup_code", "") or "").upper() in {
                    "PINVAL", "PINWALL", "PINWALLQ", "ZONE", "RANGE", "ALBROX"}
                if zone and len(zone) == 2 and _zone_fam36:
                    lo, hi = sorted(map(float, zone))
                    ax.fill_between([max(0, count - 35), float(zone_end)], lo, hi,
                                    color=CHART_THEME["liquidity"], alpha=.08, zorder=1)
                    notes.append(("RETEST ZONE", CHART_THEME["liquidity"]))
                proj = md.get("tc_projection")
                if proj:
                    try:
                        p_from = float(proj.get("from")); p_to = float(proj.get("to"))
                        d = str(proj.get("direction") or "LONG").upper()
                        # ── r37 (Viva 09-26, «برخی از تارگت ها احمقانه هستن …
                        # در روزانه در ena مثلا»): the raw measured move may
                        # fantasise (+9.8% on a 15m chart, AERO 09-26). A
                        # projection that outruns the trade's own ladder (or
                        # the TF sanity band) is NOT drawn — the ladder pills
                        # are the targets; a fantasy line only misleads.
                        _lc37 = float(frame["close"].iloc[-1])
                        _lad37 = [float(v) for v in ((candidate.metadata or {})
                                   .get("target_ladder") or {}).get("targets") or []]
                        _PROJ_CAP = {"15m": 0.05, "30m": 0.06, "1h": 0.08, "2h": 0.09,
                                     "4h": 0.11, "8h": 0.12, "12h": 0.13, "1d": 0.15}
                        _cap37 = _lc37 * _PROJ_CAP.get(_chart_tf, 0.15)
                        if d == "LONG":
                            _lim37 = min(max(_lad37) * 1.01, _lc37 + _cap37) if _lad37 else _lc37 + _cap37
                            _insane37 = p_to > _lim37
                        else:
                            _lim37 = max(min(_lad37) * 0.99, _lc37 - _cap37) if _lad37 else _lc37 - _cap37
                            _insane37 = p_to < _lim37
                        if _insane37:
                            proj = None
                    except Exception:
                        pass
                # ── R99q29 HONEST BOX END (his 10-19 reference
                # BADREF_geo_8H-skybox: a +65.8% box into a months-old
                # ceiling). `_PROJ_CAP` above is a flat % guess per TF; this
                # clamp uses REAL structure from the very frame being drawn,
                # so the box ends at the same-TF level or not at all. Render
                # side only — the TL-break engines stay byte-identical.
                if proj:
                    try:
                        from analysis.geometry_v2 import (clamp_box_end,
                                                          structural_ceiling,
                                                          structural_floor)
                        _pdx29 = str(proj.get("direction") or "LONG").upper()
                        _lc29 = float(frame["close"].iloc[-1])
                        _ref29 = (structural_ceiling(frame, _lc29) if _pdx29 == "LONG"
                                  else structural_floor(frame, _lc29))
                        if _ref29:
                            _raw29 = float(proj.get("to"))
                            _new29, _src29 = clamp_box_end(_raw29, _ref29, _pdx29)
                            if _src29 == "CEILING" and _new29 > 0:
                                proj = dict(proj, to=_new29, box_end="CEILING",
                                            box_end_ref=_ref29)
                                if isinstance(candidate.metadata, dict):
                                    candidate.metadata["tc_projection_clamped"] = {
                                        "raw": _raw29, "to": _new29, "ref": _ref29}
                    except (KeyError, TypeError, ValueError, IndexError):
                        proj = dict(proj or {})   # never crash a chart over a clamp
                if proj:
                    try:
                        p_from = float(proj.get("from")); p_to = float(proj.get("to"))
                        d = str(proj.get("direction") or "LONG").upper()
                        col = CHART_THEME["demand"] if d == "LONG" else CHART_THEME["supply"]
                        if md.get("tc_clean"):
                            # family style (same as TLBREAK/ALBROX previews): dashed
                            # level + small right-edge tag — no giant projection box
                            bx1 = float(zone_end)
                            for lvl, tag in ((p_to, "TC TARGET"),
                                             *(  [(float(md["tc_mid"]), "TC MID")] if md.get("tc_mid") else [])):
                                if lvl <= 0:
                                    continue
                                ax.hlines(lvl, count - 1, bx1, color=col, linewidth=1.0,
                                          linestyles=(0, (4, 3)), zorder=6)
                                ax.text(bx1, lvl, f"{tag}  {_price(lvl)}", color="white",
                                        fontsize=7.5, fontweight="bold", ha="right", va="center", zorder=9,
                                        bbox=dict(boxstyle="round,pad=0.28", facecolor=col, edgecolor="none"))
                        else:
                            # Viva 2026-09-11: the giant projection RECTANGLE is
                            # deleted everywhere — even a non-clean candidate now
                            # renders the tagged-level style instead of a box.
                            bx1 = float(zone_end)
                            ax.hlines(p_to, count - 1, bx1, color=col, linewidth=1.0,
                                      linestyles=(0, (4, 3)), zorder=6)
                            ax.text(bx1, p_to, f"TARGET  {_price(p_to)}", color="white",
                                    fontsize=7.5, fontweight="bold", ha="right", va="center", zorder=9,
                                    bbox=dict(boxstyle="round,pad=0.28", facecolor=col, edgecolor="none"))
                        notes.append((f"MEASURED TARGET  {_price(p_to)}", col))
                    except Exception:
                        pass
                bbase = md.get("tc_base")
                if bbase and len(bbase) == 2 and not md.get("tc_clean"):
                    try:
                        blo, bhi = sorted((float(bbase[0]), float(bbase[1])))
                        x0b = max(0, count - 9)
                        ax.fill_between([x0b, count], blo, bhi, color=CHART_THEME["muted"],
                                        alpha=0.10, zorder=2)
                        ax.plot([x0b, count, count, x0b, x0b], [blo, blo, bhi, bhi, blo],
                                color=CHART_THEME["muted"], linewidth=1.0, alpha=0.7, zorder=5)
                        ax.hlines((blo + bhi) / 2, x0b, count, color=CHART_THEME["muted"],
                                  linestyles=(0, (4, 3)), linewidth=0.8, alpha=0.7, zorder=5)
                        notes.append(("BASE BOX", CHART_THEME["muted"]))
                    except Exception:
                        pass
                watch_points = ([] if _principal_only65 else
                                (md.get("viva_watch_points") or []))
                if len(watch_points) == 2:
                    # own try/except: a degenerate 2-pivot fit must not kill the
                    # score note below it, and must not spam the overlay warning
                    try:
                        xs, ys = [], []
                        for point in watch_points:
                            xs.append(float(np.searchsorted(frame.index, pd.Timestamp(str(point.get("timestamp"))))))
                            ys.append(float(point["price"]))
                        if not all(math.isfinite(v) for v in xs + ys) or max(xs) - min(xs) < 1e-9:
                            raise ValueError("degenerate watch fit")
                        _modew, slope, intercept = _pivot_line_fit(ax, frame, xs, ys)
                        def _fyw(_xw, _s=slope, _b=intercept, _m=_modew):
                            return 10 ** (_s * _xw + _b) if _m == "log" else _s * _xw + _b
                        _xtermw = float(zone_end)
                        _xsolidw = projection_solid_end(float(count) - 1.0, _xtermw)
                        ax.plot([xs[0], _xsolidw], [_fyw(xs[0]), _fyw(_xsolidw)],
                                color=CHART_THEME["liquidity"],
                                linewidth=STRUCTURE_LINE_WIDTH,
                                linestyle="-", alpha=.85, zorder=6)
                        if _xtermw > _xsolidw:
                            ax.plot([_xsolidw, _xtermw], [_fyw(_xsolidw), _fyw(_xtermw)],
                                    color=CHART_THEME["liquidity"],
                                    linewidth=STRUCTURE_LINE_WIDTH,
                                    linestyle=(0, (3, 3)), alpha=.55, zorder=6)
                        _draw_techclassic_pivot_circles(
                            ax, candidate, xs, ys, s=22,
                            color=CHART_THEME["panel"],
                            edgecolors=CHART_THEME["liquidity"],
                            linewidths=1.0, zorder=9)
                        notes.append(("2-PIVOT WATCH · NO ENTRY", CHART_THEME["liquidity"]))
                    except Exception:
                        pass
                score = md.get("viva_final_score")
                if score is not None:
                    notes.append((f"VIVA SCORE  {float(score):.1f}/10", CHART_THEME["text"]))
            except Exception as exc:
                print(f"Viva TLBREAK overlay warning: {exc}")

        # No display-window fitter is permitted here. Non-TECHCLASSIC setups
        # paint only the immutable detector-owned commands rendered above;
        # missing geometry remains missing and publication fails closed.

        # Semantic setup chips and fresh imbalances are visual context, not extra signals.
        # Clean structure mode keeps detection unchanged but removes visual noise:
        # the engine still sees every zone/FVG/candle; the chart shows only the
        # most actionable structural zones so the geometry remains readable.
        notes = _setup_stickers(candidate, confirmed) + notes
        # r35 (Viva 09-26, «نتیجه دقیقا شبیه کریپتوکاو: فقط یک باکس سبز از
        # بالای ترند بالا»): SPOT charts drop the FVG/IFVG strips and the
        # POI zone boxes — the measured green box + the shape's own lines
        # + the trade tool carry the picture. Both-side touches/breaks stay
        # in the TEXT (the ladder already announces every side).
        if not _clean_zone_view and not _spot_clean35:
            notes.extend(_draw_visible_fvgs(ax, frame, count))

        # ── r28: SMART price zoom — the candle box owns ~72% of the axis;
        # overlays (entry/SL/TP) may stretch it at most 45% of the candle span
        # per side. The old «min() of everything + 6%» let a far stop/POI cram
        # DASH 1D into the top 5% and left WLD 1H over-filled with no pattern
        # room. Long context lines may still not stretch the y-axis.
        # ── r29 RENDER-FREEZE («از اولین تأیید، شکل و زوم چارت عوض نشه»):
        # the first confirmed render freezes the smart window into the
        # candidate; later renders of the SAME chain reuse it verbatim — same
        # shape, same zoom, comparable screenshots. The window is a PRICE
        # window, so it even survives the TF-bump view. The only legal
        # mutation is the escape he described: when live price has LEFT the
        # frozen box (the tool-exit path — which itself bumps the view TF and
        # notes it), the window is recomputed and re-frozen.
        _froz28 = None
        # ── R99q37c (his 10-20 15:20: «یک آیدی یکتا، دو هندسهٔ کاملاً متفاوت») ──
        # The freeze was READ only by the ready/confirm paths (_cfm73). The
        # analysis card of the very same id did a FRESH smart zoom every
        # time, so AKE 30m T605103 came out twice in the same minute with two
        # different price windows — and the same defect let an analysis card
        # re-fit after the tape moved while the chain's other cards stayed
        # frozen. The window belongs to the ID, not to the message kind.
        if True:
            try:
                _fz = (candidate.metadata or {}).get("chart_zoom_frozen")
                if not _fz:
                    try:
                        from database.bot_kv import get_json as _gj34
                        _fz = _gj34(f"zoom_freeze:{candidate.signal_id}")
                    except Exception:
                        _fz = None
                if _fz and len(_fz) == 2:
                    _froz28 = (float(_fz[0]), float(_fz[1]))
            except Exception:
                _froz28 = None
        _live28 = float(frame["close"].iloc[-1])
        # R62-ARENA: a frozen window is reused only while it still holds the
        # WHOLE tool (stop, entry box, every target) — a freeze taken before
        # the ladder was final used to slice the long/short tool.
        if _froz28 and confirmed:
            try:
                _tool62 = [float(candidate.sl or 0), float(candidate.entry_zone_bottom or 0),
                           float(candidate.entry_zone_top or 0)]
                _tool62 += [float(v) for v in (((candidate.metadata or {}).get("target_ladder")
                                               or {}).get("targets") or []) if v]
                _tool62 = [v for v in _tool62 if v > 0]
                if _tool62 and (min(_tool62) < _froz28[0] or max(_tool62) > _froz28[1]):
                    _froz28 = None
            except Exception:
                pass
        # ── R99q20 PATTERN-TOP LIFT (his 10-16: «کندل‌ها و وج از بالای وسط چارت
        # وارد شده بودند … حتی اگر از بالا وارد می‌شه از گوشهٔ بالای سمت چپ وارد
        # بشه تا اون پترن بهترین نما رو داشته باشه و کامل باشه»). Widening the
        # x-window is not enough: an upper edge already above the y-window at the
        # VISIBLE LEFT EDGE still pushes into the picture from the top border
        # mid-frame (LIT 1h entered at ~30 % across, wedge head off-canvas). The
        # edge's own price at the left edge joins the y-window, so the line is
        # on-canvas from the first column — it enters at the top-LEFT corner,
        # wedge whole, apex in-frame. Bounded twice: only a HIGH/UPPER edge, and
        # never one more than VIVA_PATTERN_TOP_ATR (8×ATR) above the visible tape
        # (a far context line never crushes the candles). Applies to a FROZEN
        # window too — the cut is a canvas defect, not a scale preference.
        _lift20 = None
        _drop20 = None
        try:
            _x0p20 = float(ax.get_xlim()[0])
            _lift20, _drop20 = pattern_window_lift(
                frame, _draw_pats, _fits9, _x0p20,
                cap_mult=float(os.getenv("VIVA_PATTERN_TOP_ATR", "8.0") or 8.0))
            if os.getenv("VIVA_Q20_DEBUG"):
                print(f"[q20] top-lift={_lift20} bottom-drop={_drop20} at x_left={_x0p20:.1f}")
        except Exception as _e20y:
            if os.getenv("VIVA_Q20_DEBUG"):
                print(f"[q20] top-lift skipped: {_e20y}")

        if _froz28 and _froz28[0] < _live28 < _froz28[1]:
            _top28f = float(_froz28[1])
            _bot28f = float(_froz28[0])
            _chg28f = False
            if _lift20 and _lift20 > _top28f:
                _top28f = float(_lift20)
                _chg28f = True
            if _drop20 and _drop20 < _bot28f:
                _bot28f = float(_drop20)
                _chg28f = True
            if _chg28f:
                if os.getenv("VIVA_Q20_DEBUG"):
                    print(f"[q20] frozen window re-framed: "
                          f"({_froz28[0]:.4f},{_froz28[1]:.4f}) -> "
                          f"({_bot28f:.4f},{_top28f:.4f})")
                try:
                    if os.getenv("VIVA_NO_FREEZE_WRITE"):
                        raise RuntimeError("freeze write disabled (proof render)")
                    _md29f = candidate.metadata if isinstance(candidate.metadata, dict) else {}
                    _md29f["chart_zoom_frozen"] = [_bot28f, _top28f]
                    candidate.metadata = _md29f
                    try:
                        from database.bot_kv import set_json as _sj34f
                        _sj34f(f"zoom_freeze:{candidate.signal_id}", [_bot28f, _top28f])
                    except Exception:
                        pass
                except Exception:
                    pass
            ax.set_ylim(_bot28f, _top28f)
        else:
            _ovs28 = [float(candidate.entry_zone_bottom), float(candidate.entry_zone_top),
                      float(candidate.sl)]
            # R99q37c: every card prints the ladder, so every path fits it —
            # otherwise the same id gets two candle-block heights.
            if True:
                ladder_targets = list(((candidate.metadata or {}).get("target_ladder") or {}).get("targets") or [candidate.tp1, candidate.tp2])
                _ovs28 += [float(v) for v in ladder_targets]
                # r37: the spot green box tops out at spot_box_top — zoom must
                # keep the WHOLE box on the canvas
                if _is_spot:
                    _sbt28 = float((candidate.metadata or {}).get("spot_box_top") or 0.0)
                    if _sbt28 > 0:
                        _ovs28.append(_sbt28 * 1.18)
                # r59 (his quality law: «انجین … زوم و محور قیمت و زمان رو بالا
                # و پایین بکنه در بهترین حالت الگوها و ترندها رو رسم بکنه») —
                # the far-blue major frames the window too, clamped so a
                # decade-old edge can never crush the candles.
                try:
                    _span59 = max(1e-12, float(frame["high"].max())
                                  - float(frame["low"].min()))
                    for _patF in _draw_pats or []:
                        if not _patF.get("far_major"):
                            continue
                        for _lnF in (_patF.get("lines") or [])[:2]:
                            _yF = float(_line_y_cal(_lnF, int(count)))
                            if 0 < _yF and abs(_yF - _live28) <= 2.5 * _span59:
                                _ovs28.append(_yF)
                except Exception:
                    pass
            _ovs28 = [v for v in _ovs28 if v is not None and math.isfinite(v) and v > 0]
            _atr28 = float((frame["high"] - frame["low"]).tail(14).mean())
            # R99q20: the pattern-top lift (computed above, bounded by
            # VIVA_PATTERN_TOP_ATR) joins the window overlays so the same law
            # holds on a computed window.
            try:
                if _lift20 and _lift20 > max(_ovs28 or [0.0]):
                    _ovs28.append(float(_lift20))
                if _drop20 and _drop20 < min(_ovs28 or [1e18]):
                    _ovs28.append(float(_drop20))
            except Exception:
                pass
            _win28 = None
            # R99q v2 (his 10-15 tight-zoom verdicts): the Y-window follows
            # the VISIBLE candles. Before this, a tight x-zoom still inherited
            # dead space from bars that left the screen (BNB 15m printed a
            # 747.5 top with nothing above 738 and a 705 floor under a 712.6
            # wick). Spot keeps its own accepted window.
            _vf = frame
            try:
                if not _is_spot:
                    _x0v, _x1v = ax.get_xlim()
                    _i0v = max(0, int(math.floor(float(_x0v))))
                    _i1v = min(len(frame), int(math.ceil(float(_x1v))) + 1)
                    if _i1v - _i0v >= 6:
                        _vf = frame.iloc[_i0v:_i1v].reset_index(drop=True)
            except Exception:
                _vf = frame
            # ── R64 SMART LOG ZOOM (his 10-02: «چارت‌ها تا حد امکان لگاریتمی …
            # اسپایک → محور جمع شه، کندل‌های فلت → محور باز شه»): on a LOG axis
            # the window is solved in log10 space — centering/padding become
            # PERCENT-honest (a 2× tape no longer crams its low half), and the
            # candle unit is the window's MEDIAN log-height, so one liquidation
            # spike cannot shrink every candle and a flat tape is opened up
            # instead of drawn as a flat line. Candles are never cut (r40).
            try:
                if str(ax.get_yscale()) == "log":
                    _lh64 = np.log10(_vf["high"].astype(float).clip(lower=1e-12).to_numpy())
                    _ll64 = np.log10(_vf["low"].astype(float).clip(lower=1e-12).to_numpy())
                    _u64 = float(np.median(_lh64 - _ll64)) * 1.35
                    _ovl64 = [math.log10(v) for v in _ovs28]
                    # R66 SPIKE CANDLE ISOLATION: protect active price action from being
                    # squashed by isolated extreme outlier spike wicks.
                    _p1_64 = float(np.percentile(_ll64, 1.0))
                    _p99_64 = float(np.percentile(_lh64, 99.0))
                    if _is_spot:
                        _target_top = float((candidate.metadata or {}).get("spot_box_top") or 0.0)
                        _y_min_spot = float(frame["low"].min()) * 0.78
                        _y_max_spot = max(float(frame["high"].max()), _target_top) * 1.35
                        _win28 = (_y_min_spot, _y_max_spot)
                    else:
                        _c_lo64 = max(float(_ll64.min()), _p1_64 - 2.5 * _u64)
                        _c_hi64 = min(float(_lh64.max()), _p99_64 + 2.5 * _u64)
                        _w64 = _smart_y_window(
                            _c_lo64, _c_hi64, _u64,
                            min(_ovl64) if _ovl64 else None, max(_ovl64) if _ovl64 else None,
                            recent_lo=float(_ll64[-40:].min()),
                            recent_hi=float(_lh64[-40:].max()),
                            log_space=True,
                            bars=len(frame),
                            candle_ranges=(_lh64 - _ll64))
                        if _w64:
                            _win28 = (10.0 ** _w64[0], 10.0 ** _w64[1])
            except Exception:
                _win28 = None
            if _win28 is None:
                _lh_lin = _vf["high"].astype(float).to_numpy()
                _ll_lin = _vf["low"].astype(float).to_numpy()
                _p1_lin = float(np.percentile(_ll_lin, 1.0))
                _p99_lin = float(np.percentile(_lh_lin, 99.0))
                _c_lo_lin = max(float(_ll_lin.min()), _p1_lin - 2.5 * _atr28)
                _c_hi_lin = min(float(_lh_lin.max()), _p99_lin + 2.5 * _atr28)
                _win28 = _smart_y_window(
                    _c_lo_lin, _c_hi_lin, _atr28,
                    min(_ovs28) if _ovs28 else None, max(_ovs28) if _ovs28 else None,
                    recent_lo=float(_vf["low"].tail(40).min()),
                    recent_hi=float(_vf["high"].tail(40).max()),
                    bars=len(_vf),
                    candle_ranges=(_vf["high"].astype(float).to_numpy()
                                   - _vf["low"].astype(float).to_numpy()))
            if _win28:
                ax.set_ylim(*_win28)
                if not os.getenv("VIVA_NO_FREEZE_WRITE"):   # R99q37c: stamp on the FIRST card of the id
                    try:
                        _md29 = candidate.metadata if isinstance(candidate.metadata, dict) else {}
                        _md29["chart_zoom_frozen"] = [float(_win28[0]), float(_win28[1])]
                        candidate.metadata = _md29
                        # r33: the freeze survives object copies too (the
                        # candidate row is re-loaded between updates).
                        try:
                            from database.bot_kv import set_json as _sj34
                            _sj34(f"zoom_freeze:{candidate.signal_id}",
                                  [float(_win28[0]), float(_win28[1])])
                        except Exception:
                            pass
                    except Exception:
                        pass
            else:
                _ylo = float(_vf["low"].min())
                _yhi = float(_vf["high"].max())
                _yr = max(_yhi - _ylo, 1e-9)
                ax.set_ylim(_ylo - 0.20 * _yr, _yhi + 0.20 * _yr)

        # ── TOOL-SIDE VERTICAL FRAMING (CASHCAT 1H, 11-30) ───────────────
        # The generic smart window could clip distant TP2/TP3 and leave a tall,
        # narrow half-tool. Every card of a declared position shares its full
        # immutable stop + three-target window (analysis/READY/confirmed stay
        # pixel-identical). LONG candles park low; SHORT candles park high.
        _declared_tool_y = bool(
            (candidate.metadata or {}).get("target_ladder")
            or (candidate.metadata or {}).get("confirmed_snapshot"))
        if _declared_tool_y and not _is_spot:
            try:
                _old_y0, _old_y1 = [float(v) for v in ax.get_ylim()]
                _xl_tool = ax.get_xlim()
                _vis_tool = frame.iloc[
                    max(0, int(math.floor(float(_xl_tool[0])))):
                    min(len(frame), int(math.ceil(float(_xl_tool[1]))) + 1)
                ]
                if _vis_tool.empty:
                    _vis_tool = frame.tail(60)
                _tool_targets_y, _tool_weights_y = _render_ladder_plan(candidate)
                if len(_tool_targets_y) != 3 or len(_tool_weights_y) != 3:
                    raise ValueError("vertical tool frame requires canonical three targets")
                _tool_levels_y = [
                    float(_initial_tool_stop(candidate)),
                    float(candidate.planned_entry),
                    *[float(v) for v in _tool_targets_y],
                ]
                _new_y0, _new_y1 = _position_tool_y_window(
                    _old_y0, _old_y1,
                    float(_vis_tool["low"].min()),
                    float(_vis_tool["high"].max()),
                    _tool_levels_y, str(candidate.direction),
                    log_space=str(ax.get_yscale()).lower() == "log",
                )
                ax.set_ylim(_new_y0, _new_y1)
                if (abs(_new_y0 - _old_y0) > 1e-12
                        or abs(_new_y1 - _old_y1) > 1e-12):
                    _md_tool_y = (candidate.metadata
                                  if isinstance(candidate.metadata, dict) else {})
                    _md_tool_y["chart_zoom_frozen"] = [float(_new_y0), float(_new_y1)]
                    _md_tool_y["tool_vertical_frame"] = "PROFIT_SIDE_60_FULL_TOOL_V1"
                    candidate.metadata = _md_tool_y
                    if not os.getenv("VIVA_NO_FREEZE_WRITE"):
                        try:
                            from database.bot_kv import set_json as _sj_tool_y
                            _sj_tool_y(f"zoom_freeze:{candidate.signal_id}",
                                       [float(_new_y0), float(_new_y1)])
                        except Exception:
                            pass
            except Exception as _tool_y_exc:
                print(f"position-tool vertical framing skipped: {_tool_y_exc}")

        if bool((candidate.metadata or {}).get("smart_money_aggregate")) and not _is_spot:
            try:
                from smart_money.patterns import compute_smart_zoom_y_limits as _sm_ylim
                _xl_sm = ax.get_xlim()
                _vis_sm = frame.iloc[
                    max(0, int(math.floor(float(_xl_sm[0])))):
                    min(len(frame), int(math.ceil(float(_xl_sm[1]))) + 1)
                ]
                if _vis_sm.empty:
                    _vis_sm = frame.tail(80)
                _md_sm = candidate.metadata if isinstance(candidate.metadata, dict) else {}
                _sm_tools = [
                    float(_initial_tool_stop(candidate) or candidate.sl or 0),
                    float(candidate.planned_entry or 0),
                    float(candidate.entry_zone_bottom or 0),
                    float(candidate.entry_zone_top or 0),
                ]
                if _md_sm.get("aggregate_entry_2"):
                    _sm_tools.append(float(_md_sm["aggregate_entry_2"]))
                _sm_tgs = (((_md_sm.get("target_ladder") or {}).get("targets"))
                           or [candidate.tp1, candidate.tp2])
                _sm_tools.extend(float(v) for v in (_sm_tgs or ()) if v)
                _sm_pats_y = []
                for _sp in (_draw_pats or ()):
                    if not isinstance(_sp, dict):
                        continue
                    for _pq in (_sp.get("pivots_ts") or ()):
                        if isinstance(_pq, dict) and _pq.get("price"):
                            _sm_pats_y.append(float(_pq["price"]))
                    for _sl_ln in (_sp.get("lines") or ()):
                        if not isinstance(_sl_ln, dict):
                            continue
                        for _pq in (_sl_ln.get("points") or ()):
                            if isinstance(_pq, dict) and _pq.get("price"):
                                _sm_pats_y.append(float(_pq["price"]))
                _sm_win = _sm_ylim(
                    _vis_sm, _sm_tools, _sm_pats_y,
                    direction=str(candidate.direction),
                )
                if _sm_win is not None:
                    ax.set_ylim(_sm_win[0], _sm_win[1])
                    _md_sm["chart_zoom_frozen"] = [float(_sm_win[0]), float(_sm_win[1])]
                    _md_sm["tool_vertical_frame"] = "SM_SMART_ZOOM_V2"
                    candidate.metadata = _md_sm
                    if not os.getenv("VIVA_NO_FREEZE_WRITE"):
                        try:
                            from database.bot_kv import set_json as _sj_sm_y
                            _sj_sm_y(f"zoom_freeze:{candidate.signal_id}",
                                     [float(_sm_win[0]), float(_sm_win[1])])
                        except Exception:
                            pass
            except Exception as _sm_y_exc:
                print(f"smart-money vertical zoom skipped: {_sm_y_exc}")

        # ── FINAL pill materialization (Viva 09-23/24): with the y-limits now
        # FINAL, allocate the label column and draw every pill — then widen
        # the panel (bounded) until the whole column sits INSIDE the axes.
        try:
            fig.canvas.draw()
            _lo2, _hi2 = ax.get_ylim()
            _sp2 = max(_hi2 - _lo2, 1e-9)
        except Exception:
            _lo2, _hi2, _sp2 = 0.0, 1.0, 1.0
        # ── r57: place every deferred zone chip against the FINAL window ──
        try:
            _yr2 = _sp2
            _sky_k = 0
            for _chip in _deferred_chips:
                _cx = float(_chip["x"])
                _wb2 = 1.4 + 0.52 * len(str(_chip["text"]))
                # R99q38a: no zone/area label may land on the Long/Short tool —
                # drop the chip when its x-range overlaps the DRAWN tool.
                _span_chip = (
                    (float(tool_start), float(tool_end))
                    if 'tool_start' in locals() and 'tool_end' in locals()
                    else _tool_span38
                )
                if _span_chip is not None:
                    _cx_lo = max(0.0, _cx)
                    _cx_hi = _cx_lo + _wb2
                    _ov = min(_cx_hi, _span_chip[1]) - max(_cx_lo, _span_chip[0])
                    if _ov > 0.25:
                        continue
                # ── R99q33d (his 10-20 ZEC: «TARGET · FVG» / «TARGET · FLIP»
                # chips land on the 1/2/3 rank pills and the LIVE tag). A zone
                # chip is drawn ha="left", so one sitting near the box's right
                # end spilled PAST the panel and straight into the pill
                # column. Chips are now clamped so their full width stays
                # inside the tape — the level they describe is still under
                # them, the label column stays clean.
                _cx = max(0.0, min(_cx, float(_n9) - _wb2 - 1.0))
                _a2 = int(max(0, _cx))
                _b2 = int(min(_n9, _cx + _wb2 + 1))
                _cy = float(_chip["y"])
                _placed2 = False
                for _try2 in range(10):
                    if _b2 > _a2:
                        _band2 = (_hi9[_a2:_b2] >= _cy - 0.012 * _yr2) & \
                                 (_lo9[_a2:_b2] <= _cy + 0.012 * _yr2)
                        if np.any(_band2):
                            _cy += 0.035 * _yr2
                            continue
                    _placed2 = True
                    break
                if not _placed2 or _cy > _hi2 - 0.02 * _yr2:
                    # the SKY — the always-empty band under the top edge
                    _cy = _hi2 - (0.035 + 0.045 * _sky_k) * _yr2
                    _sky_k += 1
                _cy = min(max(_cy, _lo2 + 0.02 * _yr2), _hi2 - 0.02 * _yr2)
                ax.text(_cx, _cy, _chip["text"], color=_chip["color"],
                        fontsize=7, va="bottom", ha="left", fontweight="bold",
                        zorder=12,
                        bbox={"boxstyle": "round,pad=0.26",
                              "facecolor": CHART_THEME["panel"],
                              "edgecolor": "none", "alpha": float(_chip["alpha"])})
        except Exception as _chip_exc:
            print(f"zone-chip placement warning: {_chip_exc}")
        try:
            fig.canvas.draw()
            _lo2, _hi2 = ax.get_ylim()
            _sp2 = max(_hi2 - _lo2, 1e-9)
            _right_specs.sort(key=lambda t: float(t[0]))
            _b2 = 0.025 * _sp2
            _rows2: List[List[float]] = []
            # r29 (Viva 09-25, «شماره‌گذاری TPها قاطی‌پاتی شده»): allocation
            # used to run mid-out (nearest-to-mid first), so crowded tool
            # columns pushed outer pills ACROSS their neighbours — SHIB 1H
            # read 2,4,5,3,1 top→bottom. Levels now allocate strictly in
            # ascending order: the displayed stack is always monotone with
            # price (LONG 1→5 upward, SHORT 1→5 downward), never scrambled.
            for _lvl2, _lab2, _col2 in sorted(_right_specs, key=lambda t: float(t[0])):
                # clamp BEFORE allocating (the old order let a clamped pill
                # land on an already-taken slot → ADA ENTRY×LIVE overlap)
                _tgt2 = min(max(float(_lvl2), _lo2 + _b2), _hi2 - _b2)
                _y2 = _slot_alloc(_right_slots, _tgt2, _sp2, step=0.042)
                _rows2.append([_y2, _lab2, _col2])
            # r23: the clamp/push above can still fold neighbours — one
            # deterministic pass now GUARANTEES the gap on every chart
            _relayout_pills(_rows2, _lo2 + _b2, _hi2 - _b2, 0.036 * _sp2)
            for _y2, _lab2, _col2 in _rows2:
                _pill_x2 = (float(_tool_label_x) if _tool_label_x is not None
                            else float(count) + 4.85)
                _right_texts.append(_level_tag(ax, _pill_x2, _y2, _lab2, _col2))
            # Viva 09-24: TP/SL VALUES as TV-style tags ON the price ladder,
            # coloured by their own line — never a big label over the candles.
            if _axis_tags:
                import matplotlib.transforms as _mtr9
                # ── R99q33c (his 10-20 ZEC, verbatim: the coloured values sit
                # «روی اعداد قیمت» — 1,200 / 1,150 / 1,100 half-covered). The
                # tags were right-aligned on a FIXED anchor (x=1.078 axes) that
                # itself sits inside the tick-label column, so every pill grew
                # LEFTWARDS over the ladder. The anchor is now MEASURED from the
                # rendered tick labels and expressed in FIGURE pixels, so the
                # pill always starts where the numbers end and grows into the
                # white band before the canvas edge.
                _fw0 = float(fig.canvas.get_width_height()[0])
                _atag_x = None
                try:
                    _rend0 = fig.canvas.get_renderer()
                    _xlab0 = 0.0
                    for _tl0 in ax.get_yticklabels():
                        if (_tl0.get_text() or "").strip():
                            _xlab0 = max(_xlab0, float(_tl0.get_window_extent(_rend0).x1))
                    if _xlab0 <= 0:
                        _xlab0 = float(ax.get_window_extent(_rend0).x1)
                    _est0 = (0.62 * 7.2 * max(len(str(_p[1])) for _p in _axis_tags)
                             + 8.0) * float(fig.dpi) / 72.0
                    # ── R99q36g: the digits own the 3.5 % white band, so a value
                    # pill sits immediately LEFT of them — right-aligned at the
                    # ladder's measured left edge, over the empty future strip
                    # (his reference charts: the coloured value boxes stand beside
                    # the numbers, never on them, never over a candle).
                    # ── R99q38g (his 10-21, verbatim: «تی پی ها روی محور قیمت‌ها
                    # همون اعداد تی پی رو روشن بکنه ... دیگه جداگونه لیبل نزن
                    # دقیقا شبیه قیمت لایو اسپات که تگ شده روی محور قیمت»).
                    # The coloured value tags stand ON the price axis now — they
                    # own the digit slot of their own level (like the spot LIVE
                    # tag and his own reference charts) instead of floating in
                    # the tape or beside the numbers.
                    _atag_px = _fw0 - 5.0
                    _atag_x = max(_atag_px, 1.0) / _fw0
                except Exception:
                    _atag_x = None
                if _atag_x is None:
                    _atag_x = 1.010
                _tr9 = _mtr9.blended_transform_factory(fig.transFigure, ax.transData)
                # R99q33c-2: two levels a hair apart (ENTRY 1,150.00 / TP1
                # 1,151.65) printed one pill ON another. The value tags now go
                # through the same deterministic slot allocator the rank column
                # uses, in ascending price order, so the stack stays monotone.
                _rows9: List[List[float]] = []
                try:
                    _axh0 = float(ax.get_window_extent(_rend0).height) or 1.0
                    # R99q38g: the pills own the axis band now — their gap is a
                    # real pixel gap (17 px ≈ one ladder line), not a fixed
                    # slice of the price span, so nothing hides a ladder number.
                    _gap9 = (_hi2 - _lo2) * 17.0 / _axh0
                    for _lv9, _pv9, _cv9 in sorted(_axis_tags, key=lambda t: float(t[0])):
                        _rows9.append([min(max(float(_lv9), _lo2), _hi2), _pv9, _cv9])
                    _relayout_pills(_rows9, _lo2, _hi2, _gap9)
                    # R99q39 (his 10-21: value tags must not pile toward the
                    # top rim of the panel): the gap-guaranteeing relayout
                    # pins the stack to the window's top rail whenever levels
                    # run tight-to-the-top — recenter the stack around the
                    # median of the ORIGINAL levels so the spine stays under
                    # the tape rather than climbing the axis.
                    if len(_rows9) >= 2:
                        # Center the stack on the median of the ORIGINAL
                        # levels when there is room — the whole spine stays
                        # under the tape instead of climbing the axis rim.
                        _med9 = float(sorted(
                            float(_lv9_) for _lv9_, _pv9_, _cv9_ in
                            sorted(_axis_tags, key=lambda t: float(t[0])))[len(_axis_tags) // 2])
                        _shift9 = _med9 - float(_rows9[len(_rows9) // 2][0])
                        if _shift9:
                            _sh9 = [[_r[0] + _shift9, _r[1], _r[2]]
                                    for _r in _rows9]
                            _lo9 = _lo2 + _gap9 * 0.6
                            _hi9 = _hi2 - _gap9
                            if (_sh9[0][0] >= _lo9 and _sh9[-1][0] <= _hi9):
                                _rows9 = _sh9
                except Exception:
                    _rows9 = [[min(max(float(_l), _lo2), _hi2), _pp, _cc]
                              for _l, _pp, _cc in _axis_tags]
                for _yv9, _pv9, _cv9 in _rows9:
                    # r39b: sit the tag BELOW the ladder number, not ON it —
                    # the old 1.004/center printed «159.9210.00» mash-ups.
                    # R99l (Viva 10-15: black tags unreadable): the tag
                    # wears its line color, white bold text, larger.
                    ax.text(_atag_x, _yv9, _pv9, transform=_tr9, color="white",
                            fontsize=7.2, fontweight="bold", va="center",
                            ha="right", zorder=13,
                            clip_on=False,
                            bbox={"boxstyle": "round,pad=0.28",
                                  "facecolor": _cv9,
                                  "edgecolor": "none", "alpha": 1.0})
            fig.canvas.draw()
            _rend = fig.canvas.get_renderer()
            _inv = ax.transData.inverted()
            _need = float(count + future)
            for _t in _right_texts:
                try:
                    _bb = _t.get_window_extent(_rend)
                    _need = max(_need, float(_inv.transform((_bb.x1 + 7, 0))[0]) + 1.2)
                except Exception:
                    continue
            if _need > count + future and not _xfroz:
                # R99q37b: the text-driven widening is capped by the same
                # fraction law (was future+30 bars => up to 30 % dead panel).
                _fut2 = min(_need - count, max(float(future), 0.145 * float(count)))
                for _ca in axes:
                    _ca.set_xlim(-1, count + _fut2)
                fig.canvas.draw()
            if not _xfroz and not _is_spot:
                # R99q37d: this card's window becomes THE window of the id.
                try:
                    _x0f37, _x1f37 = ax.get_xlim()
                    _nv37b = int(round(float(_x1f37) - float(_x0f37)))
                    _raw_pd37b = int(round(float(_x1f37) - float(count)))
                    _pd37b = _setup_future_space_bars(count, _raw_pd37b)
                    _nv37b += max(0, _pd37b - _raw_pd37b)
                    if 20 <= _nv37b <= 600 and 3 <= _pd37b <= 90:
                        _md37b = candidate.metadata if isinstance(candidate.metadata, dict) else {}
                        _md37b["chart_x_frozen"] = [_nv37b, _pd37b]
                        candidate.metadata = _md37b
                        # the card that stamps must obey its own stamp — the
                        # first chart of a chain is not an exception
                        _r37c = float(count + _pd37b)
                        for _ca in axes:
                            _ca.set_xlim(max(-1.0, _r37c - float(_nv37b)), _r37c)
                        try:
                            from database.bot_kv import set_json as _sjx37
                            _sjx37(f"zoom_freeze_x:{candidate.signal_id}", [_nv37b, _pd37b])
                        except Exception:
                            pass
                except Exception:
                    pass
        except Exception as exc:
            print(f"chip column clamp warning: {exc}")
        # Final fail-closed x contract, after every text/freeze adjustment: the
        # live candle cannot drift back toward the price axis and the dedicated
        # box boundary must retain its empty ladder guard.
        if not _is_spot:
            _live_x_final = float(count - 1)
            _min_axis_right = (_live_x_final
                               + float(SETUP_LIVE_AXIS_MIN_CANDLE_WIDTHS))
            for _ca in axes:
                _left_final, _right_final = _ca.get_xlim()
                if float(_right_final) < _min_axis_right:
                    _ca.set_xlim(float(_left_final), _min_axis_right)
            if float(zone_end) > float(ax.get_xlim()[1]) \
                    - float(SETUP_BOX_AXIS_GUARD_COLUMNS):
                raise RuntimeError("setup box entered the price-axis guard")

            # Text has width in pixels, not bars. Clamp every tool pill by its
            # measured artist bounds so one full candle column remains visibly
            # empty before the price axis even on a frozen per-id window.
            fig.canvas.draw()
            _guard_renderer = fig.canvas.get_renderer()
            _axis_right_final = float(ax.get_xlim()[1])
            _safe_label_right = _axis_right_final - 1.0
            _safe_label_px = float(ax.transData.transform(
                (_safe_label_right, float(frame["close"].iloc[-1])))[0])
            _px_per_bar = abs(float(ax.transData.transform(
                (_safe_label_right + 1.0, float(frame["close"].iloc[-1])))[0])
                              - _safe_label_px) or 1.0
            for _tool_text in _right_texts:
                _tool_bb = _tool_text.get_window_extent(_guard_renderer)
                if float(_tool_bb.x1) > _safe_label_px:
                    _shift_bars = (float(_tool_bb.x1) - _safe_label_px) / _px_per_bar
                    _tx, _ty = _tool_text.get_position()
                    _tool_text.set_position((float(_tx) - _shift_bars, _ty))
            fig.canvas.draw()
        # r47/r48 (Viva 09-27, «حتما که لگاریتمی» + «لگاریتمی از جایی فعال
        # میشه که نیاز باشه — در تایم کوتاه که فرق نداره»): SPOT tapes always
        # render LOG; FUTURES switch to LOG only when the rendered window's
        # R66 (Viva 10-03, verbatim: «حتما باید مشکلات ترندلاینها و الگوها در
        # همه چارتها تایم فریم ها با سیستم لگاریتمی حل بشه»): ALWAYS logarithmic
        # across ALL charts, setups, and timeframes.
        try:
            _lo48 = float(frame["low"].min())
            _hi48 = float(frame["high"].max())
        except Exception:
            _lo48, _hi48 = 0.0, 0.0
        if _lo48 > 0 and _hi48 > _lo48:
            try:
                ax.set_yscale("log")
                # r51 PRICE-AXIS LAW + r52 locator: full plain kit in one shot.
                _log_axis_decorate(ax)
            except Exception:
                pass
        # R99q38i: the tier chip rides the corner stack (his «باید برچسب بخوره»)
        try:
            _tier38 = str((candidate.metadata or {}).get("signal_tier") or "").upper()
            if _tier38 == "GOLDEN":
                # no emoji in the chart region (DejaVu tofu law) — the chip
                # speaks text; the Telegram caption carries the star glyph.
                notes.insert(0, ("◆ GOLDEN SIGNAL", "#B7791F"))
        except Exception:
            pass
        if not _is_spot:
            _render_corner_notes(
                ax, notes, frame, confirmed=confirmed, fig=fig,
                allow_expand=not bool((candidate.metadata or {}).get("chart_zoom_frozen")))

        # ── r32 (Viva 09-26): the bottom-right LEDGER ────────────────────
        # «آقا پایین چارت سمت راست معمولا همیشه خالیه — اینتری و استاپ اولیه
        # رو بنویس و تریلینگ استاپ اول خالی و تی پی ها و قیمت لایو رو هم بنویس»
        # On hits the TOOL keeps its original face; the ledger row ticks.
        # ── R99q33e (his 10-20 ZEC: «جای … / اطلاعات … / ورود … / و خروج ..»
        # marked exactly this corner on a WATCH card). The ledger used to be a
        # CONFIRMED-only luxury, so a setup chart carried no entry/stop/TP/LIVE
        # read-out at all. Every setup chart now carries it — spot has its own
        # trade box on the spot canvas and stays out of this path.
        if not _is_spot:
            try:
                _pl32 = ax.get_position()
                _hit32 = int(ladder.get("hit_index") or (candidate.metadata or {}).get("hit_index") or 0)
                _trail32 = float((candidate.metadata or {}).get("current_trailing_sl") or 0)
                _orig32 = float((candidate.metadata or {}).get("original_sl")
                                or (candidate.metadata or {}).get("publish_original_sl")
                                or candidate.sl or 0)
                # r34 (Viva 09-26 night): ENGLISH abbreviations — «اگر با فونت
                # خوانا و خوش‌خط فارسی نمی‌تونی روی چارت بنویسی، گوشه پایین با
                # entry و مخفف انگلیسی بنویس» — readable, beautiful, NOT big.
                _md32 = (candidate.metadata or {})
                _e2_32 = 0.0
                if _md32.get("smart_money_aggregate"):
                    try:
                        _cand_e2_32 = float(_md32.get("aggregate_entry_2") or 0)
                        if min(float(candidate.planned_entry), _orig32) < _cand_e2_32 < max(float(candidate.planned_entry), _orig32):
                            _e2_32 = _cand_e2_32
                    except (TypeError, ValueError):
                        _e2_32 = 0.0
                if _e2_32 > 0:
                    _rows32 = [
                        f"ENTRY 1  {_price(float(candidate.planned_entry))}",
                        f"ENTRY 2  {_price(_e2_32)}",
                    ]
                else:
                    _rows32 = [f"ENTRY  {_price(float(candidate.planned_entry))}"]
                if _hit32 > 0 and _trail32 > 0:
                    # Protected-exit cards show the stop that is actually live;
                    # the immutable first stop remains metadata-only for audit.
                    _rows32.append(f"TRAILING STOP  {_price(_trail32)}")
                else:
                    _rows32.extend([
                        f"INITIAL STOP  {_price(_orig32)}",
                        "TRAILING  —",
                    ])
                for _r32, _lv32 in enumerate(ladder_targets, start=1):
                    _rows32.append(f"TP{_r32}  {_price(float(_lv32))}"
                                   + ("  ✓" if _hit32 >= _r32 else ""))
                _rows32.append(f"LIVE  {_price(float(frame['close'].iloc[-1]))}")
                # ── R99q36a: the ledger is anchored to the ladder's MEASURED
                # left edge, so it ends before the price digits instead of under
                # them (the value pills of ENTRY/TP now live in that band).
                # ── R99q38e (his 10-21 SUIIUSDT card, marked with a pink box):
                # «جای اون قسمتی که اطلاعات ورود و خروج رو پایین سمت چپ نشون
                # میده کمی بیاد پایین تر روبروی پنل ولوم و هیستوگرام‌ها».
                # The ledger sat at the BOTTOM OF THE PRICE PANEL, on top of the
                # histogram; it now lives opposite the volume panel, in the
                # empty future strip under the last candles — exactly where he
                # drew the arrow, and where spot's trade box already lives.
                _led_x = (float(_ladder_x0) - 0.010) if _ladder_x0 else (_pl32.x1 - 0.012)
                try:
                    _vpos38 = axes[2].get_position() if len(axes) > 2 else None
                    _led_y38 = (float(_vpos38.y0) + 0.006) if _vpos38 is not None \
                        else (_pl32.y0 + 0.022)
                except Exception:
                    _led_y38 = _pl32.y0 + 0.022
                fig.text(_led_x, _led_y38,
                         "\n".join(_rows32),
                         ha="right", va="bottom", fontsize=7.6, linespacing=1.5,
                         color=CHART_THEME["text"], fontweight="bold",
                         zorder=26,
                         bbox={"boxstyle": "round,pad=0.5",
                               "facecolor": CHART_THEME["figure"],
                               "edgecolor": "#4B5563", "linewidth": 0.9,
                               "alpha": 1.0})
            except Exception as _led_exc:
                print(f"ledger warning: {_led_exc}")

        # Viva 2026-09-14 «تایم‌فریم پوزیشن یک‌ساعته‌ست، چارت ۴ ساعته میدی؟!» —
        # the pattern timeframe is a PAT reference in the subline and can
        # never override the title or the tape underneath it.
        # r44 (Viva 09-26, «اگر تایم ۱ ساعته چارت رو میسازه همون تایم ۱
        # ساعته بخوره» + «کنارش داخل پرانتز بزنه مثلا ۱۵ دقیقه»): the stamp
        # names the tape the picture ACTUALLY DRAWS (read from the candle
        # spacing itself); when a no-tool-change step-up lifted the render
        # above the trigger TF, the trigger rides in parentheses.
        _tf_disp = _chart_tf_token(candidate, frame)
        fig.text(
            0.055,
            0.952,
            f"{candidate.symbol}  •  {_tf_disp}  •  {_style_disp(candidate)}  •  {candidate.direction}",
            color=CHART_THEME["text"],
            fontsize=14,
            fontweight="bold",
            va="center",
        )
        fig.text(
            0.055,
            0.922,
            f"{public_setup_name(candidate.setup_code)}  ·  {_chart_market_label(candidate)}  ·  TRIG {candidate.trigger_timeframe.upper()}"
            # ── R99q40c (his 10-21, verbatim: «فقط بدون باید پترن‌ها و هندسه
            # درون همون تایم تریگر باشه.... نه از تایم دیگه بیاد»). The header
            # used to print «PAT 1H» on a 30M card — announcing that the drawn
            # shape came from another frame. A pattern that is not the
            # trigger's own is not this chart's geometry, so the token is gone.
            f"  ·  {_setup_identity(candidate)['brand']} ✦ "
            f"{'CONFIRMED' if confirmed else ('READY' if preconfirm_tool else 'ANALYSIS')}",
            color=CHART_THEME["muted"],
            fontsize=8,
            va="center",
        )
        # R99k/R99q21 (his 10-16: «اونی که بالا گذاشتی هم بردار قشنگ نشد ..
        # شلوغ شد در اسپات و ستاپ‌ها»): the TOP-RIGHT CREDIT (text and frame) is
        # GONE — the chart carries ONE signature, the author's name over the
        # faint logo mark in the middle.

        # ── R99q23 (his 10-17, verbatim: «اون برچسب جدید چند دور قبل هم
        # نمی‌خواد، فقط به کنار اسم من بالای سمت راست چارت لوگو رو اضافه کن»):
        # the corner BADGE is gone from the chart canvas — the top-right corner
        # carries the author's NAME with the LOGO beside it. The setup's own
        # sticker keeps its job in the MESSAGE (caption attachment), so identity
        # is still delivered with every alert.
        _credit23 = _add_author_credit(fig)
        _add_branding(fig, ax, candidate)

        # ── Viva 09-23 («در کندل لایو حتماً تاریخ و ساعت مشخص باشه که متوجه
        # بشم لایوه یا قدیمیه»): figure-level LIVE stamp under the YOUNGEST
        # candle — drawn after the final xlim so the data→figure mapping is
        # exact, and ABOVE every axes (nothing can bury it).
        try:
            # An immutable TP/stop/final artifact must show the exact quote
            # clock that owns its youngest candle—not render/send wall time.
            # Ordinary charts retain the live render clock.
            _snapshot_at = str((candidate.metadata or {}).get(
                "chart_snapshot_at") or "")
            if _snapshot_at:
                _clock = pd.Timestamp(_snapshot_at)
                _clock = (_clock.tz_localize("UTC") if _clock.tzinfo is None
                          else _clock.tz_convert("UTC"))
                _clock = _clock.tz_convert("Asia/Tehran")
                _live_stamp = _clock.strftime("%m-%d %H:%M")
            else:
                _live_stamp = datetime.now(
                    ZoneInfo("Asia/Tehran")).strftime("%m-%d %H:%M")
            fig.canvas.draw()
            _xd = fig.transFigure.inverted().transform(
                axes[2].transData.transform((len(frame) - 1, 0.0))
            )[0]
            _vol_y0 = axes[2].get_position().y0
            fig.text(_xd, _vol_y0 - 0.022, f" {_live_stamp} ",
                     ha="center", va="top", fontsize=7.6, fontweight="bold",
                     color="white", zorder=40,
                     bbox={"boxstyle": "round,pad=0.3", "facecolor": "#000000",
                           "edgecolor": "none"})
        except Exception as _exc:
            print(f"Chart live-stamp warning: {_exc}")

        # ── Viva 10-11 HONESTY VETO (AERO class: the PAT pill cited a
        # sloped pattern the chart never drew — «never send ugly/wrong
        # patterns»): a chain CITING a sloped family must show ≥1 in-canvas
        # sloped line. Zero → the photo is vetoed (None → the 10-10
        # text-first law still publishes the TEXT; the photo follows when
        # a render succeeds). Zones-only/pin setups cite no sloped family
        # and are never touched by this gate.
        try:
            from analysis.snapshot_lock import _cited_pattern_family as _cit74
            _fam74 = _cit74(candidate.metadata or {})
            if _fam74 in ("TRIANGLE", "WEDGE", "CHANNEL", "TRENDLINE", "TL"):
                _nsl74 = _count_incanvas_sloped_lines(fig)
                # R99q14: a pattern whose OWN edge is flat is painted as a zone
                # band (the flat→band law) — that photo is honest and must not
                # be vetoed for having no sloped line.
                _drew74 = bool(getattr(fig, "_viva_pattern_geometry", False))
                if _nsl74 == 0 and not _drew74:
                    print(f"VIVA-HONESTY-VETO {candidate.signal_id}: cites {_fam74} "
                          f"but 0 in-canvas sloped lines — photo vetoed, text-first fallback")
                    try:
                        plt.close(fig)
                    except Exception:
                        pass
                    return None
        except Exception as _exc74:
            print(f"honesty-veto check skipped: {_exc74}")

        # ── R99q36d: the 70–75 % height law, on the axis that is actually saved.
        _sm_y_v2 = bool(
            (candidate.metadata or {}).get("smart_money_aggregate")
            and (candidate.metadata or {}).get("tool_vertical_frame") == "SM_SMART_ZOOM_V2"
        )
        if not _is_spot and not _sm_y_v2:
            try:
                # ONLY the bars the picture actually shows: a 250-bar min/max on
                # a zoomed frame would open the axis around candles that are not
                # on the canvas and shrink the tape for nothing (his «زوم خراب
                # شد»). The window is the x-limit the chart is saved with.
                _xl74 = ax.get_xlim()
                _vis74 = frame.iloc[max(0, int(math.floor(_xl74[0]))):
                                    min(len(frame), int(math.ceil(_xl74[1])) + 1)]
                if _vis74.empty:
                    _vis74 = frame.tail(60)
                _grew = _enforce_block_share(ax, float(_vis74["low"].min()),
                                             float(_vis74["high"].max()))
                if _grew and os.getenv("VIVA_BLOCK_DEBUG"):
                    print(f"[q36d] candle block opened back to 72% for {candidate.signal_id}")
            except Exception as _b36:
                print(f"block-share guard skipped: {_b36}")

        # R99l (Viva 10-15): thin black frame around the whole chart.
        try:
            import matplotlib.patches as _mpat99l
            fig.patches.extend([_mpat99l.Rectangle(
                (0.004, 0.004), 0.992, 0.992, transform=fig.transFigure,
                fill=False, edgecolor="black", linewidth=1.0, zorder=100)])
        except Exception:
            pass
        buffer = io.BytesIO()



        fig.savefig(
            buffer,
            format="png",
            dpi=chart_render_dpi("CHART_DPI"),
            facecolor=CHART_THEME["figure"],
            edgecolor="none",
        )
        _close_chart_figure(fig)
        buffer.seek(0)
        _png = _encode_png(buffer.read())
        _chart_cache_set(_ck, _png)
        return _png
    except Exception as exc:
        _close_chart_figure(fig)
        print(f"Chart generation error {candidate.signal_id}: {exc}")
        if str(os.getenv("VIVA_CHART_TRACEBACK", "") or "").strip() == "1":
            import traceback as _tb14
            _tb14.print_exc()
        return None


def _viva_tlbreak_sections(candidate: SignalCandidate) -> str:
    md = candidate.metadata or {}
    if (str(getattr(candidate, "setup_code", "") or "").upper() != "TLBREAK"
            or str(md.get("strategy_variant") or "").upper()
               not in {"VIVA_TLBREAK", "TLBREAK_NATIVE"}):
        return ""
    from bot.messages_viva_tlbreak import detailed_warning_fa, ai_advisory_fa, management_fa
    final_target = float(md.get("viva_final_target") or candidate.tp2)
    return (
        detailed_warning_fa(md, candidate.direction)
        + "\n\n" + ai_advisory_fa(md, candidate.direction)
        + "\n\n" + management_fa(candidate.planned_entry, candidate.sl, final_target, candidate.direction)
    )


def _final_stop_guard(candidate: SignalCandidate) -> SignalCandidate:
    """Return a display clone governed by the canonical initial-stop policy.

    Publication used to clamp the durable candidate in place.  A caption render
    could therefore move a frozen READY/confirmed stop without persisting the
    matching ladder (the SKHYNIX defect).  Construction/freeze owns executable
    mutation; this final safety net may alter only its private display clone.
    """
    try:
        guarded = copy.deepcopy(candidate)
    except Exception:
        guarded = copy.copy(candidate)
        guarded.metadata = copy.deepcopy(getattr(candidate, "metadata", {}) or {})
    if bool((guarded.metadata or {}).get("smart_money_aggregate")):
        # Smart Money owns its 1.5–3.5% structural stop and S/D ladder; avoid
        # clamping ``guarded.sl`` with VIVA's narrower legacy horizon cap,
        # which would split-brain the dashed stop line from the tool/ledger.
        return guarded
    try:
        from analysis.trade_management import apply_initial_stop_policy
        guarded = apply_initial_stop_policy(guarded)
        # A READY/CONFIRMED snapshot outranks the generic display safety net.
        # Re-clamping its frozen initial stop produced a red slab at one price
        # and a ledger/note at another (the BLUR-class split-brain defect).
        if isinstance((guarded.metadata or {}).get("confirmed_snapshot"), dict):
            from analysis.quality_engine import apply_confirmed_snapshot
            apply_confirmed_snapshot(guarded)
        return guarded
    except Exception:
        return guarded


def build_educational_message(candidate: SignalCandidate) -> str:
    candidate = _final_stop_guard(candidate)
    _clock_block = "\n".join(_timing_lines(candidate))
    direction_fa = "سناریوی احتمالی خرید" if candidate.direction == "LONG" else "سناریوی احتمالی فروش"
    evidence_blocks = []
    for item in candidate.evidence:
        status = "✅" if item.confirmed else "⚠️"
        evidence_blocks.append(f"{status} <b>{_e(item.title)}</b>\n\n{_e(item.detail)}")
    # FORMAT-2 (audit 09-15): the 🧩 section merges candidate.confirmations
    # with the technical aids. Two bugs fixed: (1) _tech_aids_lines already
    # carries its own "• " — re-bulleting produced "• • 📊"; (2) the empty
    # fallback «تأیید کمکی اضافه‌ای ثبت نشده است.» used to print even when
    # aids existed right below it — a self-contradicting message. The
    # fallback now only speaks when the merged list is truly empty.
    # FORMAT-3 (Viva 09-16): part-2 concepts are SEPARATED by item rules and
    # every title is bold — «بین مفاهیم خطوط جداکننده بیاد، وگرنه نامفهوم است».
    _aid_lines = _tech_aids_lines(candidate)
    _conf_lines = [f"• {_e(item)}" for item in candidate.confirmations] + _aid_lines
    if not _conf_lines:
        _conf_lines = ["• تأیید کمکی اضافه‌ای ثبت نشده است."]
    warn_items = [str(x) for x in (candidate.warnings or []) if str(x).strip()]
    if not warn_items:
        warn_items = ["این پیام فقط رصد بازار است؛ شرط تبدیل به سیگنال در بخش ⚖️ آمده است.",
                      f"عبور معتبر از {_price(candidate.sl)} سناریو را باطل می‌کند."]
    _warn_lines = [f"• {_e(x)}" for x in warn_items]
    # «مهم‌ترین نشانهٔ داخلی روی ناحیه + تحلیل دوخطی» — whichever of
    # engulfing/pin/doji/compression actually formed, in the setup's own voice.
    _zt = (candidate.metadata or {}).get("zone_trigger") or {}
    _zt_sec = ""
    if _zt.get("title_fa"):
        _zt_sec = (f"🔥 <b>نشانهٔ فعال روی ناحیه</b>\n<b>{_e(str(_zt['title_fa']))}</b>\n"
                   + "\n".join(_e(str(x)) for x in (_zt.get("lines") or [])) + "\n"
                   + VIVA_SEP + "\n")
    # empty sections never print as a gap between two separators (Viva law
    # 2026-09-12): the block exists only when it carries content
    if evidence_blocks:
        evidence_sec = ("\n\n" + VIVA_SEP + "\n\n"
                        + ("\n\n" + VIVA_SEP + "\n\n").join(evidence_blocks)
                        + "\n\n" + VIVA_SEP + "\n")
    else:
        evidence_sec = "\n" + VIVA_SEP + "\n"
    tf_tag = str(candidate.trigger_timeframe or "").upper()
    head = str(candidate.strategy_fa)
    setup_line_fa = head.split("|", 1)[-1].strip() if "|" in head else head
    public_name = public_setup_name(candidate.setup_code)
    return (
        # Viva 2026-09-12 (verbatim skeleton): 🏷 label first, the unique 🆔
        # code right under it (same rule as the hit messages), then the fixed
        # educational header block; every concept separated by ━━━ to the end.
        f"🏷 <b>VIVA-{_e(public_name)}</b>\n"
        f"🆔 <code>{_e(_public_code(candidate))}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📚 <b>تحلیل آموزشی | ستاپ در حال بررسی</b>\n"
        f"⛔ <b>این پیام تأیید ورود نیست</b>\n"
        f"👀 فقط برای رصد بازار و اهداف آموزشی\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🪙 <b>{_e(candidate.symbol)}</b>  •  {_e(candidate.style)}  •  {_e(tf_tag)}\n"
        f"🌐 {_e(_market_label(candidate))}\n"
        f"🧭 {_e(direction_fa)}\n"
        f"🎯 ستاپ: <b>VIVA-{_e(public_name)}</b> | {_e(setup_line_fa)}\n"
        f"⭐ امتیاز فعلی: <b>{candidate.score}/10</b>\n"
        + evidence_sec
        +        f"🔎 <b>ناحیه‌ای که زیر نظر داریم</b>\n\n"
        f"از <b>{_price(candidate.entry_zone_bottom)}</b> تا <b>{_price(candidate.entry_zone_top)}</b>\n"
        f"سطح ابطال سناریو: <b>{_price(candidate.sl)}</b>\n"
        + ("🛑 استاپ ساختاری دورتر از سقفِ این تایم‌فریم بود؛ طبق قانون ۰۹-۲۱ استاپ روی سقف "
           "تنظیم شد و سناریو حفظ شد.\n" if (candidate.metadata or {}).get("stop_clamped") else "")
        + (f"🎯 <b>ورود دوم ریسکی PINWALL: {_price(float((candidate.metadata or {}).get('pinwall_entry2')))}</b>\n"
           f"این ورود فقط برای PINWALL است؛ بعد از کلوز معتبر، نزدیک سویینگ محلی قرار می‌گیرد و استاپ اصلی پشت همان سویینگ می‌ماند.\n"
           if candidate.setup_code in {"PINVAL","PINWALLQ"} and float((candidate.metadata or {}).get("pinwall_entry2") or 0) > 0 else "")
        +
        f"{VIVA_SEP}\n"
        + _confirm_rule_block(candidate) + "\n"
        f"{VIVA_SEP}\n"
        f"🧭 <b>کانتکست تایم بالاتر</b>\n"
        + "\n".join(
            f"• {_e(b)}" for b in _htf_context_bits(candidate)) + "\n"
        f"{VIVA_SEP}\n"
        f"🧩 <b>تأییدهای کمکی</b>\n"
        + "\n".join(_conf_lines) + "\n"
        f"{VIVA_SEP}\n"
        + _zt_sec
        + "⚠️ <b>شرایط و هشدارها</b>\n"
        + "\n".join(_warn_lines) + "\n"
        + f"{VIVA_SEP}\n"
        + _ai_detail_block(candidate)
        + f"⛔ ورود، اهرم و حجم پوزیشن هنوز پیشنهاد نمی‌شود\n"
        f"✅ در صورت تکمیل شرایط، ابتدا Approaching و سپس Confirmed ارسال می‌شود.\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        + _clock_block + "\n"
        + f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📢 <b>{_e(SETTINGS.channel_name)}</b>"
    )


def _ai_detail_block(candidate: SignalCandidate) -> str:
    """Viva 2026-09-14 «این فرمت و قوانین بصری برای همهٔ ستاپ‌ها یکسان است»:
    the detailed alert ALWAYS carries the AI read + the management preview —
    the sections VIVA-TLBREAK used to own. PINWALLQ, PINWALL, ALBROX and
    PINVAL now speak with the same voice; only the content differs per setup."""
    out: List[str] = []
    try:
        variant = str((candidate.metadata or {}).get("strategy_variant") or "").upper()
        if (str(candidate.setup_code or "").upper() == "TLBREAK"
                and variant in {"VIVA_TLBREAK", "TLBREAK_NATIVE"}):
            out.append(_sep_bullets(_viva_tlbreak_sections(candidate)) + "\n")
        else:
            out.append(_sep_bullets(_ai_note(candidate)) + "\n")
            try:
                from bot.messages_viva_tlbreak import management_fa
                final = float((candidate.metadata or {}).get("viva_final_target")
                              or candidate.tp2 or 0)
                if final:
                    out.append(_sep_bullets(management_fa(candidate.planned_entry, candidate.sl, final,
                                             candidate.direction,
                                             title=f"VIVA-{public_setup_name(candidate.setup_code)}")) + "\n")
            except Exception:
                pass
    except Exception:
        return ""
    out.append(f"{VIVA_SEP}\n")
    return "\n".join(x for x in out if x.strip())


def _market_intelligence_block(candidate: SignalCandidate) -> str:
    """R31 — compact auxiliary order-flow/derivatives read.

    This section is additive only: it cannot alter setup geometry, unique IDs,
    message chaining, fonts, headings, or execution decisions.
    """
    try:
        from analysis.market_intelligence import intelligence_note
        lines = intelligence_note(candidate)
    except Exception:
        lines = []
    if not lines:
        return ""
    return "📡 <b>تحلیل کمکی جریان بازار</b>\\n" + "\\n".join(f"• {_e(x)}" for x in lines)


def _ai_note(candidate: SignalCandidate) -> str:
    """🤖 AI Suggestion block — deterministic multi-TF read produced by the
    engine (not an external LLM): regime, risk points, and the one thing that
    would improve or kill the setup."""
    md = candidate.metadata or {}
    lines: List[str] = []
    direction_fa = "صعودی 🟢" if candidate.direction == "LONG" else "نزولی 🔴"
    lines.append(f"بازار در این نماد فعلاً ساختار {direction_fa} می‌سازد.")
    if candidate.setup_code == "TLBREAK":
        stage = md.get("tl_stage")
        if stage == "PRE_BREAK":
            lines.append("قیمت هنوز پشت خط داینامیک است؛ ورود زودتر از Close معتبر یعنی شکار فیک‌اوت. صبر برای شکست.")
        else:
            lines.append("شکست با Close انجام شده؛ ورود فقط روی اولین بازگشت به بیس داخل کندل شکست — نه تعقیب قیمت.")
        if md.get("tl_touches", 0) >= 1:
            lines.append(f"خط فعال {int(md.get('tl_touches', 0))}+ برخورد قبلی دارد؛ اعتبار ساختاری بالاتر است.")
    elif candidate.setup_code == "P1234":
        lines.append("الگوی ۱-۲-۳-۴ فقط زمانی می‌ارزد که بازار پرانرژی باشد؛ در رنجِ خشک بهترین ترید «ننشستن» است.")
    elif candidate.setup_code in ("PINWALLQ", "PINVAL", "PINWALL"):
        # Viva 2026-09-15 («نظر هوش مصنوعی و ... هم بهینه کن»): the pin family
        # gets its OWN doctrine read — what the pin did, what activates the
        # scenario, and the quality anatomy when the Q score exists.
        _q = md.get("pinwall_quality") or {}
        if _q:
            lines.append(
                f"اجزای امتیاز کیفیت: آناتومی {float(_q.get('anatomy') or 0):g}/30، "
                f"موقعیت {float(_q.get('location') or 0):g}/27، "
                f"کانتکست {float(_q.get('context') or 0):g}/20، "
                f"بایاس {float(_q.get('bias') or 0):g}/10.")
        lines.append("پین‌بار نقدشوندگیِ ناحیه را جارو کرده و بسته‌شدنش نشانهٔ ورودِ پولِ مخالف است؛ "
                     "اما خودِ پین دستور ورود نیست — اعتبار با اولین کلوزِ معتبر به جهت سناریو است.")
        lines.append("بازگشت قیمت به میانهٔ بدنهٔ پین، نشانهٔ ضعفِ سناریوی بازگشتی است؛ "
                     "تا آن لحظه ناحیه زیر نظر می‌ماند.")
        if md.get("pin_zone_fa"):
            lines.append(f"محل پین: {str(md['pin_zone_fa'])} — هرچه ناحیه تازه‌تر و لمس‌نشده‌تر، واکنش معتبرتر.")
    elif candidate.setup_code == "ALBROX":
        lines.append("اسپایک غیرعادی، بازپس‌گیری جزئی و بیسِ فشردهٔ ۶ تا ۱۰ کندلی با کلوز شکسته شده — "
                     "دکترین: ادامهٔ حرکت به جهتِ بازپس‌گیری.")
        lines.append("نقضِ سناریو: بازگشت کلوز به داخلِ بیس؛ تا بیرون ماندنِ کلوز، بریک معتبر است.")
        if md.get("albrox_pinwall_confirm"):
            lines.append("پین‌بارِ هم‌جهت هم روی ناحیه ثبت شده — تأییدیهٔ کمکیِ پینوال برای همین سناریو.")
    elif candidate.setup_code == "TECHCLASSIC":
        lines.append("الگوی کلاسیک روی لبهٔ ناحیه شکل گرفته — ابطالِ الگو همان سطحِ ابطالِ سناریو است؛ "
                     "منتظر کلوزِ فراتر از ضلعِ الگو بمان، نه شدوی لحظه‌ای.")
    # Viva 09-20 round 10: the rr advice line is retired together with the
    # gate — the ladder is a price path, not a ratio, so no R:R warning.

    if not candidate.execution_ready:
        lines.append("یکی از گیت‌های اجباری هنوز سبز نیست؛ این تحلیل آموزشی است و وارد فاز اجرایی نمی‌شود.")
    adx_ctx = float(md.get("adx", 0) or 0)
    if adx_ctx >= 25:
        lines.append(f"روند پرانرژی است (ADX≈{adx_ctx:.0f})؛ پولبک‌های کوتاه‌مدت‌تر از انتظار معمول‌اند.")
    lines.append(f"ابطال سناریو: عبور معتبر از {_price(candidate.sl)} — قبل از آن هیچ تصمیمی نگیر.")
    return "🤖 <b>پیشنهاد هوش مصنوعی</b>\n" + "\n".join(f"• {_e(x)}" for x in lines)


def build_approaching_message(candidate: SignalCandidate, current_price: float, distance_atr: float) -> str:
    candidate = _final_stop_guard(candidate)
    waiting = "حفظ ناحیه و بسته‌شدن کندل تأییدی همراه با شکست Micro Structure"
    return (
        f"⚡ <b>APPROACHING ENTRY ZONE</b>\n"
        f"⛔ <b>هنوز ورود تأیید نشده است</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🪙 <b>{_e(candidate.symbol)}</b> • {_e(candidate.style)} • {_e(candidate.direction)}\n"
        f"🌐 {_e(_market_label(candidate))}\n"
        f"🎯 {_e(candidate.strategy_fa)}\n"
        f"⭐ {candidate.score}/10\n"
        f"🆔 <code>{_e(_public_code(candidate))}</code>\n\n"
        f"📍 ناحیه بررسی: <b>{_price(candidate.entry_zone_bottom)} – {_price(candidate.entry_zone_top)}</b>\n"
        f"💹 قیمت فعلی: <b>{_price(current_price)}</b>\n"
        f"📏 {'فاصله تا ناحیه: <b>%.2f ATR</b>' % distance_atr if distance_atr > 0 else 'قیمت همین حالا <b>داخل ناحیهٔ بررسی</b> است'}\n\n"
        f"{_why_fa(candidate)}\n\n"
        f"🔎 در انتظار: {_e(waiting)}\n\n"
        f"{_htf_context_fa(candidate)}\n\n"
        f"{_market_intelligence_block(candidate)}\n\n"
        f"{_ai_note(candidate)}\n\n"
        f"👀 آماده بررسی چارت باشید، اما تا پیام Confirmed وارد نشوید.\n"
        f"📢 <b>{_e(SETTINGS.channel_name)}</b>"
    )


def _tohom_line(candidate: SignalCandidate) -> str:
    """r47 TOHOM — one brief row when the entry was confirmed early by the
    sub-TF engine; absent (no layout change) on normal close confirms."""
    md = candidate.metadata or {}
    if not md.get("tohom"):
        return ""
    note = str(md.get("tohom_note_fa") or "").strip()
    return f"⚡ {note}" if note else "⚡ تأیید زودهنگام توهم."


def build_confirmed_message(candidate: SignalCandidate) -> str:
    candidate = _final_stop_guard(candidate)
    mm = build_money_management(candidate)
    reasons = []
    for index, item in enumerate([item for item in candidate.evidence if item.confirmed], start=1):
        reasons.append(f"<b>{index}. {_e(item.title)}</b>\n{_e(item.detail)}")
    mm_warning = "\n⚠️ حجم به سقف Margin مجاز محدود شده است." if mm.get("margin_capped") else ""
    invalidation_label = (
        "قیمت ابطال تحلیل (مرجع محاسبه، نه دستور اجباری Stop)"
        if candidate.style.upper() in {"SWING", "GRAND"}
        else "قیمت ابطال تحلیل / Stop پیشنهادی"
    )
    management_note = (
        "در Swing این سطح مرز ابطال تحلیل است؛ محل سفارش Stop و نحوه خروج باید با مدیریت شخصی معامله‌گر تنظیم شود."
        if candidate.style.upper() in {"SWING", "GRAND"}
        else "Stop و اندازه پوزیشن صرفاً پیشنهاد سیستم‌اند و باید با مدیریت شخصی معامله‌گر تطبیق داده شوند."
    )
    # Viva 09-19 ladder ruling: the confirmed message must show the SAME
    # levels/weights the monitor executes — read them from the ladder itself.
    _lad = (candidate.metadata or {}).get("target_ladder") or {}
    if not _lad.get("targets"):
        try:
            _lad = build_ladder(candidate.planned_entry, candidate.sl,
                                candidate.direction, getattr(candidate, "market", {}) or {},
                                candidate.tp2,
                                trigger_tf=str(candidate.trigger_timeframe or "15m"))
        except Exception:
            _lad = {"targets": [candidate.tp1, candidate.tp2],
                    "weights": list(EXIT_WEIGHTS)}
    _tgts = [float(t) for t in (_lad.get("targets") or [])]
    _wts = [float(w) for w in (_lad.get("weights") or EXIT_WEIGHTS)]
    # round 14: distances are shown as PERCENT of price — never as R multiples
    _pcts = [abs(float(t) - float(candidate.planned_entry))
             / max(abs(float(candidate.planned_entry)), 1e-12) * 100.0 for t in _tgts]
    _tp_rows = "\n".join(
        f"{'└' if i == len(_tgts) - 1 else '├'} TP{i + 1}: <b>{_price(t)}</b> • {r:.1f}٪ • "
        + (f"بستن {w:.0f}%" if w > 0 else "بدون خروج — سطح اطلاع‌رسانی")
        for i, (t, r, w) in enumerate(zip(_tgts, _pcts, _wts)))
    # r47 TOHOM: early-confirmed entries say so on the card, in ONE row
    _tl47 = _tohom_line(candidate)
    _tl47 = f"{_tl47}\n" if _tl47 else ""
    return (
        f"✅ <b>ENTRY CONFIRMED</b>\n"
        f"📊 <b>{_e(candidate.style)} • {_e(candidate.symbol)} • {_e(candidate.direction)}</b>\n"
        f"🌐 {_e(_market_label(candidate))}\n"
        f"{_tl47}"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🎯 ستاپ: <b>{_e(candidate.strategy_fa)}</b>\n"
        f"⭐ کیفیت نهایی: <b>{candidate.score}/10</b> • Grade {mm.get('grade', '-')}\n"
        f"🆔 <code>{_e(_public_code(candidate))}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🧠 <b>دلایل تأیید ورود</b>\n\n"
        + "\n\n".join(reasons)
        + f"\n\n━━━━━━━━━━━━━━━━━━━━\n"
        f"{_htf_context_fa(candidate)}\n\n"
        f"{_market_intelligence_block(candidate)}\n\n"
        f"📍 <b>سطوح معامله</b>\n"
        f"├ Entry: <b>{_price(candidate.planned_entry)}</b>\n"
        f"├ {_e(invalidation_label)}: <b>{_price(candidate.sl)}</b>\n"
        f"{_tp_rows}\n\n"
        f"💼 <b>مدیریت سرمایه بهینه</b>\n"
        f"├ اندازه حساب: <b>${mm.get('account', 0):,.0f}</b>\n"
        f"├ ریسک محاسباتی تا ابطال: <b>{mm.get('risk_pct', 0):.2f}% = ${mm.get('risk_amount', 0):.2f}</b>\n"
        f"├ اهرم کیفیت‌محور و ایمن: <b>{mm.get('leverage', 1)}x</b> (سقف کیفیت {mm.get('quality_leverage_cap', 1)}x)\n"
        f"├ Margin پیشنهادی: <b>${mm.get('margin', 0):.2f} ({mm.get('margin_pct', 0):.1f}%)</b>\n"
        f"├ سقف Margin این کیفیت: <b>{mm.get('margin_limit_pct', 0):.1f}% حساب</b>\n"
        f"├ Position Size: <b>${mm.get('position_size', 0):,.0f}</b>\n"
        f"├ سود تقریبی TP1: <b>${mm.get('tp1_profit', 0):.2f}</b>\n"
        f"├ سود تقریبی هدف نهایی (باقی‌مانده): <b>${mm.get('tp2_profit', 0):.2f}</b>\n"
        f"└ هزینه تخمینی Fee/Slippage: <b>${mm.get('estimated_roundtrip_cost', 0):.2f}</b>"
        f"{mm_warning}\n\n"
        f"{_ai_note(candidate)}\n\n"
        f"📌 پیشنهاد سیستم: بعد از TP1 استاپ به ورودِ خالص (ورود + کارمزد/لغزش) منتقل می‌شود و بین هر دو هدف، کف حفاظتیِ فرمول‌محور فقط در جهت سود حرکت می‌کند (بدون برگشت).\n"
        f"⚠️ لمس/عبور معتبر از {_price(candidate.sl)} سناریوی تحلیلی را باطل می‌کند.\n"
        f"🧭 {_e(management_note)}\n"
        f"📢 <b>{_e(SETTINGS.channel_name)}</b>"
    )


def _store_alert_message_id(candidate: SignalCandidate, key: str, mid: Optional[int]) -> None:
    if not mid:
        return
    candidate.metadata[key] = int(mid)
    try:
        from database.candidate_store import update_candidate as _persist
        _persist(candidate)
    except Exception as exc:  # pragma: no cover - defensive
        print(f"Alert message id persist warning {candidate.signal_id}: {exc}")


_BIAS_FA = {"BULLISH": "صعودی 🟢", "BEARISH": "نزولی 🔴", "NEUTRAL": "خنثی ⚪"}


def _compact_alert_caption(candidate: SignalCandidate, extra_lines: Optional[list] = None,
                           score: Optional[int] = None) -> str:
    """Viva 2026-09-11: the ONE-LINE-FAMILY compact alert (نمونه AAVE) — the
    full paragraphs live ONLY in the permanent detailed alert of the alerts
    channel; PRO and the alerts short post use this layout."""
    code = _public_code(candidate)
    head = str(candidate.strategy_fa)
    setup_line = head.split("|", 1)[-1].strip() if "|" in head else head
    public_name = public_setup_name(candidate.setup_code)
    # A public brand echoed twice is noise; internal setup codes remain valid
    # aliases only for recognizing legacy text.
    if setup_line.upper().replace(" ", "") in {
            f"VIVA-{str(candidate.setup_code).upper()}",
            str(candidate.setup_code).upper(),
            f"VIVA-{str(public_name).upper()}", str(public_name).upper()}:
        setup_line = ""
    dir_fa = "🧭 سناریوی احتمالی خرید" if candidate.direction == "LONG" else "🧭 سناریوی احتمالی فروش"
    badge, _ = _setup_badge(candidate)
    tf_tag = str(candidate.trigger_timeframe or "").upper()
    if not tf_tag:  # never print an empty TF slot (Viva 09-17)
        from analysis.setups_v7 import timeframe_profile as _tfp9
        tf_tag = str(_tfp9(candidate.style)[2]).upper()
    rows = [
        f"🏷 <b>{_e(badge)}</b>",
        VIVA_SEP,
        "📚 <b>تحلیل آموزشی | ستاپ در حال بررسی</b>",
        "⛔ <b>این پیام تأیید ورود نیست</b>",
        "👀 فقط برای رصد بازار و اهداف آموزشی",
        VIVA_SEP,
        f"🪙 <b>{_e(candidate.symbol)}</b>  •  {_e(candidate.style)}  •  {_e(tf_tag)}",
        f"🌐 {_e(_market_label(candidate))}",
        dir_fa,
        (f"🎯 ستاپ: <b>VIVA-{_e(public_name)}</b> | {_e(setup_line)}"
         if setup_line else f"🎯 ستاپ: <b>VIVA-{_e(public_name)}</b>"),
        f"⭐ امتیاز فعلی: {int(candidate.score if score is None else score)}/10",
        f"🆔 <code>{_e(code)}</code>",
        # R99q32d: the same live row the setup cards carry (his «قیمت لایو اون
        # نماد اضافه بشن .. شبیه پیام‌های ستاپ‌ها»).
        _live_row32(candidate),
        *_law_note_lines(candidate),
        VIVA_SEP,
        "🔎 <b>ناحیه‌ای که زیر نظر داریم</b>",
        f"از {_price(candidate.entry_zone_bottom)} تا {_price(candidate.entry_zone_top)}",
        f"سطح ابطال سناریو: {_price(candidate.sl)}"
        + (" • 🛑 استاپ ساختاری دورتر بود؛ طبق قانون ۰۹-۲۱ روی سقفِ همین تایم‌فریم تنظیم شد."
           if (candidate.metadata or {}).get("stop_clamped") else ""),
        "",
    ]
    # The long rule paragraph lives in the DETAILED alert; the compact keeps
    # its essence so the caption never overruns Telegram's 1024 media cap and
    # gets cut «نصفه».
    _rule = _confirm_rule_fa(candidate).replace(" (پولبک شرط نیست)", "")
    _rule = _rule.split("؛ برای سناریوهای داخلی", 1)[0]
    if len(_rule) > 210:
        cut = _rule.rfind(" ", 0, 210)
        _rule = (_rule[:cut] if cut > 120 else _rule[:210]) + "…"
    rows.append(_rule)
    rows.append("")
    rows += [
        "🧭 <b>کانتکست تایم بالاتر</b>",
        f"• بایاس ساختاری: {_BIAS_FA.get(str(candidate.bias).upper(), _e(str(candidate.bias)))}",
    ]
    rows += _timing_lines(candidate)
    for line in (extra_lines or []):
        rows.append(line)
    # FORMAT-3 + 09-16 NIGHT RULING (verbatim): «پیام مختصر رو بصورت کپشن
    # نذار؛ اول عکس چارت، بلافاصله پیام مختصر» — the compact travels as a
    # PLAIN TEXT message right behind its chart bubble, so the 4096 text cap
    # holds the FOUR FULL aid analyses with item separators, exactly like the
    # detailed alert. No digest, no caption, no split, no continuation.
    _aids = _tech_aids_lines(candidate)
    if _aids:
        rows += [VIVA_SEP_ITEM, "🧩 <b>تأییدهای کمکی</b>"]
        for _i, _a in enumerate(_aids):
            if _i:
                rows.append(VIVA_SEP_ITEM)
            rows.append(_a)
    rows += [
        VIVA_SEP,
        "⛔ ورود، اهرم و حجم پوزیشن هنوز پیشنهاد نمی‌شود",
        "✅ در صورت تکمیل شرایط، ابتدا Approaching و سپس Confirmed ارسال می‌شود.",
        VIVA_SEP,
        "📢 VivaMon Labs Pro",
    ]
    out = "\n".join(rows)
    # one-message law under the 4096 TEXT cap: degrade only in the impossible
    # case (aids one-by-one from the bottom; core never drops).
    if len(out) > 4090:
        _aid_marks = ("🕐 سشن", "📊", "", "")

        def _is_aid(r: str) -> bool:
            return r.startswith("• ") and any(m in r for m in _aid_marks)

        while len(out) > 4090:
            _idxs = [i for i, r in enumerate(rows) if _is_aid(r)]
            if not _idxs:
                break
            _drop = _idxs[-1]
            rows.pop(_drop)
            if _drop > 0 and rows[_drop - 1] == VIVA_SEP_ITEM:
                rows.pop(_drop - 1)
            out = "\n".join(rows)
    return out


def _setup_chain_get(candidate: SignalCandidate) -> dict:
    try:
        from database.bot_kv import get_json
        return dict(get_json(f"setup_chain|{_public_code(candidate)}", {}) or {})
    except Exception:
        return {}


def _setup_chain_set(candidate: SignalCandidate, value: dict) -> None:
    _setup_chain_set_by_code(_public_code(candidate), value)


def _setup_chain_set_by_code(code: str, value: dict) -> None:
    # Viva 2026-09-16: MERGE, never overwrite — concurrent lifecycle writers
    # used to clobber the journal channel's sig_* reply keys with stale dicts,
    # which is why the VIVA-MON-SIGNALS ladder arrived un-linked.
    try:
        from database.bot_kv import get_json, set_json
        cur = dict(get_json(f"setup_chain|{code}", {}) or {})
        cur.update(dict(value))
        set_json(f"setup_chain|{code}", cur)
    except Exception as exc:  # pragma: no cover - defensive
        print(f"setup chain persist warning {code}: {exc}")


def _chain_by_code_get(code: str) -> dict:
    try:
        from database.bot_kv import get_json
        return dict(get_json(f"setup_chain|{code}", {}) or {})
    except Exception:
        return {}


def _fa_guard(text: str) -> str:
    """r42 — kill the mojibake class («جارت ثابت بکسگتال» on his phone):
    Arabic PRESENTATION-FORM codepoints (U+FB50–U+FEFF) must never ride in an
    outgoing Telegram label — some device fonts substitute lookalike wrong
    glyphs for them. NFKC folds any shaped run back to base letters; a clean
    logical string passes through untouched (no-op)."""
    import unicodedata as _ud42
    raw = str(text or "")
    if any(0xFB50 <= ord(ch) <= 0xFEFF for ch in raw):
        return _ud42.normalize("NFKC", raw)
    return raw


def _chart_label(symbol: str = "", code: str = "", title_fa: str = "") -> str:
    """ONE-line Persian label for a chart photo bubble (Viva 2026-09-16: the
    readable text must NEVER ride as a photo caption again)."""
    code = _ascii_digits(code)
    parts = [p for p in (f"📊 چارت {_e(symbol)}" if symbol else "📊 چارت",
                         f"<code>{_e(code)}</code>" if code else "",
                         _fa_guard(title_fa))]
    return _fa_guard(" • ".join(p for p in parts if p))


def _copy_telegram_message(from_chat_id: str, from_message_id: int,
                           chat_id: str, caption: str = "",
                           reply_to_message_id: Optional[int] = None,
                           audit_kind: str = "message-copy") -> Optional[int]:
    """Copy an existing Telegram message server-side, without media transfer."""
    if (not TOKEN or not from_chat_id or not int(from_message_id or 0)
            or not chat_id):
        return None
    payload = {
        "chat_id": str(chat_id),
        "from_chat_id": str(from_chat_id),
        "message_id": int(from_message_id),
    }
    if caption:
        payload["caption"] = str(caption)
        payload["parse_mode"] = "HTML"
    if reply_to_message_id:
        payload["reply_to_message_id"] = int(reply_to_message_id)
        payload["allow_sending_without_reply"] = True
    result = _tg_post(
        "https://api.telegram.org/bot" + TOKEN + "/copyMessage",
        data=payload, timeout=20)
    if not result:
        return None
    mid = int(result.get("result", {}).get("message_id") or 0) or None
    _audit_send(audit_kind, chat_id, mid)
    return mid


def _copy_photo_message(from_chat_id: str, from_message_id: int,
                        chat_id: str, label: str = "",
                        reply_to_message_id: Optional[int] = None) -> Optional[int]:
    """Compatibility wrapper for a server-side confirmation-photo copy."""
    return _copy_telegram_message(
        from_chat_id, from_message_id, chat_id, caption=label,
        reply_to_message_id=reply_to_message_id, audit_kind="photo-copy")


def _send_photo_file_id(file_id: str, chat_id: str, label: str = "",
                        reply_to_message_id: Optional[int] = None,
                        reply_markup: Optional[dict] = None) -> Optional[int]:
    """Mirror an already-rendered Telegram chart by file_id.
    No PNG upload, no rendering, no chart bytes copied through Railway."""
    if not TOKEN or not chat_id or not file_id:
        return None
    payload = {"chat_id": chat_id, "photo": str(file_id), "caption": label or "📊 چارت",
               "parse_mode": "HTML"}
    if reply_to_message_id:
        payload["reply_to_message_id"] = int(reply_to_message_id)
        payload["allow_sending_without_reply"] = True
    if reply_markup:
        import json
        payload["reply_markup"] = json.dumps(reply_markup)
    result = _tg_post("https://api.telegram.org/bot" + TOKEN + "/sendPhoto",
                      data=payload, timeout=20)
    if not result:
        return None
    mid = int(result.get("result", {}).get("message_id") or 0) or None
    _audit_send("photo-file-id", chat_id, mid)
    return mid


_CHAT_SEND_LOCKS: Dict[str, threading.RLock] = {}
_CHAT_SEND_LOCKS_GUARD = threading.Lock()


def _chat_send_lock(target) -> threading.RLock:
    """Per-chat REENTRANT lock: a package holds it across its own sends while
    each individual send re-enters it (RLock, never a bare Lock — a nested
    acquire on the same thread would deadlock the whole publisher)."""
    with _CHAT_SEND_LOCKS_GUARD:
        _lk = _CHAT_SEND_LOCKS.get(str(target))
        if _lk is None:
            _lk = threading.RLock()
            _CHAT_SEND_LOCKS[str(target)] = _lk
        return _lk


class _package:
    """R99q15 (his 10-16 ruling: «کاری بکن که همیشه چارت و پیامش باهم و پشت
    سرهم بیان»): a chart + its text (and any separator that belongs to the same
    package) are published ATOMICALLY per chat. Every sender takes the chat's
    lock for its own request, so no other lane can slip a foreign message
    between a package's chart and its text."""

    def __init__(self, chat_id):
        self._target = chat_id

    def __enter__(self):
        self._lock = _chat_send_lock(self._target)
        self._lock.acquire()
        return self

    def __exit__(self, *exc):
        try:
            self._lock.release()
        except Exception:
            pass
        return False


def _post_chart_then_text(chart, text: str, target, reply_to=None,
                          reply_markup=None, label: str = "", file_id: str = "",
                          required_chart: bool = False,
                          spot_domino: bool = False) -> tuple:
    """Viva 2026-09-16 (verbatim ruling): «پیام مختصر رو بصورت کپشن نذار؛ اول
    عکس چارت، بلافاصله پیام مختصر، تا پیام چندپاره و نصفه نشه» — the chart goes
    up as its own photo bubble carrying ONLY a one-line Persian label, then
    the whole text follows IMMEDIATELY as a plain message (4096 cap ⇒ never
    split, never a detached caption tail, any length fits ONE message).
    The text message carries the chain (reply/markup) and its id is what the
    chain stores. Returns (photo_mid, text_mid)."""
    # r30 (Viva 09-26, «چارت میاد بعد پیامش چند پیام بعد»): the photo and its
    # text must be ATOMIC per chat — a parallel send interleaving between them
    # detached captions from their charts. One lock per chat serializes the
    # pair; global pacing still applies inside the senders.
    with _chat_send_lock(target):
        photo_mid = 0
        chart_required = bool(required_chart or file_id or chart)
        photo_parent = int(reply_to or 0) or None if spot_domino else None
        if file_id:
            photo_mid = int(_send_photo_file_id(
                file_id, target, label=label,
                **({"reply_to_message_id": photo_parent} if photo_parent else {})) or 0)
        elif chart:
            photo_mid = int(send_photo(
                chart, label or "📊 چارت", target,
                **({"reply_to_message_id": photo_parent} if photo_parent else {})) or 0)
        # Required-chart publication is all-or-nothing.  A failed photo can no
        # longer leak a text-only signal card into any destination.
        if chart_required and not photo_mid:
            return 0, 0
        # Spot's domino has two explicit edges: chart → predecessor, then its
        # explanation → that chart.  Other lanes retain their historical rule
        # where the text itself quotes the predecessor.
        text_parent = photo_mid if spot_domino and photo_mid else int(reply_to or 0)
        _text_kw = {"reply_to_message_id": int(text_parent or 0) or None}
        if reply_markup is not None:
            _text_kw["reply_markup"] = reply_markup
        text_mid = int(send_message(text, target, **_text_kw) or 0)
        if chart_required and not text_mid:
            # Telegram has no multi-request transaction.  Roll the orphan photo
            # back; its file_id remains reusable for an exact retry.
            try:
                delete_message(str(target), int(photo_mid))
            except Exception:
                pass
            return 0, 0
    return photo_mid, text_mid


def _post_stage_chart_then_text(candidate_or_sid, stage: str, role: str,
                                chart, text: str, target, *, reply_to=None,
                                reply_markup=None, label: str = "",
                                file_id: str = "",
                                spot_domino: bool = False,
                                copy_from_chat: str = "",
                                copy_from_message_id: int = 0,
                                copy_from_text_message_id: int = 0) -> tuple:
    """Atomically claim and deliver one immutable stage/destination package.

    The database reservation is semantic (not display-ID based), stage-aware and
    destination-aware.  ``SENDING`` is persisted before Telegram is contacted;
    an uncertain crash is therefore blocked from blind replay rather than
    creating a duplicate chart/text pair.
    """
    if hasattr(candidate_or_sid, "signal_id") and not _publication_score_gate(
            candidate_or_sid, stage):
        return 0, 0
    sid = (str(candidate_or_sid.signal_id) if hasattr(candidate_or_sid, "signal_id")
           else str(candidate_or_sid or ""))
    chat = str(target or "")
    if not sid or not chat:
        return 0, 0

    from database.publication_state import (
        claim_publication, commit_publication, mark_retryable, mark_sending,
        mark_uncertain, record_partial,
    )
    def _terminal_external_outcome(reason: str, state: str = "UNCERTAIN") -> None:
        # At-most-once means an unaddressable Telegram outcome is never blindly
        # replayed.  Stamp the candidate as operator-owned so its 10-second
        # monitor cannot keep fetching/rendering/logging a transaction that the
        # publication ledger has deliberately closed.
        if not hasattr(candidate_or_sid, "metadata"):
            return
        md = candidate_or_sid.metadata if isinstance(candidate_or_sid.metadata, dict) else {}
        md["publication_terminal"] = True
        md["publication_terminal_state"] = str(state or "UNCERTAIN").upper()
        md["publication_terminal_stage"] = str(stage)
        md["publication_terminal_role"] = str(role)
        md["publication_terminal_destination"] = str(chat)
        md["publication_terminal_reason"] = str(reason or "external outcome unknown")[:500]
        md["publication_terminal_at"] = datetime.now(timezone.utc).isoformat(
            timespec="seconds")
        candidate_or_sid.metadata = md

    claim = claim_publication(candidate_or_sid, stage, role, chat)
    if claim.committed:
        return int(claim.photo_message_id or 0), int(claim.text_message_id or 0)
    if not claim.acquired:
        if str(claim.state or "").upper() in {"UNCERTAIN", "QUARANTINED"}:
            _terminal_external_outcome(
                f"publication ledger blocked replay: {claim.outcome}:{claim.state}",
                str(claim.state or "UNCERTAIN"))
        print(f"Stage delivery claim blocked {sid}/{stage}/{role}/{chat}: "
              f"{claim.outcome}:{claim.state}")
        return 0, 0

    try:
        from bot.stage_artifacts import get_delivery, record_delivery
        done = get_delivery(sid, stage, role, chat)
        if done:
            photo_done = int(done.get("photo_message_id") or 0)
            text_done = int(done.get("text_message_id") or 0)
            if photo_done and text_done and mark_sending(claim) and commit_publication(
                    claim, photo_message_id=photo_done, text_message_id=text_done):
                return photo_done, text_done
            mark_uncertain(
                claim, "legacy delivery receipt could not be adopted",
                photo_message_id=photo_done, text_message_id=text_done)
            return 0, 0
    except Exception as exc:
        mark_retryable(claim, f"artifact delivery lookup failed: {exc}")
        print(f"Stage delivery lookup failed {sid}/{stage}/{role}: {exc}")
        return 0, 0

    file_id = str(file_id or _stage_file_id(sid, stage) or "")
    copy_source = bool(copy_from_chat and int(copy_from_message_id or 0))
    copy_text_source = bool(
        copy_from_chat and int(copy_from_text_message_id or 0))
    if copy_text_source and not copy_source:
        mark_retryable(claim, "Telegram text copy requires a photo source receipt")
        return 0, 0
    if not chart and not file_id and not copy_source:
        mark_retryable(claim, "required chart missing before send")
        print(f"Stage delivery blocked {sid}/{stage}/{role}: required chart missing")
        return 0, 0

    def _rollback_external(ids, reason: str, *, unknown_outcome: bool = False):
        clean = [int(mid) for mid in ids if int(mid or 0) > 0]
        if not clean:
            # A Telegram request was attempted but returned no identity.  Its
            # external outcome cannot be proven, so at-most-once stays closed.
            mark_uncertain(claim, reason)
            _terminal_external_outcome(reason, "UNCERTAIN")
            return
        try:
            receipt = delete_messages_outcome(chat, clean)
        except Exception as exc:
            receipt = {"ok": False, "status": "DELETE_EXCEPTION",
                       "api_description": str(exc)}
        rolled_back = bool(receipt.get("ok"))
        if rolled_back and not unknown_outcome:
            mark_retryable(claim, reason + " | rollback=" + str(receipt.get("status") or ""))
        else:
            # Deleting all *known* IDs is insufficient when another request may
            # have succeeded without returning its ID (notably a text timeout).
            # That unaddressable side effect keeps the package UNCERTAIN.
            _terminal_reason = reason + " | rollback=" + str(receipt)[:600]
            mark_uncertain(
                claim, _terminal_reason,
                photo_message_id=(clean[0] if clean and not rolled_back else 0),
                text_message_id=(clean[1] if len(clean) > 1 and not rolled_back else 0))
            _terminal_external_outcome(_terminal_reason, "UNCERTAIN")

    with _chat_send_lock(chat):
        # This transition commits before the first external request. A second
        # worker can now only observe SENDING and must fail closed.
        if not mark_sending(claim):
            return 0, 0
        photo_parent = (int(reply_to or 0) or None) if spot_domino else None
        if copy_source:
            photo_mid = int(_copy_photo_message(
                str(copy_from_chat), int(copy_from_message_id), chat,
                # Empty caption override preserves the exact main photo card.
                label="",
                **({"reply_to_message_id": photo_parent}
                   if photo_parent else {})) or 0)
        elif file_id:
            photo_mid = int(_send_photo_file_id(
                file_id, chat, label=label,
                **({"reply_to_message_id": photo_parent} if photo_parent else {})) or 0)
        else:
            photo_mid = int(send_photo(
                chart, label or "📊 چارت", chat,
                **({"reply_to_message_id": photo_parent} if photo_parent else {})) or 0)
        if not photo_mid:
            _rollback_external([], "photo send returned no receipt")
            return 0, 0
        try:
            photo_recorded = record_partial(
                claim, photo_message_id=photo_mid)
        except Exception as exc:
            photo_recorded = False
            print(f"Stage photo receipt persist failed {sid}/{stage}/{role}: {exc}")
        if not photo_recorded:
            # We know the Telegram id even when PostgreSQL deadlocks.  Delete
            # that addressable orphan before returning; never leave a known
            # external side effect behind merely because its DB write raised.
            _rollback_external([photo_mid], "photo receipt could not be persisted")
            return 0, 0

        if not file_id:
            file_id = _bind_stage_photo(sid, stage, photo_mid, chat)
            if not file_id:
                _rollback_external([photo_mid], "photo file identity binding failed")
                return 0, 0

        # For Spot, the photo quotes the previous stage and the explanation
        # quotes this photo.  The explanation remains the durable stage node,
        # so the next photo can continue the domino without detaching its text.
        # Other products retain the historical text→predecessor relation.
        text_parent = photo_mid if spot_domino else int(reply_to or 0)
        if copy_text_source:
            # Optional compatibility path. COST_SAVER setup confirmations do
            # not enter it: they copy only the photo and send their legacy text.
            text_mid = int(_copy_telegram_message(
                str(copy_from_chat), int(copy_from_text_message_id), chat,
                reply_to_message_id=int(text_parent or 0) or None,
                audit_kind="text-copy") or 0)
        else:
            _text_kw = {"reply_to_message_id": int(text_parent or 0) or None}
            if reply_markup is not None:
                _text_kw["reply_markup"] = reply_markup
            text_mid = int(send_message(text, chat, **_text_kw) or 0)
        if not text_mid:
            _rollback_external([photo_mid], "text send returned no receipt")
            return 0, 0
        try:
            text_recorded = record_partial(
                claim, text_message_id=text_mid)
        except Exception as exc:
            text_recorded = False
            print(f"Stage text receipt persist failed {sid}/{stage}/{role}: {exc}")
        if not text_recorded:
            _rollback_external([photo_mid, text_mid],
                               "text receipt could not be persisted")
            return 0, 0
        try:
            committed = commit_publication(
                claim, photo_message_id=photo_mid, text_message_id=text_mid)
        except Exception as exc:
            committed = False
            print(f"Stage delivery commit recheck {sid}/{stage}/{role}: {exc}")
        if not committed:
            # During a Railway rolling handover, a new worker may atomically
            # adopt this already-complete (photo,text) receipt between our last
            # record_partial and COMMITTED CAS.  Re-read the authoritative row
            # before deleting anything: matching committed ids mean success,
            # not lost ownership.  Different/no ids still take the strict
            # rollback path, preserving the at-most-once contract.
            try:
                observed = claim_publication(
                    candidate_or_sid, stage, role, chat)
            except Exception:
                observed = None
            observed_ids = (
                int(getattr(observed, "photo_message_id", 0) or 0),
                int(getattr(observed, "text_message_id", 0) or 0),
            )
            if not (getattr(observed, "committed", False)
                    and observed_ids == (photo_mid, text_mid)):
                _rollback_external([photo_mid, text_mid],
                                   "publication commit lost ownership")
                return 0, 0

        # The relational state above is authoritative.  Keep the artifact JSON
        # receipt as a compatibility/read model; its failure cannot justify
        # deleting a package already durably committed as public.
        try:
            record_delivery(
                sid, stage, role, chat,
                photo_message_id=photo_mid, text_message_id=text_mid)
        except Exception as exc:
            print(f"Stage artifact receipt mirror failed {sid}/{stage}/{role}: {exc}")
    return photo_mid, text_mid



def _post_stage_text_only(candidate_or_sid, stage: str, role: str,
                          text: str, target, *, reply_to=None,
                          reply_markup=None) -> int:
    """At-most-once lifecycle receipt with no chart allocation or upload.

    ``publication_state`` historically models a photo+text package.  A single
    Telegram text message occupies both receipt columns with the same message
    id; this preserves crash adoption and idempotency without a schema change or
    a fake image.  Existing committed chart+text rows remain readable and return
    their text receipt during a rolling migration.
    """
    sid = (str(candidate_or_sid.signal_id)
           if hasattr(candidate_or_sid, "signal_id")
           else str(candidate_or_sid or ""))
    chat = str(target or "")
    if not sid or not chat or not text:
        return 0
    from database.publication_state import (
        claim_publication, commit_publication, mark_retryable, mark_sending,
        mark_uncertain, record_partial,
    )

    claim = claim_publication(candidate_or_sid, stage, role, chat)
    if claim.committed:
        return int(claim.text_message_id or claim.photo_message_id or 0)
    if not claim.acquired:
        print(f"Text-stage claim blocked {sid}/{stage}/{role}/{chat}: "
              f"{claim.outcome}:{claim.state}")
        return 0
    if not mark_sending(claim):
        return 0

    kwargs = {"reply_to_message_id": int(reply_to or 0) or None}
    if reply_markup is not None:
        kwargs["reply_markup"] = reply_markup
    message_id = int(send_message(text, chat, **kwargs) or 0)
    if not message_id:
        # Telegram may have accepted a request whose response was lost.  Never
        # blind-retry that unknowable external outcome.
        mark_uncertain(claim, "text-only send returned no receipt")
        return 0
    try:
        recorded = record_partial(
            claim, photo_message_id=message_id,
            text_message_id=message_id)
    except Exception as exc:
        recorded = False
        print(f"Text-stage receipt persist failed {sid}/{stage}/{role}: {exc}")
    if not recorded:
        deletion = delete_message_outcome(chat, message_id)
        if deletion.get("ok"):
            mark_retryable(claim, "text-only receipt could not be persisted")
        else:
            mark_uncertain(
                claim, "text-only receipt persist/rollback failed: "
                + str(deletion)[:500], photo_message_id=message_id,
                text_message_id=message_id)
        return 0
    try:
        committed = commit_publication(
            claim, photo_message_id=message_id,
            text_message_id=message_id)
    except Exception as exc:
        committed = False
        print(f"Text-stage commit failed {sid}/{stage}/{role}: {exc}")
    if committed:
        return message_id

    # A rolling worker may have adopted the complete same-id receipt.
    try:
        observed = claim_publication(candidate_or_sid, stage, role, chat)
    except Exception:
        observed = None
    if (getattr(observed, "committed", False)
            and int(getattr(observed, "text_message_id", 0) or 0) == message_id):
        return message_id
    deletion = delete_message_outcome(chat, message_id)
    if deletion.get("ok"):
        mark_retryable(claim, "text-only commit lost ownership")
    else:
        mark_uncertain(
            claim, "text-only commit/rollback failed: " + str(deletion)[:500],
            photo_message_id=message_id, text_message_id=message_id)
    return 0

def _sig_mirror(code: str, kind: str, text: str, chart=None, reply_kind: str = "",
                link: str = "", link_text: str = "", file_id: str = "",
                signal_id: str = "", stage: str = "", subject=None) -> int:
    """PROP-1 (Viva 09-16, approved — channel VIVA-MON-SIGNALS he created and
    admined the bot on): the clean journal mirror. ONLY final alert,
    Confirmed, TP1–5, stop/trail and the final result land there, each quoting
    its predecessor INSIDE that channel (sig_* chain keys), while the existing
    channels keep every message exactly as before. The agreed link-chain walk
    continues cross-channel via a URL button back into the main channel
    («پیام تایید شدن به پیام مختصر کانال اصلی، از اونجا به هشدار ابتدایی و
    بعد پیام مفصل»)."""
    if not journal_enabled(subject) or not CHAT_ID_VIVA_SIGNALS or not code:
        return 0
    try:
        chain = _chain_by_code_get(code)
        if reply_kind == "preconfirm":
            _pre = []
            for _key in ("sig_ready", "sig_watch_a", "sig_approach"):
                try:
                    _value = int(chain.get(_key) or 0)
                    if _value > 0:
                        _pre.append(_value)
                except (TypeError, ValueError):
                    pass
            reply = max(_pre) if _pre else None
        else:
            reply = int(chain.get(f"sig_{reply_kind}") or 0) or None
        markup = ({"inline_keyboard": [[{"text": link_text, "url": link}]]}
                  if link else None)
        _ttl = {"approach": "هشدار آماده‌سازی قدیمی",
                "watch_a": "مرحله A · رصد نزدیک‌شدن",
                "ready": "مرحله B · آمادهٔ بررسی تأیید",
                "confirmed": "تأیید سیگنال",
                "stop": "استاپ / تریل", "result": "نتیجه نهایی"}.get(kind, "")
        if kind.startswith("tp"):
            _ttl = f"هدف {kind[2:]} زده شد"
        if signal_id and stage:
            _ph, mid = _post_stage_chart_then_text(
                signal_id, stage, "journal", chart, text, CHAT_ID_VIVA_SIGNALS,
                reply_to=reply, reply_markup=markup,
                label=_chart_label(code=code, title_fa=_ttl), file_id=file_id)
        else:
            _ph, mid = _post_chart_then_text(
                chart, text, CHAT_ID_VIVA_SIGNALS, reply_to=reply,
                reply_markup=markup, label=_chart_label(code=code, title_fa=_ttl),
                file_id=file_id)
        if not mid and reply:
            # Viva 09-17: a journal entry must NEVER die because its parent
            # (a replaced/deleted update) is gone — retry as a plain post.
            print(f"viva-signals mirror {code}/{kind}: reply target unusable, retry plain")
            if signal_id and stage:
                _ph, mid = _post_stage_chart_then_text(
                    signal_id, stage, "journal", chart, text, CHAT_ID_VIVA_SIGNALS,
                    reply_to=None, reply_markup=markup,
                    label=_chart_label(code=code, title_fa=_ttl), file_id=file_id)
            else:
                _ph, mid = _post_chart_then_text(
                    chart, text, CHAT_ID_VIVA_SIGNALS, reply_to=None,
                    reply_markup=markup, label=_chart_label(code=code, title_fa=_ttl),
                    file_id=file_id)
        if not mid:
            print(f"viva-signals mirror FAILED {code}/{kind}: no message id")
        if mid:
            chain[f"sig_{kind}"] = int(mid)
            if _ph:
                chain[f"sig_{kind}_photo"] = int(_ph)
            _setup_chain_set_by_code(code, chain)
        return int(mid or 0)
    except Exception as exc:
        print(f"viva-signals mirror warning {code}/{kind}: {exc}")
        return 0


def _fa_start(text: str) -> str:
    """Viva 09-17: «هیچ اصطلاح و کلمه انگلیسی اول جمله‌ها در هیچ خطی نیاد» —
    but technical terms are never deleted; they just may not be FIRST. Emoji
    prefixes stay put; an ASCII-leading word gets a Persian opener."""
    m = re.match(r"^([^\w]*)([A-Za-z])", text or "")
    if m:
        head = m.group(1)
        return f"{head}اندیکاتور {text[len(head):]}"
    return text


def _tech_aids_lines(candidate) -> list:
    """Viva 2026-09-13: session + EMA ladder + Fibo level + divergence in
    EVERY lifecycle message — detailed, compact, updates, final."""
    md = candidate.metadata or {}
    rows = []
    sess = str(md.get("session") or "").strip()
    # ── R99q31f ONE SESSION LINE (his 10-20: «بلوکِ تأییدِ سشن در یک خط اعلام
    # شود همراه با تحلیلش»). The block used to print the name on one row and the
    # session's own analysis on the NEXT row — two «🕐» lines, and the second
    # one also ate an EMA/Fibo/RSI slot. Now: name + its analysis, one line.
    _sess_note = ""
    try:
        from analysis.aids_bank import session_note as _sn31
        _sess_note = str(_sn31(sess) or "") if sess else ""
    except Exception:
        _sess_note = ""
    if sess:
        _name = _SESS_FA.get(sess.upper(), sess)
        rows.append(f"• 🕐 سشن آخرین کندل: {_e(_name)}"
                    + (f" — {_e(_sess_note)}" if _sess_note else ""))
    for line in (md.get("tech_aids") or []):
        if str(line).lstrip().startswith("🕐"):
            continue                      # already said in ONE line above
        rows.append(f"• {_e(_fa_start(str(line)))}")
    return rows


def _pro_slot_post(candidate, caption: str, chart=None, markup=None,
                   kind: str = "update", reply_to: Optional[int] = None,
                   file_id: str = "", stage: str = "",
                   text_only: bool = False) -> int:
    """The ONE main-channel writer for every setup (Viva 2026-09-14 link-chain
    law, verbatim): «پیام مختصر همون کد» is the PERMANENT compact anchor —
    updates never delete or edit it; each numbered update REPLACES only the
    previous update and QUOTES the compact (reply_to); thread events (final
    alert / Confirmed) are new messages replying to their predecessor.
    The permanent detailed alert in the alerts channel is untouched here and
    the chain's unique code links the two. Every PRO write in the whole bot
    must route through this function — side-writers are what produced
    «۶ پیام در ۲۶ ثانیه» on ATOM and are illegal now."""
    target = CHAT_ID_EXECUTION or CHAT_ID_ADMIN
    # Viva 2026-09-16 (verbatim): «پیام مختصر رو بصورت کپشن نذار؛ اول عکس
    # چارت، بلافاصله پیام مختصر» — chart bubble first with a one-line label,
    # the readable text right behind as a plain message: never split, never
    # a detached continuation, any length fits ONE message.
    _kind_title = {"compact": "پیام مختصر ستاپ",
                   "update": "به‌روزرسانی رصد"}.get(kind, "")
    _label = _chart_label(symbol=getattr(candidate, "symbol", ""),
                          code=_public_code(candidate), title_fa=_kind_title)
    if text_only:
        _photo_mid = 0
        if stage:
            mid = _post_stage_text_only(
                candidate, stage, "execution", caption, target,
                reply_to=int(reply_to or 0) or None, reply_markup=markup)
        else:
            mid = send_message(
                caption, target,
                reply_to_message_id=int(reply_to or 0) or None,
                reply_markup=markup)
    elif stage:
        _photo_mid, mid = _post_stage_chart_then_text(
            candidate, stage, "execution", chart, caption, target,
            reply_to=int(reply_to or 0) or None, reply_markup=markup,
            label=_label, file_id=file_id)
    else:
        _photo_mid, mid = _post_chart_then_text(
            chart, caption, target, reply_to=int(reply_to or 0) or None,
            reply_markup=markup, label=_label, file_id=file_id)
    if not mid:
        return 0
    try:
        chain = _setup_chain_get(candidate)
        if kind == "compact":
            # permanent anchor: never a delete, never a second live compact
            old_anchor = int(chain.get("anchor_pro") or 0)
            if old_anchor and old_anchor != int(mid):
                # a re-firing compact (chain recreated) REPLACES its own kind
                try:
                    delete_message(str(target), old_anchor)
                    _oph = int(chain.get("anchor_photo") or 0)
                    if _oph:
                        delete_message(str(target), _oph)
                except Exception:
                    pass
            chain["anchor_pro"] = int(mid)
            chain["anchor_photo"] = int(_photo_mid or 0)
            chain["edu_short"] = int(mid)
        elif kind == "update":
            old_slot = int(chain.get("slot") or 0)
            if old_slot and old_slot != int(mid) and old_slot != int(chain.get("anchor_pro") or 0):
                try:
                    delete_message(str(target), old_slot)
                    _oph = int(chain.get("slot_photo") or 0)
                    if _oph:
                        delete_message(str(target), _oph)
                except Exception:
                    pass
            chain["slot"] = int(mid)
            chain["slot_photo"] = int(_photo_mid or 0)
        else:
            chain[str(kind)] = int(mid)
        chain["slot_kind"] = str(kind)
        chain["pro"] = int(mid)
        _setup_chain_set(candidate, chain)
    except Exception as exc:
        print(f"pro slot chain warning {getattr(candidate, 'signal_id', '?')}: {exc}")
    # ── Round-19: the app mirrors EXACTLY what the channel received — the
    # chart via its Telegram file_id, the message text verbatim (HTML+emoji).
    # No re-render, no second copy of the message logic.
    try:
        from database.bot_kv import set_json
        _sid = str(getattr(candidate, "signal_id", "") or "")
        if _sid:
            _fid = (str(file_id or "")
                    or (_LAST_PHOTO_FILE.get(int(_photo_mid or 0)) if _photo_mid else ""))
            if _fid:
                set_json(f"app_chart|{_sid}", {"fid": _fid, "mid": int(_photo_mid)})
            if str(kind) != "update":
                set_json(f"app_msg|{_sid}|{kind}", {"html": str(caption)[:6000]})
            else:
                set_json(f"app_msg|{_sid}|update", {"html": str(caption)[:6000]})
    except Exception as exc:
        print(f"pro slot app-mirror warning {getattr(candidate, 'signal_id', '?')}: {exc}")
    return int(mid)


def send_educational_setup(candidate: SignalCandidate,
                           chart_df: Optional[pd.DataFrame]) -> bool:
    """Publish the initial WATCH as an atomic chart + concise-message package.

    The first public item is an observation, not an entry package. COST_SAVER
    still removes the duplicate long destination, separators and intermediate
    stages, but the concise setup card itself may never publish without its
    evidence chart.
    """
    target = CHAT_ID_EDUCATION or CHAT_ID_ADMIN
    _stamp_source_candle(candidate, chart_df)
    from analysis.publication_freshness import initial_publication_freshness
    fresh, freshness = initial_publication_freshness(candidate, chart_df)
    if not fresh:
        late_minutes = int(round(float(freshness.get("late_minutes") or 0.0)))
        candidate.metadata["stale_detection"] = late_minutes
        print(f"⏳ INITIAL_PUBLICATION_SUPPRESSED {candidate.signal_id}: "
              f"{freshness.get('reason')} · immutable frame age "
              f"{freshness.get('immutable_frame_age_bars')} bar(s)")
        return False
    if not _publication_score_gate(candidate, "alert"):
        return False

    detail_mid = 0
    chart, alert_file_id = None, ""
    if detailed_alerts_enabled(candidate):
        # Legacy/full profile retains the exact atomic package: rendering,
        # separator, photo and long text all hold the education chat lock.
        with _package(target):
            if (public_separators_enabled(candidate)
                    and not candidate.metadata.get("education_separator_attempted")):
                separator_mid = send_signal_separator(target)
                if separator_mid:
                    candidate.metadata["education_separator_message_id"] = int(
                        separator_mid)
                candidate.metadata["education_separator_attempted"] = True
            chart, alert_file_id = (_stage_chart(
                candidate, "alert", chart_df, confirmed=False)
                if chart_df is not None else (None, ""))
            if not chart and not alert_file_id:
                print(f"DETAILED alert blocked {candidate.signal_id}: "
                      "required chart artifact missing")
                return False
            detail_label = (
                f"📚 {_e(candidate.symbol)} • {_e(candidate.style)} • {_e(candidate.setup_code)}\n"
                f"⛔ تأیید ورود نیست\n🕓 ایران: {_iran_time(candidate)}\n"
                f"🆔 <code>{_e(_public_code(candidate))}</code>"
            )
            detail_photo_mid, detail_mid = _post_stage_chart_then_text(
                candidate, "alert", "education", chart,
                build_educational_message(candidate), target,
                label=detail_label, file_id=alert_file_id)
            if not detail_mid:
                print(f"DETAILED alert package failed {candidate.signal_id}")
                return False
            alert_file_id = (alert_file_id
                             or _stage_file_id(candidate.signal_id, "alert"))
            _store_alert_message_id(
                candidate, "education_chart_message_id", detail_photo_mid)
            _store_alert_message_id(
                candidate, "education_message_id", detail_mid)
    else:
        # Active compact contract: one chart + one concise card.  This is a hard
        # invariant rather than an operations toggle; stale cost-profile env
        # values may not leak a text-only setup into Telegram.
        if not initial_alert_chart_enabled(candidate):
            print(f"Initial compact blocked {candidate.signal_id}: "
                  "chart policy invariant disabled unexpectedly")
            return False
        chart, alert_file_id = (_stage_chart(
            candidate, "alert", chart_df, confirmed=False)
            if chart_df is not None else (None, ""))
        if not chart and not alert_file_id:
            print(f"Initial compact blocked {candidate.signal_id}: "
                  "required chart artifact missing")
            return False
        candidate.metadata.pop("initial_watch_text_only", None)

    slot_mid = 0
    try:
        markup = None
        if detail_mid:
            detail_link = _telegram_message_link(target, int(detail_mid))
            if detail_link:
                markup = {"inline_keyboard": [[{
                    "text": "📚 توضیحات کامل هشدار", "url": detail_link}]]}

        # Standalone separators are an extra Telegram message, so the cost
        # profile keeps the owner's exact «one chart + one compact message».
        if public_separators_enabled(candidate):
            try:
                chain0 = _setup_chain_get(candidate)
                if not chain0.get("pro_sep"):
                    pro_separator = send_signal_separator(
                        CHAT_ID_EXECUTION or CHAT_ID_ADMIN)
                    if pro_separator:
                        chain0["pro_sep"] = int(pro_separator)
                        chain0["pro_sep_is_message"] = True
                        candidate.metadata["pro_separator_message_id"] = int(
                            pro_separator)
                        _setup_chain_set(candidate, chain0)
            except Exception:
                pass

        slot_mid = _pro_slot_post(candidate, _compact_alert_caption(candidate),
            chart=(None if alert_file_id else chart), file_id=alert_file_id,
            markup=markup, kind="compact", stage="alert",
            text_only=not bool(chart or alert_file_id))
        if slot_mid:
            candidate.metadata["alerts_short_message_id"] = int(slot_mid)
        chain = _setup_chain_get(candidate)
        if detail_mid:
            chain["edu"] = int(detail_mid)
        if slot_mid:
            chain["edu_short"] = int(slot_mid)
        _setup_chain_set(candidate, chain)
    except Exception as exc:  # pragma: no cover - chain must never kill alert
        print(f"setup chain education warning {candidate.signal_id}: {exc}")
    return bool(slot_mid and (detail_mid if detailed_alerts_enabled(candidate) else True))


_FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def _fa_num(value) -> str:
    return str(value).translate(_FA_DIGITS)


def _live_row32(candidate: SignalCandidate) -> str:
    """One live-price row, identical in every message family (his 10-20).

    An update or an alert that shows only the zone and the invalidation makes
    the reader hunt for the current price. The ticker call is fail-open: a
    dead probe says so instead of printing a stale number.
    """
    try:
        _lp = float(_live_price_for_message(candidate) or 0)
    except Exception:
        _lp = 0.0
    if _lp > 0:
        return f"📈 قیمت لحظه‌ای: <b>{_price(_lp)}</b>"
    return "📈 قیمت لحظه‌ای: <i>در دسترس نیست</i>"


def _setup_update_caption(candidate: SignalCandidate, note_fa: str = "",
                          state_fa: str = "🔄 <b>به‌روزرسانی رصد</b>",
                          upd_n: int = 0, has_chart: bool = True) -> str:
    """One-line-family live status of a chain. Viva 2026-09-12 (latest-update
    law): every state change is a NEW numbered post — header «🔄 آخرین آپدیت • آپدیت N»
    — so the newest message in the channel is always the newest update; the
    superseded one is deleted. In-place editing of old messages is dead."""
    code = _public_code(candidate)
    badge, _ = _setup_badge(candidate)
    dir_fa = "🧭 سناریوی خرید" if candidate.direction == "LONG" else "🧭 سناریوی فروش"
    advisory = _fa_advisory(str((candidate.metadata or {}).get("gemini_advisory") or "").strip()
                            or str(getattr(candidate, "ai_reason", "") or "").strip()) \
        or _ai_rich_note(candidate)
    confirm_tf = str((candidate.metadata or {}).get("confirm_tf") or "").upper()
    rows = []
    if upd_n:
        rows.append(f"🔁 <b>آخرین آپدیت • آپدیت {_fa_num(upd_n)}</b>")
    # Viva 09-23 («چون از هشدار اولیه ۶ ساعت گذشته اون چارت رو برای ۶ ساعت قبل
    # معرفی میکنه که این اشتباهه»): every update says EXPLICITLY that the
    # attached chart is LIVE up to the current candle — the «کندل مبدا» clock
    # below is the SIGNAL's origin, never the chart's age.
    try:
        # r30 (Viva 09-26): «به تایم ایران چرا UTC میزنی» — Iran is fixed
        # UTC+3:30, no DST; every user-facing clock is Tehran time.
        _now_clock = datetime.now(ZoneInfo("Asia/Tehran")).strftime("%H:%M")
    except Exception:
        _now_clock = ""
    rows += [
        f"🏷 <b>{_e(badge)}</b>",
        VIVA_SEP,
        state_fa,
        ((f"📊 چارت پیوست: <b>لایو</b> — تا کندلِ جاری {_e(_now_clock)} به وقتِ ایران"
          if _now_clock else "📊 چارت پیوست: <b>لایو</b>") if has_chart
         else "📄 بدون چارت — هشدارِ نهاییِ آماده‌سازی (لینکِ هشدار اولیه پایین)"),
        "⛔ تأیید ورود نیست",
        VIVA_SEP,
        f"🪙 <b>{_e(candidate.symbol)}</b>  •  {_e(candidate.style)}  •  {_e(str(candidate.trigger_timeframe or '').upper())}",
        f"📍 ناحیه: {_price(candidate.entry_zone_bottom)} تا {_price(candidate.entry_zone_top)} • ابطال: {_price(candidate.sl)}",
        # ── R99q32d (his 10-20: «قیمت لایو اون نماد اضافه بشن .. شبیه پیام‌های
        # ستاپ‌ها»): an update that only names a zone leaves the reader to
        # guess where price is NOW. Same wording as the setup cards.
        _live_row32(candidate),
        f"⭐ امتیاز فعلی: {int(candidate.score)}/10 • {dir_fa}",
    ]
    if note_fa:
        rows += [VIVA_SEP, _e(note_fa)]
    rows += [
        VIVA_SEP,
        "🧩 <b>تأییدهای کمکی</b>",
        f"• 🤖 <b>نظر AI:</b> {_e(advisory)}",
        _confirm_rule_fa(candidate).replace("⚖️ ", "• ⚖️ "),
    ]
    rows += _tech_aids_lines(candidate)
    rows += [
        VIVA_SEP,
        f"🆔 <code>{_e(code)}</code>",
    ]
    rows += _timing_lines(candidate)
    return "\n".join(rows)


def send_setup_update(candidate: SignalCandidate, chart_df=None,
                      note_fa: str = "", state_fa: str = "",
                      critical: bool = False) -> bool:
    """The single UPDATE message of a chain (alerts channel, reply-linked to the
    permanent detailed alert). Every newer update EDITS the same message; a
    chain never accumulates more than one — Viva's «آپدیت جدید با آپدیت قبلی
    جایگزین میشه» rule. Carries the live chart like every other message."""
    if not _publication_score_gate(candidate, "update"):
        return False
    # ── R99q21 ENGINE-BY-ENGINE LAW GATE (his 10-16: «انجین‌های ستاپ‌ها هم جدا
    # جدا تصحیح بکن») — enforced at the PUBLISH boundary: a setup may not go out
    # citing a pattern that is not drawn, nor stand on a breakout that is long
    # past («پترن‌ها هنوز هم گاهی گذشته مارکت هستند»). TECHCLASSIC must carry a
    # real pattern at all; the zone/candle engines (PINVAL · ALBROX · TLBREAK)
    # may trade without a pattern, but never on a past-market story.
    # (Enforced here, NOT inside the detectors: the engines must still be able
    # to measure/calibrate a candidate that never gets published.)
    try:
        from analysis.pattern_law import setup_gate as _sg21s
        _ok21s, _why21s = _sg21s(candidate.metadata or {},
                                 getattr(candidate, "setup_code", ""))
        try:
            (candidate.metadata or {})["law_gate"] = _why21s
        except Exception:
            pass
        if not _ok21s:
            print(f"R99q21 setup gate {getattr(candidate, 'setup_code', '?')}: "
                  f"{_why21s} — NOT published")
            return False
    except Exception as _e21s:
        print(f"setup gate warning: {_e21s}")
    target = CHAT_ID_EXECUTION or CHAT_ID_ADMIN
    edu_chat = CHAT_ID_EDUCATION or CHAT_ID_ADMIN
    chain = _setup_chain_get(candidate)
    detail_mid = int(chain.get("edu") or candidate.metadata.get("education_message_id") or 0)
    # ── r61.1 THE UPDATE FLOW LAW (Viva 09-30, verbatim): «وقتی یک سیگنالی
    # تایید میشه دیگه آپدیت احمقانه بعدیش چیه .. مگه نگفتی بستی؟؟» + «آپدیت
    # فقط یکبار بین هشدار ابتدایی و پیام کانفرمد بیشتر نباید بیاد اونهم فقط
    # یک موضوع و اون هم هشدار نهایی است بدون چارت» + «اگر یک پوزیشن ابطال
    # میشه نیاز به چارت لایو نداره». Updates are TEXT-ONLY (reply-linked to
    # the initial alert) and AFTER confirmation the chain never updates again
    # — the confirm message and the lifecycle receipts ARE the announcements.
    _st61 = str(getattr(candidate, "status", "") or "").upper()
    _md61 = candidate.metadata or {}
    if (getattr(candidate, "confirmed_at", "")
            or _st61 in ("CONFIRMED", "EXECUTED", "CLOSED")
            or _md61.get("confirmation_message_sent")):
        return False
    chart = None
    import time as _time
    import hashlib as _hash
    # Viva 2026-09-14 «هر روز یه روز بدتر — سی تا پیام مختصر همون دقیقه!»:
    # even a REAL change waits update_min_gap_seconds on this chain's slot.
    # Verdicts / cancellations / confirmations / ⚡live-break (❌⚪⛔✅⚡) are
    # single events and never wait.
    # N2/R-4 (audit 09-15): callers may force the bypass with critical=True —
    # ⚡live-break and MATERIAL absorb updates are «شکست واقعی ⇒ آپدیت فوری»
    # events; identical repeats are still swallowed by the content-hash below.
    _critical = critical or str(state_fa or "")[:2].lstrip("<b ").strip()[:1] in {"❌", "⚪", "⛔", "✅", "⚡"}
    if not _critical and _time.time() - float(chain.get("upd_ts") or 0) < max(
            120, int(getattr(SETTINGS, "update_min_gap_seconds", 300) or 300)):
        return False
    # Viva 2026-09-12: «توی ثانیه چه تغییری شده که آپدیت میده؟!» — an update
    # must carry NEWS; identical content repeats are swallowed before Telegram
    # ever sees them. Real changes (absorb note, verdict, closure) differ in
    # the signature and always pass.
    sig = _hash.md5("|".join([
        str(state_fa), str(note_fa), str(candidate.score),
        f"{candidate.entry_zone_bottom:.10g}", f"{candidate.entry_zone_top:.10g}",
        f"{candidate.sl:.10g}",
    ]).encode()).hexdigest()
    if chain.get("upd_sig") == sig:
        return False
    upd_n = int(chain.get("upd_n") or 0) + 1
    # r46/r61.1 law: at most ONE non-critical update between the initial alert
    # and the confirm («آپدیت فقط یکبار بین هشدار ابتدایی و پیام کانفرمد»).
    _is_terminal = str(state_fa or "")[:2].lstrip("<b ").strip()[:1] in {"❌", "⚪", "⛔"}
    if (upd_n > 1 or bool((candidate.metadata or {}).get("approaching_sent"))
            or bool(getattr(candidate, "approaching_sent", False))) and not _is_terminal:
        return False
    caption = _setup_update_caption(
        candidate, note_fa, state_fa or "🔄 <b>به‌روزرسانی رصد</b>", upd_n,
        has_chart=False)
    link = _telegram_message_link(edu_chat, detail_mid) if detail_mid and edu_chat else ""
    markup = ({"inline_keyboard": [[{"text": "📚 توضیحات کامل هشدار", "url": link}]]}
              if link else None)
    # Viva 2026-09-12 (latest-update law, EVERY setup): the update POSTS as the
    # newest message of the channel — reply-linked to the permanent detailed
    # alert wherever it lives (even 300 posts back) — numbered «آپدیت N», and the
    # message it supersedes is DELETED once the new one lands.
    # Viva 2026-09-13: numbered updates land in the MAIN channel as the
    # chain's live slot — post the new one first, delete the superseded
    # compact/update after; the 📚 button points at the permanent detailed
    # alert in the alerts channel. A fresh live chart rides along.
    # r57 (Viva: «آپدیتهای شکست و تایید به اولین هشدار ریپلای بشه، بعدی با
    # قبلی و همینجوری»): a SPOT chain has no main-channel anchors — it replies
    # to ITS OWN newest message (confirm → updates → updates), stored in kv.
    _spot_reply57 = 0
    if str((candidate.metadata or {}).get("market") or "").upper() == "SPOT":
        try:
            _sc57 = _spot_chain_get(_public_code(candidate))
            _spot_reply57 = int(_sc57.get("last") or _sc57.get("confirm")
                                or _sc57.get("alert") or 0)
        except Exception:
            _spot_reply57 = 0
    mid = _pro_slot_post(candidate, caption, chart=chart, markup=markup, kind="update",
                         reply_to=(_spot_reply57 or
                                   int(chain.get("anchor_pro") or chain.get("edu_short") or 0)) or None)
    if mid:
        chain = _setup_chain_get(candidate)
        chain["upd"] = int(mid)
        chain["upd_n"] = upd_n
        chain["upd_sig"] = sig
        chain["upd_ts"] = _time.time()
        _setup_chain_set(candidate, chain)
        if _spot_reply57:
            _sc57 = _spot_chain_get(_public_code(candidate))
            _sc57["last"] = int(mid)
            _spot_chain_set(_public_code(candidate), _sc57)
    return bool(mid)
def _approaching_ai_hint(candidate: SignalCandidate) -> str:
    md = candidate.metadata or {}
    if candidate.setup_code in ("TLBREAK", "TECHCLASSIC"):
        return "فقط بعد از Close معتبر پشت خط و حفظ بیس وارد شو؛ تعقیب قیمت ممنوع."
    if candidate.setup_code == "PINVAL":
        return "پین‌بار فقط location است؛ تأیید با شکست micro-structure تایم پایین معتبر می‌شود."
    if md.get("nearest_zones"):
        return "زون نزدیک را ببین؛ تأیید تایم پایین را به‌خاطر هیجان حرکت جا ننداز."
    return "تا کلوز تأییدی و حفظ ابطال، این فقط سناریوی تحت‌نظر است."


def _ai_watch_hint(candidate: SignalCandidate) -> str:
    """One concise, deterministic assistant note; never an entry command."""
    md = candidate.metadata or {}
    if candidate.setup_code in ("TLBREAK", "TECHCLASSIC"):
        return "فقط بعد از Close معتبر پشت خط و حفظ base؛ chase ممنوع."
    if candidate.setup_code == "PINVAL":
        return "پین‌بار فقط rejection است؛ ورود بعد از MSS/BOS تایم پایین."
    if md.get("structure_level"):
        return "تأیید فقط با شکست ساختار خرد پس از retest ناحیه معتبر است."
    return "سناریو زیر نظر است؛ تا کلوز تأییدی هیچ ورود اجرایی نداریم."


def _fa_advisory(text: str) -> str:
    """Viva 2026-09-14 «نظر AI چرا انگلیسی است»: the AI row is Persian prose.
    A raw Latin token (RR_DEGRADED and friends) or a <24-char stub is not an
    opinion — return empty so callers fall back to the composed note."""
    t = str(text or "").strip()
    if not t:
        return ""
    latin = sum(1 for ch in t if "a" <= ch.lower() <= "z")
    if len(t) < 24 or latin / max(len(t), 1) > 0.60:
        return ""
    return t


def _ai_rich_note(candidate: SignalCandidate) -> str:
    """2-4 sentence Persian read assembled from live state — the engine's own
    «analysis», never a boilerplate token. Deterministic per candle."""
    md = candidate.metadata or {}
    bits: List[str] = []
    try:
        from analysis.aids_bank import session_note
        sess = session_note(str(md.get("session") or ""))
        if sess:
            bits.append(sess)
    except Exception:
        pass
    bias = str(candidate.bias or "").upper()
    if bias in {"BULLISH", "BEARISH"}:
        agree = (bias == "BULLISH") == (str(candidate.direction).upper() == "LONG")
        bits.append(f"بایاس ساختاریِ تایم بالا {('صعودی 🟢' if bias == 'BULLISH' else 'نزولی 🔴')} است و سناریوی فعلی "
                    + ("در هم‌جهتِ آن نوشته شده — قانون جریان؛ فقط صبر برای تأیید."
                       if agree else "خلافِ آن است؛ بدون نشانهٔ قویِ بازگشت (MSS+کندلِ بازیگر) ورود ندارد."))
    else:
        bits.append("بایاس تایم بالا خنثی است؛ یعنی حقِ تعجیل به هیچ سمتی نداریم و ناحیه حرف اول را می‌زند.")
    # Viva 09-20 round 10: no R:R advice anywhere in the AI note — the path
    # (5-part, TF-banded) is the only target doctrine now.
    bits.append(_ai_watch_hint(candidate))
    return " ".join(bits)


def _approaching_caption(candidate: SignalCandidate, current_price: float,
                         distance_atr: float, stage: str = "watch_a") -> str:
    """One shared body with explicit, non-interchangeable Stage-A/B language."""
    why = candidate.strategy_fa
    badge, _ = _setup_badge(candidate)
    advisory = _fa_advisory(str((candidate.metadata or {}).get("gemini_advisory") or "").strip()
                           or str(getattr(candidate, "ai_reason", "") or "").strip())
    # Viva 2026-09-14 «نظر AI چرا اینقدر کوتاه و انگلیسی هست؟» — the AI row is
    # a full Persian read on every message; a Latin token never stands alone.
    ai_line = f"🤖 <b>نظر AI:</b> {_e(advisory or _ai_rich_note(candidate))}\n"
    # Viva 2026-09-11 (UNIUSDT نمونه): 🎯 = VIVA-CODE | setup , 🚨 = رویدادها + امتیاز
    name, _, event = str(why).partition("|")
    head = f"VIVA-{_e(public_setup_name(candidate.setup_code))}"
    if event.strip():
        target_line = (f"🎯 <b>{head}</b> | {_e(name.strip())}\n"
                       f"🚨{_e(event.strip())} | ⭐ {candidate.score}/10\n")
    else:
        target_line = f"🎯 <b>{head}</b> | {_e(why)} • ⭐ {candidate.score}/10\n"
    _ready = str(stage or "").strip().lower() in {"ready", "ready_b", "b", "stage_b"}
    _stage_title = ("🟠 <b>مرحله B | داخل ناحیه؛ آمادهٔ بررسی تأیید</b>"
                    if _ready else
                    "🟡 <b>مرحله A | رصد نزدیک‌شدن به ناحیه</b>")
    _stage_state = ("قیمت به ناحیهٔ ورود رسیده است؛ این پیام هنوز Confirmed و مجوز ورود نیست."
                    if _ready else
                    "قیمت به محدودهٔ رصد نزدیک شده است؛ هنوز داخل مرحلهٔ آمادهٔ تأیید نیست.")
    return (
        f"🏷 <b>{_e(badge)}</b>\n{VIVA_SEP}\n"
        f"{_stage_title}\n"
        f"ℹ️ {_stage_state}\n\n"
        f"🪙 <b>{_e(candidate.symbol)}</b> • {_e(candidate.style)} • "
        f"{_e(candidate.direction)}\n{VIVA_SEP}\n"
        f"🔎 در آستانه تأیید — {_e(name.strip() or head)}\n"
        f"📍 ناحیه: {_price(candidate.entry_zone_bottom)} تا "
        f"{_price(candidate.entry_zone_top)} • ابطال: {_price(candidate.sl)}\n"
        f"{VIVA_SEP}\n"
        f"🎯 جهت محتمل پس از تأیید معتبر: "
        f"{'نزولی (SHORT)' if candidate.direction == 'SHORT' else 'صعودی (LONG)'}\n"
        f"📏 {'فاصلهٔ زنده تا ناحیه: %.2f ATR' % distance_atr if distance_atr > 0 else 'قیمت همین حالا داخل ناحیهٔ بررسی است'}\n"
        f"{VIVA_SEP}\n"
        f"⚖️ {event.strip() or 'شرایط در آستانهٔ کامل‌شدن'}\n"
        f"🌀 {_e(advisory or 'شرط خاص اضافه‌ای ثبت نشده.')}\n"
        f"{VIVA_SEP}\n"
        f"سیگنال واقعی فقط با Close معتبرِ شکست (یا تأیید هوشمندِ توهم) — پولبک/BOS فقط نقشهٔ ورود پوزیشن بعدی "
        f"صادر می‌شود.\n"
        f"{VIVA_SEP}\n"
        f"🆔 <code>{_e(_public_code(candidate))}</code>"
    )


def send_approaching(candidate: SignalCandidate, current_price: float, distance_atr: float) -> bool:
    """Legacy Stage-A publisher; targeted futures stop before fetch/render."""
    if not stage_a_enabled(candidate):
        return False
    if not _publication_score_gate(candidate, "approach"):
        return False
    target = CHAT_ID_EXECUTION or CHAT_ID_ADMIN
    caption = _approaching_caption(candidate, current_price, distance_atr)
    chain = _setup_chain_get(candidate)
    source_mid = (candidate.metadata.get("education_chart_message_id")
                  or candidate.metadata.get("education_message_id")
                  or chain.get("edu") or 0)
    source_link = (_telegram_message_link(CHAT_ID_EDUCATION or CHAT_ID_ADMIN,
                                          int(source_mid)) if source_mid else "")
    markup = ({"inline_keyboard": [[{"text": "📚 تحلیل و چارت هشدار اولیه",
                                      "url": source_link}]]}
              if source_link else None)
    parent = (int(chain.get("slot") or 0)
              or int(chain.get("anchor_pro") or chain.get("edu_short") or 0)) or None

    file_id = _stage_file_id(candidate.signal_id, "approach")
    chart = None
    if not file_id:
        try:
            from data.fetcher import get_klines
            frame = get_klines(candidate.symbol, candidate.trigger_timeframe,
                               _chart_fetch_size(candidate.trigger_timeframe),
                               closed_only=False, use_cache=False)
        except Exception as exc:
            print(f"Approach tape unavailable {candidate.signal_id}: {exc}")
            frame = None
        if frame is not None and not getattr(frame, "empty", True):
            chart, file_id = _stage_chart(candidate, "approach", frame,
                                          confirmed=False)
    if not chart and not file_id:
        print(f"Approach publication blocked {candidate.signal_id}: required chart missing")
        return False

    label = _chart_label(symbol=candidate.symbol, code=_public_code(candidate),
                         title_fa="مرحله A · رصد نزدیک‌شدن")
    photo_mid, mid = _post_stage_chart_then_text(
        candidate, "approach", "execution", chart, caption, target,
        reply_to=parent, reply_markup=markup, label=label, file_id=file_id)
    if not mid:
        return False
    file_id = file_id or _stage_file_id(candidate.signal_id, "approach")
    chain = _setup_chain_get(candidate)
    chain["approach"] = int(mid)
    chain["approach_photo"] = int(photo_mid or 0)
    _setup_chain_set(candidate, chain)
    _store_alert_message_id(candidate, "approaching_message_id", mid)

    if journal_enabled(candidate) and CHAT_ID_VIVA_SIGNALS:
        anchor = (int(chain.get("anchor_pro") or 0)
                  or int(chain.get("slot") or 0)
                  or int(chain.get("edu_short") or 0))
        link = (_telegram_message_link(CHAT_ID_EXECUTION or CHAT_ID_ADMIN, anchor)
                if anchor else "")
        mirror_mid = _sig_mirror(
            _public_code(candidate), "watch_a", caption,
            None if file_id else chart, link=link,
            link_text="🔗 پیام مختصر در کانال اصلی", file_id=file_id,
            signal_id=candidate.signal_id, stage="approach", subject=candidate)
        if not mirror_mid:
            return False
    return True

def _exact_event_message_id(signal_id: str, event_key: str, fallback: int = 0) -> int:
    """Resolve one immutable Telegram receipt, never by symbol/timeframe/code."""
    try:
        from database.repository_v7 import get_telegram_event_message_id
        message_id = get_telegram_event_message_id(str(signal_id), str(event_key))
        if message_id:
            return int(message_id)
    except Exception as exc:
        print(f"Telegram receipt lookup warning {signal_id}/{event_key}: {exc}")
    return int(fallback or 0)


_TF_CHANNEL_BUCKETS = (
    ("15M_1H", {"15m", "30m", "1h"}, CHAT_ID_SWING_SHORT),
    # round 16: his spot triggers 8h/12h live with the mid family
    ("2H_4H", {"2h", "4h", "8h", "12h"}, CHAT_ID_SWING_MID),
    ("1D", {"1d", "3d", "1w"}, CHAT_ID_SWING_LONG),
)


def tf_channel_bucket(trigger_tf: str) -> str:
    """Which of the three swing families a trigger timeframe belongs to."""
    tf = str(trigger_tf or "").strip().lower()
    for name, tfs, _chat in _TF_CHANNEL_BUCKETS:
        if tf in tfs:
            return name
    return ""


def tf_channel_id(trigger_tf: str) -> str:
    tf = str(trigger_tf or "").strip().lower()
    for _name, tfs, chat in _TF_CHANNEL_BUCKETS:
        if tf in tfs:
            return chat or ""
    return ""


def _tf_channel_text(candidate: SignalCandidate, result_line: str) -> str:
    """Self-contained confirmed message: no reply chain, no update history —
    Viva intends to purge these channels periodically, so every message must
    stand alone and carry its own latest-result link."""
    md = candidate.metadata or {}
    # R99q32c RTL: one digit table for the whole card (see the block below).
    _FA_D = str.maketrans("0123456789.", "۰۱۲۳۴۵۶۷۸۹.")
    ladder = md.get("target_ladder") or {}
    if not ladder.get("targets"):
        try:
            ladder = build_ladder(candidate.planned_entry, candidate.sl,
                                  candidate.direction, getattr(candidate, "market", {}) or {},
                                  candidate.tp2,
                                  trigger_tf=str(candidate.trigger_timeframe or "15m"))
        except Exception:
            ladder = {"targets": [candidate.tp1, candidate.tp2],
                      "weights": list(EXIT_WEIGHTS)}
    # r61.3-R62 (Viva 10-01: «اهداف ۴ و ۵ رو از همه پیامها حذف بکن چون تا
    # تی پی ۳ داریم»): the doctrine ladder is THREE targets — anything past
    # TP3 (stale extra levels, ℹ️ rows, wrong exit shares) never prints.
    targets = list(ladder.get("targets") or [candidate.tp1, candidate.tp2])[:3]
    weights = list(ladder.get("weights") or EXIT_WEIGHTS)[:3]
    if len(weights) < len(targets):
        weights = (weights + list(EXIT_WEIGHTS))[:len(targets)]
    direction = str(candidate.direction or "").upper()
    arrow = "🟢 LONG" if direction == "LONG" else "🔴 SHORT"
    stops = md.get("stop_clamped") or md.get("stop_reanchored")
    # ── Viva 09-22: the SPOT signature in the message («لیبل VIVA-SPOT-MON در
    # پیام‌های اسپات فراموش نشه») + the written invalidation numbers
    # («عدد ضرر و ابطال پوزیشن نوشتاری با پیام بیاد»)
    _is_spot = str(md.get("market") or "").upper() == "SPOT"
    # R99q32c: the chip opens with a Persian word — a Latin-led first token is
    # exactly what flips the line inside an RTL paragraph.
    _spot_tag = "🪙 روی اسپات · <b>VIVA-SPOT-MON</b>\n" if _is_spot else ""
    try:
        _kill_pct = abs(float(candidate.planned_entry) - float(candidate.sl)) \
            / max(abs(float(candidate.planned_entry)), 1e-12) * 100.0
    except Exception:
        _kill_pct = 0.0
    _spot_kill = (f"\n🧯 ابطال پوزیشن: <b>{_price(candidate.sl)}</b> "
                  f"(حداکثر ضرر ≈ {_kill_pct:.1f}٪ · سقف اسپات ۱۰٪)"
                  if _is_spot else "")
    _tf_fa32 = {"15m": "۱۵ دقیقه", "30m": "۳۰ دقیقه", "1h": "۱ ساعته",
                "2h": "۲ ساعته", "4h": "۴ ساعته", "8h": "۸ ساعته",
                "12h": "۱۲ ساعته", "1d": "روزانه", "3d": "۳ روزه",
                "1w": "هفتگی"}.get(str(candidate.trigger_timeframe or "").lower(),
                                   str(candidate.trigger_timeframe or ""))
    _dir_fa32 = "صعودی" if str(direction) == "LONG" else "نزولی"
    _code_placeholder = "__VIVA_PUBLIC_CODE__"
    head = (f"✅ <b>سیگنال تأییدشده</b>   🆔 <code>{_code_placeholder}</code>\n\n"
            f"{_spot_tag}"
            f"🏦 نماد <b>{_e(candidate.symbol)}</b> • تایم {_e(_tf_fa32)} • "
            f"{_e(str(candidate.style or ''))} • {arrow.replace('LONG', _dir_fa32).replace('SHORT', _dir_fa32)}\n"
            f"🏷 ستاپ <b>{_e(_setup_display(candidate.setup_code))}</b>   ⭐ {candidate.score}/10\n\n"
            f"🔰 ورود: <b>{_price(candidate.planned_entry)}</b>\n"
            f"⛔️ استاپ: <b>{_price(candidate.sl)}</b>{_spot_kill}"
            + ("\n<i>استاپ روی سقفِ همین تایم‌فریم تنظیم شده است.</i>" if stops else "")
            + "\n\n🎯 <b>اهداف</b>\n").translate(_FA_D)
    # Restore the machine identifier *after* the Persian number pass.  Every
    # six-digit Spot id therefore remains ASCII even inside an RTL card.
    head = head.replace(_code_placeholder, _e(_public_code(candidate)))
    rows = []
    # R99q32c: «• TP1: <b>…</b> · 2.37٪ …» opened with Latin and closed with
    # «٪» — the exact bidi sandwich he photographed. The row now opens with a
    # Persian word and every number is a Persian digit.
    for i, tgt in enumerate(targets, start=1):
        try:
            dist = abs(float(tgt) - float(candidate.planned_entry)) / max(abs(float(candidate.planned_entry)), 1e-12) * 100.0
        except Exception:
            dist = 0.0
        w = weights[i - 1] if i - 1 < len(weights) else 0
        tag = "اطلاعاتی" if i >= 4 else f"{w:.0f}٪".translate(_FA_D)
        rows.append(f"• هدف {str(i).translate(_FA_D)}: <b>{_price(tgt)}</b> · "
                    f"{dist:.2f}٪ فاصله · {tag}".translate(_FA_D))
    # r35 (Viva 09-26): the on-chain REFERENCE block on spot cards — the
    # free witness engine (CoinGecko + Fear&Greed + DefiLlama) was already
    # built and running fail-open; the card now SHOWS it, 4 lines max,
    # house separators + emojis, never a gate.
    _onchain35 = ""
    if _is_spot:
        try:
            from analysis.onchain_free import market_snapshot, symbol_stats
            _lines35 = []
            # r57 (Viva: «در اسپات هم تحلیل مولتی تایم فریم فعاله؟ اگر نیست
            # باید بشه»): the 4h/1d structure verdict rides the spot card.
            _mtf35 = [str(x) for x in ((candidate.metadata or {}).get("mtf_fa") or [])]
            if _mtf35:
                _onchain35 = ("\n━━━━━━━━━━━━━━\n🧭 <b>مولتی‌تایم‌فریم</b> — زمینهٔ ساختاری\n"
                              + "\n".join(f"• {x}" for x in _mtf35[:2]) + "\n")
            _snap35 = market_snapshot() or {}
            _dex35 = _snap35.get("dex") or {}
            # ── R99q32c RTL LAW (his 10-20: «آخر پیام اول جمله‌ها کلمات یا حروف
            # انگلیسی یا اعداد و نمادها میاد که باعث میشه به هم بریزه … اگر
            # اول همه خط‌ها کلمه فارسی باشه درست میشه»). Three rules:
            #   1. every line OPENS with a Persian word (never Latin/+/digit),
            #   2. numbers are PERSIAN digits (they behave inside RTL runs),
            #   3. no Latin units and no «+» sign at a line's tail — the sign
            #      is spoken as «افزایش/کاهش» instead of a bidi-flipping glyph.
            def _fa_n(v, nd=0) -> str:
                try:
                    t = f"{float(v):.{nd}f}" if nd else f"{int(round(float(v)))}"
                except Exception:
                    return str(v)
                return t.translate(str.maketrans("0123456789.", "۰۱۲۳۴۵۶۷۸۹."))

            def _fa_dir_word(v) -> str:
                try:
                    _f = float(v)
                except Exception:
                    return ""
                return "افزایش" if _f >= 0 else "کاهش"

            if _dex35.get("change_1d_pct") is not None:
                _d35 = _dex35["change_1d_pct"]
                _lines35.append(f"🌊 موج DEX بازار در ۲۴ ساعت: {_fa_dir_word(_d35)} "
                                f"{_fa_n(abs(float(_d35)), 1)} درصد")
            _fng35 = _snap35.get("fear_greed") or {}
            if _fng35.get("value"):
                # r57: fully Persian — «شاخص ترس و طمع: ۷۴ (طمع)» never "(Greed)"
                _lbl35 = f" ({_fng35.get('label_fa') or _fng35.get('label') or ''})" \
                    if (_fng35.get("label_fa") or _fng35.get("label")) else ""
                _lines35.append(f"🧭 شاخص ترس و طمع: {_fa_n(_fng35['value'])}{_lbl35}")
            _st35 = (symbol_stats([str(candidate.symbol)]) or {}).get(
                str(candidate.symbol).upper()) or {}
            if _st35:
                _chg35 = _st35.get("change_24h_pct")
                _bits35 = [f"گردش روزانه {_fa_n(_st35.get('volume_24h', 0)/1e6)} میلیون دلار"]
                if _st35.get("market_cap"):
                    _bits35.append(f"ارزش بازار {_fa_n(_st35['market_cap']/1e9, 1)} میلیارد دلار")
                if _chg35 is not None:
                    _bits35.append(f"تغییر روزانه {_fa_dir_word(_chg35)} "
                                   f"{_fa_n(abs(float(_chg35)), 1)} درصد")
                # the line OPENS with a Persian word: «آمار» comes first, the
                # ticker rides inside the sentence, never at its head.
                _lines35.append("📊 آمار " + str(candidate.symbol) + " — " + " · ".join(_bits35))
            if _lines35:
                # r57: MTF block (may already sit in _onchain35) + onchain block
                _onchain35 = (_onchain35
                              + "\n━━━━━━━━━━━━━━\n📡 <b>رفرنس آنچین</b> — فقط زمینه، هرگز شرطِ سیگنال نیست\n"
                              + "\n".join(f"• {x}" for x in _lines35[:4]) + "\n\n")
        except Exception:
            _onchain35 = ""
    card = (head + "\n".join(rows) + "\n\n" + result_line + _onchain35
            + "\n📌 <b>VIVAMON-Labs-Pro</b>")
    # Owner correction 2026-10-19: every number in the setup-specific
    # confirmed channels is ASCII/English again.  Keep Persian prose and RTL
    # ordering, but normalize timeframe, score, entry, stop, TP, percentages,
    # on-chain figures and the immutable public id at the final boundary.
    return _ascii_digits(card)


def _spot_event_candidate(event: dict):
    """r58 (Viva: «آپدیتهایی که در اسپوت میاد هم با چارت زنده و لایو بیاد») —
    a minimal SPOT candidate anchored on the event's own close; render_kit
    re-detects the CURRENT structure on the fresh tape, so the chart behind
    an update is always LIVE (not a stale screenshot). Spot renders carry no
    trade tools (r37) — clean tape + the live lines/box only."""
    from analysis.models import SignalCandidate
    close = float(event.get("close") or 0.0) or 1.0
    tf = str(event.get("tf") or "4h")
    ev_kind = str(event.get("kind") or "")
    return SignalCandidate(
        signal_id=f"spot-update-{event.get('symbol') or 'X'}-{tf}",
        symbol=str(event.get("symbol") or ""), style="SWING",
        setup_code="SPOTUPDATE", setup_name="SPOT UPDATE",
        strategy_fa="رویداد مهم اسپوت", direction="LONG", score=9,
        status="CONFIRMED",
        entry_zone_bottom=close * 0.995, entry_zone_top=close * 1.005,
        planned_entry=close, sl=close * 0.92, tp1=close * 1.12,
        tp2=close * 1.20, rr_tp1=1.5, rr_tp2=2.5, bias="LONG",
        trigger_timeframe=tf,
        metadata={"market": "SPOT", "is_spot": True,
                  "pattern_type": f"UPDATE_{ev_kind}".upper(),
                  "update_event": True})


def send_spot_hit(pos: dict, hit: dict, chart: Optional[bytes] = None,
                  slot: str = "", path_pct: float = 0.0,
                  file_id: str = "", chain_claim: Optional[dict] = None) -> int:
    """Publish one text-only Spot target under the geometry's immutable chart.

    Hit 1 replies to the preceding lifecycle text, hit 2 to hit 1, and hit 3
    to hit 2. The original chart message is reused as the visual receipt;
    confirmation/current-head are deliberately never fallback parents.
    """
    chat = str(CHAT_ID_SPOT or "")
    if not chat:
        return 0
    from analysis.spot_engine import (
        spot_chain_claim_stage, spot_chain_commit_stage, spot_hit_candidate,
    )
    candidate = spot_hit_candidate(pos)
    kind = str(hit.get("kind") or "tp1").lower()
    if not _publication_score_gate(candidate, kind):
        return 0
    try:
        index = max(1, min(3, int(hit.get("index") or kind[-1:] or 1)))
    except Exception:
        index = 1
    stage = f"h{index}"
    sym = str(pos.get("symbol") or "").upper()
    tf = str(pos.get("tf") or "").upper()
    lane = "LIVE"
    geometry = str(pos.get("spot_pattern_id") or "").strip().lower()
    code = _ascii_digits(pos.get("code") or "")
    claim = dict(chain_claim or {})
    if str(claim.get("stage") or "") != stage:
        claim = spot_chain_claim_stage(
            sym, tf, lane, geometry, stage, public_code=code,
            event_at=(hit.get("detected_at") or hit.get("at")),
            independent_geometry=True)
    if claim.get("committed"):
        return int(claim.get("message_id") or 0)
    if not claim.get("acquired"):
        print(f"SPOT hit claim blocked {code}/{stage}: {claim.get('reason')}")
        return 0
    if (not chart and not file_id
            and claim.get("chart_required") is not False):
        return 0
    code = _ascii_digits(claim.get("code") or code)
    if not code:
        return 0
    candidate.signal_id = code
    candidate.metadata = dict(candidate.metadata or {})
    candidate.metadata["public_code"] = code
    candidate.metadata["spot_domino_stage"] = stage

    level = float(hit.get("level") or 0.0)
    price = float(hit.get("price") or 0.0)
    entry = float(pos.get("entry") or 0.0)
    gain = float(hit.get("gain_pct") or 0.0)
    weights = list(pos.get("weights") or EXIT_WEIGHTS)
    exit_weight = float(weights[index - 1] if len(weights) >= index
                        else EXIT_WEIGHTS[index - 1])
    fa = {1: "هدف اول", 2: "هدف دوم", 3: "هدف سوم"}[index]
    number = int((claim.get("meta") or {}).get("n") or 0) + 1
    text = "\n".join([
        _SPOT_DIV73,
        "🪙 <b>VIVA-SPOT-MON</b>",
        f"🎯 <b>هیت {fa}</b> <code>#{number}</code>",
        f"<code>{_e(sym)}/USDT · {_e(tf)} · اسپات</code>", "",
        f"سطح هدف: <code>{_price(level)}</code> · قیمت لایو: <code>{_price(price)}</code>",
        f"خروج این پله: <b>{exit_weight:.0f}٪</b> · قرارداد کل: <code>60/20/20</code>",
        (f"سود از ورود <code>{_price(entry)}</code> ≈ <b>{gain:.2f}٪</b>"
         + (f" · مسیر پیموده‌شده {path_pct:.0f}٪" if path_pct else "")),
        "", "━━━━━━━━━━━━━━━━━━", f"🆔 <code>{_e(code)}</code>",
    ])
    try:
        if claim.get("chart_required") is False:
            photo_mid = int(claim.get("reuse_photo_mid") or 0)
            text_mid = int(_post_stage_text_only(
                code, kind, "spot", text, chat,
                reply_to=(int(claim.get("reply_to") or 0)
                          or int(claim.get("reuse_text_mid") or 0)
                          or None)) or 0)
        else:
            photo_mid, text_mid = _post_stage_chart_then_text(
                code, kind, "spot", chart, text, chat,
                reply_to=int(claim.get("reply_to") or 0) or None,
                label=_chart_label(symbol=sym, code=code, title_fa=f"هیت {fa}"),
                file_id=file_id, spot_domino=True)
            photo_mid, text_mid = int(photo_mid or 0), int(text_mid or 0)
        if not photo_mid or not text_mid:
            return 0
        committed = spot_chain_commit_stage(
            sym, tf, lane, geometry, stage, code,
            token=str(claim.get("token") or ""),
            photo_mid=photo_mid, text_mid=text_mid)
        return text_mid if committed else 0
    except Exception as exc:
        print(f"spot hit send error {sym}: {exc}")
        return 0

def send_spot_event(event: dict, chart: Optional[bytes] = None) -> bool:
    """Route a relevant Spot event into its geometry's main chart domino.

    The retired ``spot_event_chain`` namespace detached touch/break text from
    the real alert and confirmation.  Only lifecycle events are accepted here,
    and a chart is mandatory; volume/displacement chatter remains suppressed.
    """
    if not chart:
        return False
    kind = str(event.get("stage") or event.get("kind") or "").upper()
    aliases = {
        "TOUCH_HIGH": "TOUCH", "TOUCH_LOW": "TOUCH", "TOUCH": "TOUCH",
        "NEAR_BREAK": "NEAR_BREAK", "BREAK_UP": "BREAK_UP",
        "BREAK_DOWN": "BREAK_DOWN",
    }
    stage = aliases.get(kind)
    if not stage:
        return False
    item = dict(event or {})
    item.update({
        "stage": stage,
        "symbol": str(event.get("symbol") or "").upper(),
        "tf": str(event.get("tf") or "").lower(),
        "pattern": str(event.get("pattern") or "EDGE"),
        "pattern_fa": str(event.get("pattern_fa") or "لبهٔ ساختاری"),
        "rule_fa": str(event.get("rule_fa") or event.get("text_fa") or ""),
        "distance_pct": float(event.get("distance_pct") or 0.0),
        "spot_pattern_id": str(event.get("spot_pattern_id")
                               or event.get("geometry_id") or ""),
        "_event_source": str(event.get("_event_source") or "live"),
    })
    return bool(send_spot_alert(item, chart))


_SPOT_ALERT_TITLE = {
    "INSIDE": "🧭 داخل الگوی محلی معتبر",
    "INITIAL": "🧭 داخل الگوی محلی معتبر",
    "TOUCH": "🖐 اولین برخورد به الگو",
    "NEAR_BREAK": "⏳ در حال شکست / نزدیک ضلع",
    # R99q22 (his conditions 3/4): price is back at the broken edge — the
    # break-even pullback he described («پولبک زده به نزدیکی محل شکست»).
    "RETEST": "🔁 ریتست لبهٔ شکسته (پولبک به بریک‌ایون)",
    "BREAK_UP": "✅ شکست کامل و کلوز بالای الگو",
    "BREAK_DOWN": "💥 شکست کامل و کلوز زیر الگو",
}


_SPOT_DIV73 = "💲✳️✳️✳️✳️✳️✳️✳️💲"


def _spot_ladder_chain_key(sym: str, tf: str, pattern: str = "",
                           lane: str = "LIVE") -> str:
    """10-11 spam surgery (his «هر تایم تریگر اجازه صدور یک پوزیشن»): THE
    journey is per (symbol, trigger-TF) — pattern/kind flip-flops
    (TRIANGLE→CHANNEL→RANGE→EDGE…) used to mint FRESH s1/s2 slots per name
    and the 2000/day flood survived the 10-12 journey law. `pattern` stays
    in the signature (every caller passes it) but no longer splits the
    journey key. Its stored geometry fingerprint is the second lock: a true
    geometry replacement clears every reply target before a new code is born.
    Ladder sender, chain law and ticker gate still share this one builder, so
    all three always address the same current journey."""
    _ = pattern  # kept for caller compatibility; the journey is TF-wide
    return (f"spot_chain|{str(sym or '')}|{str(tf or '').upper()}"
            + ("|MACRO" if str(lane or "").upper() == "MACRO" else ""))


def send_spot_alert(item: dict, chart: Optional[bytes] = None, *,
                    file_id: str = "", signal_id: str = "",
                    artifact_stage: str = "") -> int:
    """Publish one charted strongest-only Spot stage.

    The caller may reserve a stage before rendering; a stronger concurrent
    stage supersedes weaker unsent claims.  The chart replies to the strongest
    real earlier receipt when one exists, and its explanation replies to it.
    """
    if ((item or {}).get("spot_macro")
            or str((item or {}).get("spot_lane") or "").upper() == "MACRO"):
        print("SPOT MACRO publication suppressed: lane retired")
        return 0
    chat = str(CHAT_ID_SPOT or "")
    _claim_hint = dict((item or {}).get("_domino_claim") or {})
    _text_only_progression = bool(
        _claim_hint and _claim_hint.get("chart_required") is False
        and int(_claim_hint.get("reuse_photo_mid") or 0) > 0)
    if not chat or (not chart and not file_id and not _text_only_progression):
        return False
    from analysis.spot_engine import (
        build_spot_alert_candidate, spot_chain_claim_is_active,
        spot_chain_claim_stage, spot_chain_commit_stage, spot_domino_stage,
    )
    alert_candidate = build_spot_alert_candidate(item)
    if not _publication_score_gate(alert_candidate, "spot_watch"):
        return False

    raw_stage = str(item.get("stage") or "INITIAL").upper()
    side = str(item.get("side") or "HIGH").upper()
    sym = str(item.get("symbol") or "").upper()
    tf = str(item.get("tf") or "").upper()
    lane = ("MACRO" if item.get("spot_macro")
            or str(item.get("spot_lane") or "").upper() == "MACRO"
            else "LIVE")
    domino_stage = str(item.get("_domino_stage")
                       or spot_domino_stage(item)).lower()
    # Semantic stage owns the public wording.  In particular, a ticker
    # BREAK_UP/BREAK_DOWN is still only ``break_watch`` until a candle closes.
    if domino_stage == "initial":
        raw_stage = "INSIDE"
    elif domino_stage == "touch":
        raw_stage = "TOUCH"
    elif domino_stage == "break_watch" and raw_stage != "RETEST":
        raw_stage = "NEAR_BREAK"
    elif domino_stage == "break_close" and raw_stage not in {"BREAK_UP", "BREAK_DOWN"}:
        raw_stage = "BREAK_UP"
    geometry = str(item.get("spot_pattern_id") or "").strip().lower()
    if not geometry and (item.get("pattern_commands") or []):
        try:
            from analysis.spot_engine import spot_pattern_fingerprint
            geometry = spot_pattern_fingerprint((item.get("pattern_commands") or [{}])[0])
        except Exception:
            geometry = ""

    claim = dict(item.get("_domino_claim") or {})
    if (str(claim.get("stage") or "") != domino_stage
            or str(claim.get("geometry_id") or "").lower() not in {"", geometry}):
        claim = {}
    if not claim:
        claim = spot_chain_claim_stage(
            sym, tf, lane, geometry, domino_stage,
            public_code=str(signal_id or item.get("chain_code") or ""),
            event_at=(item.get("detected_at") or item.get("bar_ts")),
            independent_geometry=True)
    if claim.get("committed"):
        return int(claim.get("message_id") or 0)
    if not claim.get("acquired"):
        print(f"SPOT domino claim blocked {sym}|{tf}|{domino_stage}: "
              f"{claim.get('reason')}")
        return 0

    code = _ascii_digits(claim.get("code") or signal_id or item.get("chain_code") or "")
    if not code:
        return 0
    signal_id = code
    item["chain_code"] = code
    item["_domino_stage"] = domino_stage
    alert_candidate.signal_id = code
    alert_candidate.metadata = dict(alert_candidate.metadata or {})
    alert_candidate.metadata["public_code"] = code
    alert_candidate.metadata["spot_domino_stage"] = domino_stage

    # A confirmation closes the public journey.  Recheck immediately before
    # Telegram so a stale warning cannot race a committed confirmation.
    try:
        from analysis.spot_terminal import current_chain_is_terminal
        if current_chain_is_terminal(sym, tf, code):
            print(f"SPOT terminal suppress {sym}|{tf}|{code} at send")
            return 0
    except Exception as exc:
        print(f"spot terminal pre-send check degraded {sym}|{tf}: {exc}")

    # A stronger stage may have arrived while this worker rendered the chart.
    # Re-read the atomic token immediately before Telegram; superseded initial
    # or touch workers must die silently instead of leaking duplicate alerts.
    if not spot_chain_claim_is_active(
            sym, tf, lane, geometry, domino_stage,
            str(claim.get("token") or "")):
        print(f"SPOT strongest-only suppress {sym}|{tf}|{domino_stage}")
        return 0

    try:
        dist = abs(float(item.get("distance_pct") or 0.0))
    except Exception:
        dist = 0.0
    try:
        vr = float(item.get("vol_ratio") or 0.0)
    except Exception:
        vr = 0.0
    fa = str(item.get("pattern_fa") or "")
    if raw_stage in {"INSIDE", "INITIAL"}:
        analysis_line = (
            f"هندسهٔ محلی معتبر هنوز داخل مرزهای الگوست؛ ضلع "
            f"{'بالا' if side == 'HIGH' else 'پایین'} نزدیک‌تر است (≈ {dist:.2f}٪). "
            "این وضعیت سیگنال ورود نیست و همین هندسه فقط یک تصویر عمومی دارد.")
    elif raw_stage == "NEAR_BREAK":
        analysis_line = (
            f"قیمت در فاز فشار/شکستِ ضلع {'بالا' if side == 'HIGH' else 'پایین'} "
            f"است (≈ {dist:.2f}٪)؛ کلوز معتبر در پیام مستقل بعدی ثبت می‌شود.")
    elif raw_stage in {"BREAK_UP", "BREAK_DOWN"}:
        direction = "بالای" if raw_stage == "BREAK_UP" else "زیر"
        analysis_line = (
            f"شکست کامل با کلوز معتبر {direction} ضلع الگو ثبت شد؛ این مرحله "
            "از هشدارِ درحال‌شکست جداست و والدِ مستقیم تأیید خواهد بود.")
    elif raw_stage == "RETEST":
        analysis_line = "قیمت به لبهٔ شکسته برگشته و ریتست ساختاری ثبت شده است."
    else:
        analysis_line = (
            f"برخورد به ضلع {'بالا' if side == 'HIGH' else 'پایین'} الگو "
            f"(≈ {dist:.2f}٪) ثبت شد؛ فقط همین قوی‌ترین مرحلهٔ فعلی منتشر می‌شود.")

    number = int((claim.get("meta") or {}).get("n") or 0) + 1
    lines = [
        _SPOT_DIV73,
        "🪙 <b>VIVA-SPOT-MON</b>",
        f"<b>{_e(_SPOT_ALERT_TITLE.get(raw_stage, '🪙 هشدار اسپات'))}</b> "
        f"<code>#{number}</code>",
        f"<code>{_e(sym)}/USDT · {_e(tf)} · {_e(fa)}</code>",
        "", _e(analysis_line),
    ]
    if vr >= 1.2:
        lines.append(f"📊 حجم کندل ≈ {vr:.1f}× میانگین ۲۰کندله.")
    elif 0 < vr < 0.8:
        lines.append(f"📉 حجم کندل ≈ {vr:.1f}× میانگین ۲۰کندله؛ شکست کم‌حجم ضعیف‌تر است.")
    rule = str(item.get("rule_fa") or "").strip()
    if rule:
        lines += ["", f"📘 {_e(rule)}"]
    lines += [
        "", "⚠️ هشدار تحلیلی اسپات — تأیید معامله فقط با کلوز معتبر صعودی است.",
        "📌 <b>VIVAMON-Labs-Pro</b>", "", "━━━━━━━━━━━━━━━━━━",
        f"🆔 <code>{_e(code)}</code>",
    ]
    text = "\n".join(lines)
    stage_artifact = str(artifact_stage or f"spot_{domino_stage}")
    try:
        if claim.get("chart_required") is False:
            photo_mid = int(claim.get("reuse_photo_mid") or 0)
            text_mid = int(_post_stage_text_only(
                signal_id, stage_artifact, "spot", text, chat,
                reply_to=(int(claim.get("reply_to") or 0)
                          or int(claim.get("reuse_text_mid") or 0)
                          or None)) or 0)
        else:
            photo_mid, text_mid = _post_stage_chart_then_text(
                signal_id, stage_artifact, "spot", chart, text, chat,
                reply_to=int(claim.get("reply_to") or 0) or None,
                label=_chart_label(
                    symbol=sym, code=code,
                    title_fa=_SPOT_ALERT_TITLE.get(raw_stage, "هشدار اسپات")),
                file_id=file_id, spot_domino=True)
            photo_mid, text_mid = int(photo_mid or 0), int(text_mid or 0)
        if not photo_mid or not text_mid:
            return 0
        committed = spot_chain_commit_stage(
            sym, tf, lane, geometry, domino_stage, code,
            token=str(claim.get("token") or ""),
            photo_mid=photo_mid, text_mid=text_mid)
        if not committed:
            print(f"SPOT domino ledger commit failed {code}/{domino_stage}")
            return 0
        try:
            from database.bot_kv import set_json
            set_json(_spot_alert_mid_key(
                sym, tf, str(item.get("pattern") or ""), geometry, lane),
                {"mid": text_mid, "at": time.time(), "geometry_id": geometry,
                 "code": code, "stage": domino_stage,
                 "photo_mid": photo_mid})
        except Exception:
            pass
        return text_mid
    except Exception as exc:
        print(f"spot alert send error {sym}: {exc}")
        return 0

def _setup_announce_channel(setup_code: str) -> str:
    """r53 FINAL routing law (Viva 09-28, third time — «گفتی انجام دادی اما
    انجام نشده»): the three channels are CONFIRMED-ANNOUNCE boards routed by
    SETUP ONLY, with NO timeframe dimension left:
      PINVAL family (PINVAL/PINWALLQ/PINWALL)  → کوتاه‌مدت (Pival)
      ALBROX + TLBREAK + TECHCLASSIC           → میان‌مدت
    Anything else (spot SPOTBREAK rides CHAT_ID_SPOT via the override) → "".
    The result-link behaviour of every card is unchanged."""
    s = str(setup_code or "").upper()
    if s in ("PINVAL", "PINWALLQ", "PINWALL"):
        return CHAT_ID_SWING_SHORT or ""
    # ── R99q38a (his 10-21, verbatim): «تکنوکلاسیک در کانال فقط تایید‌ها باید
    # به کانالی بره که برای بلند مدت بود / تی‌ال‌بریک و آلبروکس کانال میان
    # مدت / پین‌وال کانال کوتاه مدت‌ها». TECHCLASSIC left the mid board and
    # owns the long-term board now; TLBREAK + ALBROX stay mid.
    if s == "TECHCLASSIC":
        # No fallback: a missing long-term channel is a loud configuration
        # error, never permission to leak TECHCLASSIC into the mid board.
        return CHAT_ID_SWING_LONG or ""
    if s in ("ALBROX", "TLBREAK"):
        return CHAT_ID_SWING_MID or ""
    return ""


def _candidate_announce_channel(candidate: SignalCandidate,
                                default_chat: str = "") -> str:
    """Route only by the canonical setup owner.

    Shared geometry/state-machine markers are implementation details. They may
    never move TECHCLASSIC/TECE to the Alborox-TLB board or make ALBROX look
    like TLBREAK. Legacy shared variants are normalized at the publication
    boundary, while ``setup_code`` remains the routing authority.
    """
    setup = str(getattr(candidate, "setup_code", "") or "").upper()
    return str(default_chat or "") or _setup_announce_channel(setup)


def _spot_alert_mid_key(symbol: str, tf: str, pattern: str,
                        geometry_id: str = "", lane: str = "LIVE") -> str:
    base = (f"spot_alert_mid|{str(symbol or '').upper()}|"
            f"{str(tf or '').lower()}|{str(pattern or '').upper()}")
    fingerprint = str(geometry_id or "").strip().lower()
    key = f"{base}|{fingerprint}" if fingerprint else base
    return key + ("|MACRO" if str(lane or "").upper() == "MACRO" else "")


def _spot_chain_key(code: str) -> str:
    return f"spot_chain|{str(code or '').upper()}"


def _spot_chain_get(code: str) -> dict:
    try:
        from database.bot_kv import get_json
        return get_json(_spot_chain_key(code), {}) or {}
    except Exception:
        return {}


def _spot_chain_set(code: str, data: dict) -> None:
    try:
        from database.bot_kv import set_json
        set_json(_spot_chain_key(code), data)
    except Exception:
        pass


def tf_channel_publish_confirmed(candidate: SignalCandidate, chart=None,
                                 chat_override: str = "", file_id: str = "",
                                 reply_to: int = 0,
                                 chain_claim: Optional[dict] = None,
                                 source_chat: str = "",
                                 source_photo_mid: int = 0,
                                 source_text_mid: int = 0) -> int:
    """Post the confirmed signal into ITS SETUP's announce channel.

    r53: the channel is chosen by SETUP ONLY (never by trigger TF — the old
    tf_channel_id routing is what kept mixing the channels), there are NO
    mirrors (one signal → exactly ONE announce channel), and every card
    carries a link to the SAME signal's Confirmed message in the main
    channel plus the unchanged latest-result link line.

    `chat_override` is how the SPOT lane reaches VIVA-MON-SPOT: the same
    self-contained card, the same single latest-result link, no reply chain.
    """
    if not _publication_score_gate(candidate, "confirmation_announce"):
        return 0
    code = _public_code(candidate)
    _is_spot_confirm = bool(
        str(getattr(candidate, "setup_code", "") or "").upper() == "SPOTBREAK"
        or str((getattr(candidate, "metadata", None) or {}).get("market")
               or "").upper() == "SPOT")
    _spot_confirm_claim = dict(chain_claim or {})
    if _is_spot_confirm:
        md = dict(getattr(candidate, "metadata", None) or {})
        if (md.get("spot_macro")
                or str(md.get("spot_lane") or "").upper() == "MACRO"):
            print(f"SPOT MACRO confirmation suppressed {code}: lane retired")
            return 0
        code = _ascii_digits(code)
        md["public_code"] = code
        candidate.metadata = md
        candidate.signal_id = code
    # Keep the setup-only route as the explicit baseline; the candidate-aware
    # resolver may override it only for a proven semantic family mismatch.
    _setup_chat = _setup_announce_channel(
        str(getattr(candidate, "setup_code", "") or ""))
    chat = (str(chat_override or "")
            or _candidate_announce_channel(candidate, default_chat=_setup_chat))
    # When Ourbit Innovation Zone reuses the retired short-TF Pinwall channel,
    # suppress legacy PINVAL posts unless explicitly targeted via chat_override.
    if (not chat_override and chat and CHAT_ID_SWING_SHORT
            and str(chat).strip() == str(CHAT_ID_SWING_SHORT).strip()
            and str(os.getenv("SMART_MONEY_ENABLED", "0") or "0").strip().lower()
            in {"1", "true", "on", "yes"}
            and str(os.getenv("OURBIT_INNOVATION_ENABLED", "1") or "1").strip().lower()
            in {"1", "true", "on", "yes"}):
        print(f"PINVAL short-TF announce suppressed {code}: channel reassigned to Ourbit Innovation Zone")
        return 0
    # When 2-hour cumulative Smart Money ACTIVITY reports reuse the mid-TF
    # confirmed board (ALBROX/TLBREAK), suppress legacy mid-TF posts unless
    # explicitly targeted via chat_override or redirected via ACTIVITY_REPORTS_CHAT_ID.
    _ar_override = str(os.getenv("ACTIVITY_REPORTS_CHAT_ID", "") or "").strip()
    if (not chat_override and chat and CHAT_ID_SWING_MID
            and str(chat).strip() == str(CHAT_ID_SWING_MID).strip()
            and (not _ar_override or _ar_override == str(CHAT_ID_SWING_MID).strip())
            and str(os.getenv("SMART_MONEY_ENABLED", "0") or "0").strip().lower()
            in {"1", "true", "on", "yes"}):
        print(f"Mid-TF announce suppressed {code}: channel reassigned to 2H Smart Money reports")
        return 0
    if not chat or not code:
        # ── R99q32b ROUTING DIAGNOSTIC (his 10-20: «چندین سیگنال تایید شده
        # داریم اما به کانال‌های مخصوص نمیاد»). A silent `return 0` made this
        # undebuggable from the logs: it could be a missing CHAT_ID or a
        # missing code, and nothing said which. Now the reason is named once
        # per signal, so the next deploy's log answers the question directly.
        _sc32 = str(getattr(candidate, "setup_code", "") or "").upper()
        _why32 = ("no announce channel configured for " + _sc32
                  + " — set CHAT_ID_TF_15M_1H / CHAT_ID_TF_2H_4H / CHAT_ID_TF_1D"
                  " (or CHAT_ID_SWING_SHORT / MID / LONG) in the Railway variables"
                  ) if not chat else "no public code on this candidate"
        print(f"⚠️ announce skipped {getattr(candidate, 'signal_id', '?')} "
              f"[{_sc32}]: {_why32}")
        try:
            from database.bot_kv import set_json as _sj32
            _sj32("tf_channel_route", {
                "setup": _sc32, "chat": bool(chat), "why": _why32,
                "short_configured": bool(CHAT_ID_SWING_SHORT),
                "mid_configured": bool(CHAT_ID_SWING_MID),
                "long_configured": bool(CHAT_ID_SWING_LONG),
            })
        except Exception:
            pass
        return 0
    if _is_spot_confirm:
        try:
            from analysis.spot_engine import spot_chain_claim_stage
            md = dict(getattr(candidate, "metadata", None) or {})
            _claim_geometry = str(md.get("spot_pattern_id") or "").lower()
            if (str(_spot_confirm_claim.get("stage") or "") != "confirm"
                    or str(_spot_confirm_claim.get("geometry_id") or "").lower()
                    not in {"", _claim_geometry}):
                _spot_confirm_claim = {}
            if not _spot_confirm_claim:
                _spot_confirm_claim = spot_chain_claim_stage(
                    getattr(candidate, "symbol", ""),
                    getattr(candidate, "trigger_timeframe", ""),
                    str(md.get("spot_lane")
                        or ("MACRO" if md.get("spot_macro") else "LIVE")),
                    _claim_geometry, "confirm", public_code=code,
                    event_at=(getattr(candidate, "confirmed_at", "")
                              or getattr(candidate, "created_at", "")),
                    independent_geometry=True)
            if _spot_confirm_claim.get("committed"):
                return int(_spot_confirm_claim.get("message_id") or 0)
            if not _spot_confirm_claim.get("acquired"):
                print(f"SPOT confirmation claim blocked {code}: "
                      f"{_spot_confirm_claim.get('reason')}")
                return 0
            reply_to = int(_spot_confirm_claim.get("reply_to") or 0)
        except Exception as exc:
            print(f"SPOT confirmation claim failed {code}: {exc}")
            return 0
    if not file_id:
        file_id = _stage_file_id(str(candidate.signal_id), "confirmation")
    _spot_text_only_confirm = bool(
        _is_spot_confirm
        and _spot_confirm_claim.get("chart_required") is False
        and int(_spot_confirm_claim.get("reuse_photo_mid") or 0) > 0)
    if not chart and not file_id and not _spot_text_only_confirm:
        print(f"TF-channel publish blocked {code} → {chat}: confirmation chart artifact missing")
        return 0
    copy_chat = ""
    copy_photo_mid = 0
    main_text_mid = int(source_text_mid or 0)
    copy_mode = setup_confirm_copy_enabled(candidate) and not _is_spot_confirm
    source_chain = {}
    try:
        source_chain = _chain_by_code_get(code) or {}
    except Exception:
        source_chain = {}
    if copy_mode:
        # COST_SAVER reuses only Main's already-rendered PHOTO.  The destination
        # text remains the historical setup-specific Confirmed card below; Main
        # text must never replace that formatter again.
        copy_chat = str(source_chat or CHAT_ID_EXECUTION or CHAT_ID_ADMIN or "")
        copy_photo_mid = int(
            source_photo_mid or source_chain.get("confirmed_photo") or 0)
        main_text_mid = int(
            main_text_mid or source_chain.get("confirmed") or 0)
        if not copy_photo_mid or not main_text_mid:
            print(f"Confirmation copy source incomplete {code}; "
                  "waiting for Main photo+text receipts")
            return 0

    result_line = "🔗 آخرین نتیجه: <i>در انتظار نتیجه</i>"
    text = _tf_channel_text(candidate, result_line)
    # r53 link law: the legacy setup card links to its own Main confirmation.
    try:
        confirmed_mid = int(main_text_mid or source_chain.get("confirmed") or 0)
        confirmed_chat = str(
            copy_chat or source_chat or CHAT_ID_EXECUTION or CHAT_ID_ADMIN or "")
        confirmed_link = (_telegram_message_link(confirmed_chat, confirmed_mid)
                          if confirmed_mid else "")
        if confirmed_link:
            stamp = (f'🔗 پیام تأیید در کانال اصلی: '
                     f'<a href="{confirmed_link}">{_e(code)}</a>')
            if "🔗 آخرین نتیجه:" in text:
                text = text.replace(
                    "🔗 آخرین نتیجه:", stamp + "\n🔗 آخرین نتیجه:", 1)
            else:
                text = text.replace(
                    "📌 <b>VIVAMON", stamp + "\n\n📌 <b>VIVAMON", 1)
    except Exception:
        pass
    if _is_spot_confirm:
        try:
            from analysis.spot_engine import spot_chain_claim_is_active
            md = dict(getattr(candidate, "metadata", None) or {})
            if not spot_chain_claim_is_active(
                    getattr(candidate, "symbol", ""),
                    getattr(candidate, "trigger_timeframe", ""),
                    str(md.get("spot_lane")
                        or ("MACRO" if md.get("spot_macro") else "LIVE")),
                    str(md.get("spot_pattern_id") or ""), "confirm",
                    str(_spot_confirm_claim.get("token") or "")):
                print(f"SPOT confirmation token superseded {code}")
                return 0
        except Exception as exc:
            print(f"SPOT confirmation token check failed {code}: {exc}")
            return 0
    try:
        if _spot_text_only_confirm:
            _ph = int(_spot_confirm_claim.get("reuse_photo_mid") or 0)
            mid = int(_post_stage_text_only(
                candidate, "confirmation", "announce", text, chat,
                reply_to=(int(reply_to or 0)
                          or int(_spot_confirm_claim.get(
                              "reuse_text_mid") or 0)
                          or None)) or 0)
        else:
            _ph, mid = _post_stage_chart_then_text(
                candidate, "confirmation", "announce", chart, text, chat,
                label=_chart_label(symbol=candidate.symbol, code=code, title_fa="تأیید سیگنال"),
                file_id=file_id,
                reply_to=int(reply_to or 0) or None,
                spot_domino=_is_spot_confirm,
                copy_from_chat=copy_chat,
                copy_from_message_id=copy_photo_mid,
                copy_from_text_message_id=0)
        if not mid:
            print(f"TF-channel publish failed {code} → {chat}")
            return 0
        # Commit the confirmation node before closing the public journey.  Its
        # exact predecessor is the closed-break node selected by the atomic
        # claim above; the text id remains the parent for later bookkeeping.
        if _is_spot_confirm:
            try:
                from analysis.spot_engine import spot_chain_commit_stage
                md = dict(getattr(candidate, "metadata", None) or {})
                _lane = str(md.get("spot_lane")
                            or ("MACRO" if md.get("spot_macro") else "LIVE"))
                _book = spot_chain_commit_stage(
                    getattr(candidate, "symbol", ""),
                    getattr(candidate, "trigger_timeframe", ""), _lane,
                    str(md.get("spot_pattern_id") or ""), "confirm", code,
                    token=str(_spot_confirm_claim.get("token") or ""),
                    photo_mid=int(_ph or 0), text_mid=int(mid or 0))
                if not _book:
                    print(f"SPOT confirmation ledger commit failed {code}")
                    return 0
            except Exception as _ledger_exc:
                print(f"SPOT confirmation ledger error {code}: {_ledger_exc}")
                return 0
            try:
                from analysis.spot_terminal import mark_terminal as _mark_spot_terminal
                if not _mark_spot_terminal(
                        getattr(candidate, "symbol", ""),
                        getattr(candidate, "trigger_timeframe", ""), code,
                        message_id=int(mid),
                        confirmed_at=str(getattr(candidate, "confirmed_at", "") or "")):
                    print(f"SPOT terminal marker failed {code}; confirmation remains published")
            except Exception as _terminal_exc:
                print(f"SPOT terminal marker degraded {code}: {_terminal_exc}")
        print(f"📡 announce published {code} [{str(getattr(candidate, 'setup_code', '') or '').upper()}] → {chat}")
        chain = _chain_by_code_get(code)
        chain["tfc_chat"] = str(chat)
        chain["tfc_mid"] = int(mid)
        chain["tfc_text"] = text
        chain["tfc_result_label"] = ""
        _setup_chain_set_by_code(code, chain)
        # r53: the r32/r47 MIRROR block is gone for good — one signal lands in
        # exactly ONE announce channel (its setup's), never a TF-routed copy
        # plus a setup mirror (that double-posting WAS the قاطی‌پاتی).
        return int(mid)
    except Exception as exc:
        print(f"TF-channel publish error {code}: {exc}")
        return 0


# ── R99q32b LIVE TICKS (his 10-20: «هیت ۱ لینک میشه به هیت ۱ و هیت یک پیام
# باید تیک بخوره ... چه هیت‌ها چه استاپ باید تیک بخوره بصورت زنده»).
# The announce card used to carry ONE link — the latest result — so a reader
# could never see WHICH legs had already printed. Every leg now owns its own
# link and gets a live ✅ the moment it fires.
_MARK_ROW = {
    "tp1": ("TP1", "✅"), "tp2": ("TP2", "✅"), "tp3": ("TP3", "✅"),
    "stop": ("⛔️ استاپ", "🛑"), "final": ("", ""),
}


def _tf_channel_apply_mark(text: str, kind: str, url: str,
                           label: str = "", stop_price: float = 0.0) -> str:
    """Tick ONE leg of an announce card (pure, testable).

    tpN  → «• TP1: <b>1.17</b> …»   becomes  «• ✅ TP1: <a …><b>1.17</b></a> …»
    stop → «⛔️ استاپ: <b>…</b>»    becomes  «🛑 استاپ: <a …>…</a>»
    Idempotent: a leg that is already ticked is never ticked twice.
    """
    try:
        txt = str(text or "")
        k = str(kind or "").lower()
        href = f'<a href="{url}">' if url else ""
        close = "</a>" if url else ""
        if k in ("tp1", "tp2", "tp3", "tp4", "tp5"):
            i = int(k[2:])
            mark = "✅"
            # ── R99q34b: the card stopped speaking Latin («• TP1: <b>1.17</b>»)
            # and now writes Persian digits — «• هدف ۱: <b>۱۱۰</b>». The tick
            # searched only for the OLD row, so every hit silently no-opped and
            # the announce card never showed a ✅. Both lexicons are accepted;
            # the card keeps its own wording when it is ticked.
            _fa9 = "۰۱۲۳۴۵۶۷۸۹"
            _fa_i = _fa9[i] if 1 <= i <= 9 else str(i)
            variants = [
                (f"• {mark} TP{i}:", f"• TP{i}: <b>", f"• {mark} TP{i}: "),
                (f"• {mark} هدف {i}:", f"• هدف {i}: <b>",
                 f"• {mark} هدف {i}: "),
                # Rolling compatibility for cards published before the owner
                # restored English digits on 2026-10-19.
                (f"• {mark} هدف {_fa_i}:", f"• هدف {_fa_i}: <b>",
                 f"• {mark} هدف {_fa_i}: "),
            ]
            for _done, _needle, _lead in variants:
                if _done in txt:
                    return txt
            for _done, _needle, _lead in variants:
                j = txt.find(_needle)
                if j < 0:
                    continue
                k2 = txt.find("</b>", j)
                if k2 < 0:
                    return txt
                price = txt[j + len(_needle):k2]
                new = f"{_lead}{href}<b>{price}</b>{close}"
                return txt[:j] + new + txt[k2 + 4:]
            return txt
        if k in ("stop", "trail_stop"):
            # A protected exit must replace the card's original-stop number
            # with the stop that actually executed.  The previous edit only
            # changed the icon/link and left First Stop illuminated, which made
            # every setup's otherwise-correct trailing receipt look wrong.
            patterns = (
                r"(?:⛔️|⛔|🛑) استاپ:\s*(?:<a[^>]*>)?<b>([^<]+)</b>(?:</a>)?",
                r"🔒 استاپ تریلینگ:\s*(?:<a[^>]*>)?<b>([^<]+)</b>(?:</a>)?",
            )
            match = next((m for pattern in patterns
                          if (m := re.search(pattern, txt))), None)
            if match is None:
                return txt
            old_price = str(match.group(1) or "")
            try:
                actual = float(stop_price or 0.0)
            except (TypeError, ValueError):
                actual = 0.0
            shown_price = _price(actual) if actual > 0 else old_price
            prefix = "🔒 استاپ تریلینگ:" if k == "trail_stop" else "🛑 استاپ:"
            replacement = f"{prefix} {href}<b>{shown_price}</b>{close}"
            return txt[:match.start()] + replacement + txt[match.end():]
        return txt
    except Exception:
        return text


def tf_channel_mark_hit(code: str, kind: str, results_chat: str,
                        results_mid: int, label: str = "",
                        stop_price: float = 0.0,
                        results_photo_mid: int = 0) -> bool:
    """Link every fired TP/stop number and refresh the final-result section.

    TP/stop prices point to their exact hit receipts.  FINAL carries two direct
    links under the same immutable id: its chart photo and its text message in
    the win-rate channel.
    """
    code = str(code or "")
    if not code:
        return False
    chain = _chain_by_code_get(code)
    chat = str(chain.get("tfc_chat") or "")
    mid = int(chain.get("tfc_mid") or 0)
    if not chat or not mid:
        return False
    link = _telegram_message_link(results_chat, int(results_mid)) if results_mid else ""
    photo_link = (_telegram_message_link(results_chat, int(results_photo_mid))
                  if results_photo_mid else "")
    text = str(chain.get("tfc_text") or "")
    marks = dict(chain.get("tfc_marks") or {})
    if not text:
        return False
    event_kind = str(kind or "").lower()
    display_kind = ("trail_stop"
                    if event_kind == "final" and float(stop_price or 0) > 0
                    else kind)
    new_text = _tf_channel_apply_mark(text, display_kind, link,
                                      stop_price=stop_price)
    _lbl = label or (f"{str(kind).upper()} HIT" if event_kind.startswith("tp")
                     else ("خروج با استاپ" if event_kind in ("stop", "trail_stop")
                           else "نتیجه نهایی"))
    if event_kind == "final":
        public_id = _ascii_digits(code)
        destinations = []
        if photo_link:
            destinations.append(
                f'<a href="{photo_link}">چارت نهایی {_e(public_id)}</a>')
        if link:
            destinations.append(
                f'<a href="{link}">پیام نتیجه {_e(public_id)}</a>')
        line = ("🔗 نتیجه نهایی: " + " • ".join(destinations)
                if destinations else f"🔗 نتیجه نهایی: {_e(_lbl)} · {_e(public_id)}")
    else:
        line = (f'🔗 آخرین نتیجه: <a href="{link}">{_e(_lbl)}</a>' if link
                else f"🔗 آخرین نتیجه: {_e(_lbl)}")
    marker = ("🔗 نتیجه نهایی:" if "🔗 نتیجه نهایی:" in new_text
              else "🔗 آخرین نتیجه:" if "🔗 آخرین نتیجه:" in new_text
              else "")
    if marker:
        head = new_text.split(marker)[0].rstrip()
        new_text = head + "\n" + line + "\n\n📌 <b>VIVAMON-Labs-Pro</b>"
    else:
        new_text = new_text.replace("📌 <b>VIVAMON", line + "\n\n📌 <b>VIVAMON", 1)
    ok = _tf_channel_edit(chat, mid, new_text)
    if ok:
        marks[str(kind).lower()] = link or label
        chain["tfc_text"] = new_text
        chain["tfc_marks"] = marks
        chain["tfc_last_result"] = f"{results_mid}"
        try:
            _setup_chain_set_by_code(code, chain)
        except Exception:
            pass
    else:
        # purged / no longer editable → a fresh standalone card keeps the board
        # truthful instead of silently going stale (his «بصورت زنده بررسی»).
        try:
            fresh = send_message(new_text.split("📌 <b>VIVAMON")[0].rstrip()
                                 + "\n\n📌 <b>VIVAMON-Labs-Pro</b>", chat)
            if fresh:
                chain["tfc_mid"] = int(fresh)
                chain["tfc_text"] = new_text
                chain["tfc_marks"] = marks
                _setup_chain_set_by_code(code, chain)
                ok = True
        except Exception as exc:
            print(f"TF-channel tick fallback error {code}: {exc}")
    return bool(ok)


def _tf_channel_edit(chat: str, mid: int, text: str) -> bool:
    if not TOKEN or not chat or not mid:
        return False
    url = f"https://api.telegram.org/bot{TOKEN}/editMessageText"
    result = _tg_post(url, data={"chat_id": str(chat), "message_id": int(mid),
                                 "text": text, "parse_mode": "HTML",
                                 "disable_web_page_preview": True}, timeout=15)
    return bool(result)


def tf_channel_set_latest_result(code: str, results_chat: str, results_mid: int,
                                 label: str) -> bool:
    """«هر سیگنال تایید شده فقط به آخرین نتیجه لینک بشه» — rewrite the link line
    of that signal's channel message on every result event. If the message was
    purged (his stated workflow), fall back to a fresh self-contained post."""
    code = str(code or "")
    if not code or not results_mid:
        return False
    chain = _chain_by_code_get(code)
    chat = str(chain.get("tfc_chat") or "")
    mid = int(chain.get("tfc_mid") or 0)
    if not chat or not mid:
        return False
    if str(chain.get("tfc_last_result") or "") == f"{results_mid}":
        return True
    link = _telegram_message_link(results_chat, int(results_mid))
    line = (f'🔗 آخرین نتیجه: <a href="{link}">{_e(label)}</a>' if link
            else f"🔗 آخرین نتیجه: {_e(label)}")
    text = str(chain.get("tfc_text") or "")
    if "🔗 آخرین نتیجه:" in text:
        head = text.split("🔗 آخرین نتیجه:")[0].rstrip()
        new_text = head + "\n" + line + "\n\n📌 <b>VIVAMON-Labs-Pro</b>"
    else:
        new_text = text
    ok = _tf_channel_edit(chat, mid, new_text)
    if ok:
        chain["tfc_text"] = new_text
    else:
        # purged message → post a fresh standalone card with the live link
        try:
            fresh = send_message((text.split("📌 <b>VIVAMON")[0].rstrip() + "\n" + line
                                  + "\n\n📌 <b>VIVAMON-Labs-Pro</b>"), chat)
            if fresh:
                chain["tfc_mid"] = int(fresh)
                chain["tfc_text"] = text
                ok = True
        except Exception as exc:
            print(f"TF-channel refresh fallback error {code}: {exc}")
    if ok:
        chain["tfc_last_result"] = f"{results_mid}"
        try:
            _setup_chain_set_by_code(code, chain)
        except Exception:
            pass
    return bool(ok)


def _telegram_message_link(chat_id: str, message_id: int) -> str:
    """Member-visible direct channel/supergroup permalink."""
    raw = str(chat_id or "")
    if raw.startswith("-100"):
        return f"https://t.me/c/{raw[4:]}/{int(message_id)}"
    return ""


def _confirmed_chart_caption(candidate: SignalCandidate,
                             publication_stage: str = "confirmation") -> str:
    mm = build_money_management(candidate)
    style_fa = {"DAYTRADE": "DAYTRADE", "SWING": "SWING", "SCALP": "SCALP",
                "GRAND": "SWING"}.get(candidate.style.upper(), candidate.style)
    badge, _ = _setup_badge(candidate)
    advisory = _fa_advisory(str((candidate.metadata or {}).get("gemini_advisory") or "").strip())
    # One publication, one market snapshot.  The chart artifact owns the price;
    # only direct/unit callers with no artifact at all retain the old ticker
    # fallback.  Resolve once so even that compatibility path probes once.
    _snapshot_live, _has_artifact = _stage_publication_price(
        candidate, publication_stage)
    _caption_live = (_snapshot_live if _has_artifact
                     else float(_live_price_for_message(candidate) or 0.0))
    rows = [
        f"🏷 <b>{_e(badge)}</b>",
        f"📣 <b>{_e(public_board_name(candidate.setup_code))}</b>",
        f"✅ <b>سیگنال تأییدشده</b> • {_e(public_setup_name(candidate.setup_code))}"
        + (" • ⭐ <b>گلدن سیگنال</b>"
           if str((candidate.metadata or {}).get("signal_tier") or "").upper() == "GOLDEN"
           else ""),
        f"🪙 <b>{_e(candidate.symbol)}</b> • {_e(candidate.trigger_timeframe)} • {_e(style_fa)} • {_e(candidate.direction)}",
        f"🕓 زمان تأیید — ایران: {_iran_time(candidate)}",
        f"📨 زمان ارسال — ایران: {_iran_now()}",
        f"📡 تأخیر ارسال: {_candidate_send_latency(candidate)}",
        *_timing_lines(candidate),
        VIVA_SEP,
        f"🎯 Entry: <b>{_price(candidate.planned_entry)}</b>",
        f"🛑 First Stop: <b>{_price(candidate.sl)}</b>",
        *([f"🎯 PinWall Entry 2: <b>{_price(float((candidate.metadata or {}).get('pinwall_entry2')))}</b>"] if candidate.setup_code in {"PINVAL","PINWALLQ"} and float((candidate.metadata or {}).get("pinwall_entry2") or 0) > 0 else []),
        *([f"↔️ فاصله با بازار در لحظهٔ تأیید: {_e(candidate.metadata.get('confirm_live_drift_fa'))}"] if (candidate.metadata or {}).get("confirm_live_drift_fa") else []),
        f"📈 Live Price: <b>{_price(_caption_live) if _caption_live > 0 else 'نامعلوم (اسنپ‌شات چارت در دسترس نبود)'}</b>",
        *[f"🏁 TP{i+1}: {_price(level)} • {weight:.0f}%" for i, (level, weight) in enumerate(zip((candidate.metadata.get('target_ladder') or {}).get('targets', [candidate.tp1, candidate.tp2]), (candidate.metadata.get('target_ladder') or {}).get('weights', EXIT_WEIGHTS)))],
        # Viva 09-20 (third time, verbatim): «فرمول ریسک به ریوارد ... اصلا
        # اهمیت نداره» → shown as a read-out only, never as a criterion.
        # Viva 09-20 round 10: no R:R row in the trade message at all — the
        # ladder is a PRICE PATH (5 parts), not a ratio.
        f"⭐ امتیاز ساختاری: {candidate.score}/10",
    ]
    # r54 (Viva 09-28, verbatim: «عوامل دیگه که باید بگه و توضیح بده در پیام
    # تایید»): a counter-doctrine trade MUST show its supporting judgment.
    _md54c = candidate.metadata or {}
    if _md54c.get("counter_doctrine"):
        rows.append("🧭 چرا این جهت (خلافِ ماهیت الگو):")
        _why54 = [str(x) for x in (_md54c.get("direction_why_fa") or [])]
        rows.extend(f"• {_e(w)}" for w in _why54)
        if not _why54:
            rows.append("• تأیید روی شکستِ ضلعِ مقابلِ الگو با کلوزِ معتبر (قانون یک‌کلوز/توهم)")
    rows.append(f"🤖 <b>نظر AI:</b> {_e(advisory or _ai_rich_note(candidate))}")
    if mm:
        # Viva 09-20: the ACTIVE management profile is named in the message so
        # «مدیریت سرمایه استاندارد» and «مدیریت ویوا» can never be mixed up.
        _prof = str(mm.get("profile") or "").upper()
        _prof_fa = "«مدیریت ویوا»" if _prof == "VIVA" else "«مدیریت سرمایه استاندارد»"
        rows.extend([
            VIVA_SEP,
            f"🏦 پروفایل مدیریت: <b>{_prof_fa}</b>",
            f"💼 حجم پوزیشن: <b>${mm['position_size']:,.0f}</b>",
            f"🧱 مارجین: <b>${mm['margin']:,.2f}</b>",
            f"⚙️ اهرم: <b>{mm['leverage']}x</b>",
            f"🛡 ریسک: <b>{mm['risk_pct']:.2f}%</b>",
        ])
        if mm.get("liq_warning_fa"):
            rows.append(f"⚠️ {_e(mm['liq_warning_fa'])}")
    rows.append(f"🆔 <code>{_e(candidate.metadata.get('public_code') or candidate.signal_id)}</code>")
    return "\n".join(rows)


def _bypass_trigger_frame(candidate) -> Optional[pd.DataFrame]:
    """10-10: fetch the trigger-TF frame directly, bypassing the monitor's
    cost-window frames dict (a decided confirm / stage-B chart must never
    starve on the window). Uncached, trigger TF, chart depth. Logs outcome."""
    try:
        from data.fetcher import get_klines as _gk73
        _trig73 = str(candidate.trigger_timeframe or "").lower() or "15m"
        _force73 = _gk73(str(candidate.symbol), _trig73,
                         _chart_fetch_size(_trig73),
                         closed_only=False, use_cache=False)
        if _force73 is not None and not getattr(_force73, "empty", True):
            print(f"Publish bypass-fetch ok {candidate.signal_id} {_trig73}")
            return _force73
        print(f"Publish bypass-fetch empty {candidate.signal_id} {_trig73}")
        return None
    except Exception as _bf73_exc:
        print(f"Publish bypass-fetch failed {candidate.signal_id}: {_bf73_exc}")
        return None


def _live_price_for_message(candidate, chart_df=None) -> float:
    """10-15 CONFIRM-TIMING LAW — «قیمت لایو یه چیزه .. ورود یه چیزه .. توی پیام
    یه چیزه» (Viva, verbatim). The Live Price line must print the market at SEND
    time — never the frozen entry. ZECUSDT·K259097 printed 1,109.43 (the entry)
    while the chart box read 1,150.21.

    Owner 2026-12-21 («قیمت کندل لایو اشتباهه … کلوز کندل قبل»): the venue scan
    is now the shared robust ``card_text.fetch_live_price`` (Ourbit + Bybit
    with camelCase keys, cached + bounded fresh retry) and the stored fallback
    also reads ``aggregate_live_price``.  Priority: fresh chart close → venue
    ticker → stored live prices.  A missing ticker returns 0.0 so the caller
    can say «نامعلوم» — never the frozen entry and NEVER the last close.
    """
    try:
        if chart_df is not None and not getattr(chart_df, "empty", True) and "close" in chart_df.columns:
            _v = float(chart_df["close"].iloc[-1])
            if _v > 0:
                return _v
    except Exception:
        pass
    _sym = str(getattr(candidate, "symbol", "") or "").upper()
    try:
        from smart_money.card_text import fetch_live_price
        _p = fetch_live_price(_sym)
        if _p > 0:
            return _p
    except Exception:
        pass
    try:
        _md = getattr(candidate, "metadata", None) or {}
        for _key in ("live_price", "aggregate_live_price"):
            _stored = float(_md.get(_key) or 0.0)
            if _stored > 0:
                return _stored
    except Exception:
        pass
    return 0.0


def send_stage_a_watch(candidate: SignalCandidate, current_price: float,
                       distance_atr: float, distance_pct: float) -> bool:
    """Stage A legacy publisher; COST_SAVER keeps it internal and render-free."""
    if not stage_a_enabled(candidate):
        md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
        md["stage_a_internal_seen"] = True
        candidate.metadata = md
        return False
    _ = distance_pct
    ok = send_approaching(candidate, current_price, distance_atr)
    if ok:
        try:
            receipt = _setup_chain_get(candidate)
            if receipt.get("approach"):
                receipt["watch_a"] = int(receipt["approach"])
                _setup_chain_set(candidate, receipt)
                _store_alert_message_id(candidate, "stage_a_message_id",
                                        int(receipt["approach"]))
                candidate.metadata["stage_a_text_mid"] = int(receipt["approach"])
                candidate.metadata["stage_a_chart_mid"] = int(
                    receipt.get("approach_photo") or 0)
        except Exception:
            pass
    return bool(ok)

def send_stage_b_ready(candidate: SignalCandidate, chart_df, current_price: float,
                       distance_atr: float) -> bool:
    """Stage B is retired: record internal observability and perform no I/O.

    READY added a second pre-entry chart after WATCH but before a valid close.
    It had no independent trading decision, duplicated the detector geometry
    and paid rendering/Telegram cost on every near-break chain.  Confirmation
    now owns the sole evidence chart at the actual entry boundary.
    """
    del chart_df, current_price, distance_atr
    md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
    md["stage_b_retired"] = True
    candidate.metadata = md
    return False


def _latest_preconfirmation_anchor(candidate: SignalCandidate, chain: dict) -> int:
    """Newest execution-channel receipt before confirmation.

    READY and approach retries can leave several valid aliases.  Telegram
    message ids increase monotonically within one chat, so choosing by fixed
    field priority can reply to an older warning.  Confirmed must quote the
    newest pre-confirmation message for the same chain.
    """
    md = getattr(candidate, "metadata", {}) or {}
    values = []
    for value in (
        (chain or {}).get("watch_a"), (chain or {}).get("ready"),
        (chain or {}).get("approach"), (chain or {}).get("pro"),
        (chain or {}).get("slot"), (chain or {}).get("anchor_pro"),
        (chain or {}).get("edu_short"), md.get("stage_a_text_mid"),
        md.get("stage_b_text_mid"), md.get("approaching_message_id"),
    ):
        try:
            number = int(value or 0)
            if number > 0:
                values.append(number)
        except (TypeError, ValueError):
            pass
    return max(values) if values else 0


def send_confirmed(candidate: SignalCandidate, chart_df: Optional[pd.DataFrame]) -> bool:
    """Publish one evidence-bound confirmation chart to all required channels.

    Main, journal and setup-only announce boards all receive Telegram copies of
    the same ``file_id``.  A partial failure is resumable by destination receipt;
    this function returns true only after every configured required destination
    has a complete chart+text pair.
    """
    if not _publication_score_gate(candidate, "confirmation"):
        return False
    target = CHAT_ID_EXECUTION or CHAT_ID_ADMIN
    stage = "confirmation"
    # READY and confirmation are separate lifecycle identities.  Even after a
    # long outage, confirmation must either reuse its own existing artifact or
    # reserve a fresh live frame; a READY Telegram file is never a fallback.
    file_id = _stage_file_id(candidate.signal_id, stage)
    chart = None

    if not file_id:
        # Stage-B may already own the immutable trade levels.  If it did not run,
        # create/freeze them exactly once before reserving confirmation evidence.
        try:
            if (candidate.metadata or {}).get("confirmed_snapshot"):
                from analysis.quality_engine import apply_confirmed_snapshot
                apply_confirmed_snapshot(candidate)
        except Exception as exc:
            print(f"Confirmation snapshot restore failed {candidate.signal_id}: {exc}")
            return False

        if not (candidate.metadata or {}).get("target_ladder"):
            ltf_df = None
            try:
                from analysis.trade_management import (ltf_for_trigger,
                                                       TP1_CAP_BY_TF)
                from data.fetcher import get_klines
                ltf_df = get_klines(
                    str(candidate.symbol),
                    ltf_for_trigger(str(candidate.trigger_timeframe or "15m")),
                    60, closed_only=False, use_cache=True)
            except Exception:
                ltf_df = None
            candidate.metadata["target_ladder"] = build_ladder(
                candidate.planned_entry, candidate.sl, candidate.direction,
                candidate.market, candidate.tp2, structural_tp1=candidate.tp1,
                fee_pct=(SETTINGS.fee_rate_percent
                         + SETTINGS.slippage_percent) * 2.0 / 100.0,
                trigger_tf=str(candidate.trigger_timeframe or "15m"),
                wall_level=float((candidate.metadata or {}).get("internal_wall") or 0.0),
                ltf_df=ltf_df,
                ltf_cap_pct=(float(TP1_CAP_BY_TF.get(
                    str(candidate.trigger_timeframe or "15m"), 2.0))
                    if ltf_df is not None else 0.0),
            )
        # The complete ladder now exists. Refuse an incompatible structural
        # stop/TF horizon before frame fetch, snapshot freeze or artifact reserve.
        if not _publication_reward_gate(candidate, "confirmation"):
            return False

        frame = chart_df
        base = str(candidate.trigger_timeframe or "").lower()
        try:
            seen = (str(_infer_chart_tf(frame, candidate) or "").lower()
                    if frame is not None and not getattr(frame, "empty", True)
                    else "")
            if (frame is None or getattr(frame, "empty", True)
                    or (base and seen and seen != base)):
                frame = _bypass_trigger_frame(candidate)
        except Exception:
            frame = _bypass_trigger_frame(candidate)
        if frame is None or getattr(frame, "empty", True):
            attempts = int((candidate.metadata or {}).get("chart_fail_attempts") or 0) + 1
            candidate.metadata["chart_fail_attempts"] = attempts
            print(f"Confirmed publication blocked: native frame unavailable for "
                  f"{candidate.signal_id} (attempt {attempts})")
            return False

        # Confirmation and every non-final stage stay on the originating TF.
        candidate.metadata["chart_view_tf"] = base
        candidate.metadata["chart_tf_scale"] = 1.0
        candidate.metadata["chart_view_note"] = ""
        try:
            if "close" in frame.columns:
                candidate.metadata["live_price"] = float(frame["close"].iloc[-1])
            if not candidate.metadata.get("tool_entry_ts") and "timestamp" in frame.columns:
                candidate.metadata["tool_entry_ts"] = str(
                    getattr(candidate, "confirmed_at", "")
                    or frame["timestamp"].iloc[-1])
        except Exception:
            pass
        try:
            if not (candidate.metadata or {}).get("confirmed_snapshot"):
                from analysis.quality_engine import freeze_confirmed_snapshot
                freeze_confirmed_snapshot(candidate, new_position_tool=True)
        except Exception as exc:
            print(f"Confirmation snapshot freeze failed {candidate.signal_id}: {exc}")
            return False
        chart, file_id = _stage_chart(candidate, stage, frame, confirmed=True)

    if not _publication_reward_gate(candidate, "confirmation"):
        return False
    if not chart and not file_id:
        attempts = int((candidate.metadata or {}).get("chart_fail_attempts") or 0) + 1
        candidate.metadata["chart_fail_attempts"] = attempts
        print(f"Confirmed publication blocked: immutable artifact unavailable for "
              f"{candidate.signal_id} (attempt {attempts})")
        return False

    source_chat = CHAT_ID_EDUCATION or CHAT_ID_ADMIN
    source_mid = (candidate.metadata.get("education_chart_message_id")
                  or candidate.metadata.get("education_message_id"))
    link = _telegram_message_link(source_chat, int(source_mid)) if source_mid else ""
    keyboard = ({"inline_keyboard": [[{"text": "📚 چارت و توضیحات هشدار اولیه",
                                        "url": link}]]}
                if link else None)
    chain = _setup_chain_get(candidate)
    parent = _latest_preconfirmation_anchor(candidate, chain) or None
    text = _confirmed_chart_caption(candidate)
    label = _chart_label(symbol=candidate.symbol, code=_public_code(candidate),
                         title_fa="تأیید سیگنال")
    photo_mid, mid = _post_stage_chart_then_text(
        candidate, stage, "execution", chart, text, target,
        reply_to=parent, reply_markup=keyboard, label=label,
        file_id=file_id)
    if not mid:
        print(f"Confirmed execution-channel post failed {candidate.signal_id}")
        return False
    file_id = file_id or _stage_file_id(candidate.signal_id, stage)
    chain = _setup_chain_get(candidate)
    chain["confirmed"] = int(mid)
    chain["confirmed_photo"] = int(photo_mid or 0)
    _setup_chain_set(candidate, chain)
    candidate.metadata["confirmation_chart_message_id"] = int(mid)
    candidate.metadata["confirmation_photo_message_id"] = int(photo_mid or 0)
    candidate.metadata["confirmation_chart_sent"] = True

    if journal_enabled(candidate) and CHAT_ID_VIVA_SIGNALS:
        anchor = (_latest_preconfirmation_anchor(candidate, chain)
                  or int(chain.get("anchor_pro") or 0)
                  or int(chain.get("slot") or 0)
                  or int(chain.get("edu_short") or 0))
        main_link = (_telegram_message_link(target, anchor) if anchor else "")
        mirror_mid = _sig_mirror(
            _public_code(candidate), "confirmed", text,
            None if file_id else chart, reply_kind="preconfirm",
            link=main_link, link_text="🔗 پیام مختصر در کانال اصلی",
            file_id=file_id, signal_id=candidate.signal_id, stage=stage,
            subject=candidate)
        if not mirror_mid:
            return False

    setup = str(getattr(candidate, "setup_code", "") or "").upper()
    announce_expected = setup in {
        "PINVAL", "PINWALLQ", "PINWALL", "ALBROX", "TLBREAK", "TECHCLASSIC"
    }
    announce_chat = _candidate_announce_channel(candidate)
    if announce_expected and not announce_chat:
        print(f"Confirmed publication pending {candidate.signal_id}: "
              f"required setup-only channel is not configured for {setup}")
        return False
    if announce_chat:
        announce_kwargs = {"file_id": file_id}
        if setup_confirm_copy_enabled(candidate):
            announce_kwargs.update({
                "source_chat": str(target),
                "source_photo_mid": int(photo_mid or 0),
                "source_text_mid": int(mid or 0),
            })
        announce_mid = tf_channel_publish_confirmed(
            candidate, None if file_id else chart, **announce_kwargs)
        if not announce_mid:
            return False

    candidate.metadata["confirmation_message_sent"] = True
    candidate.metadata.pop("confirmation_photo_pending", None)
    candidate.metadata.pop("chart_fail_attempts", None)
    return True

def send_confirmed_photo_followup(candidate: SignalCandidate) -> bool:
    """Repair a legacy text-only confirmation with a complete stage package.

    New confirmations can never enter this state.  Recovery publishes the
    immutable confirmation chart+text transaction (and all mirrors) first, then
    removes the obsolete text-only owner when Telegram still permits deletion.
    """
    if candidate.metadata.get("confirmation_chart_sent") \
            and _stage_file_id(candidate.signal_id, "confirmation"):
        candidate.metadata.pop("confirmation_photo_pending", None)
        return True
    # This entry point is only for an explicitly recorded legacy text owner.
    # Calling it for an ordinary candidate must not mint a surprise confirmation.
    if not (candidate.metadata.get("confirmation_message_sent")
            and candidate.metadata.get("confirmation_photo_pending")):
        return False
    legacy_mid = int((candidate.metadata or {}).get("confirmation_chart_message_id") or 0)
    ok = send_confirmed(candidate, None)
    if not ok:
        return False
    new_mid = int((candidate.metadata or {}).get("confirmation_chart_message_id") or 0)
    if legacy_mid and new_mid and legacy_mid != new_mid:
        try:
            delete_message(str(CHAT_ID_EXECUTION or CHAT_ID_ADMIN), legacy_mid)
        except Exception:
            pass
    candidate.metadata.pop("confirmation_photo_pending", None)
    return True

def send_candidate_cancelled(candidate: SignalCandidate, reason: str) -> bool:
    """Viva 2026-09-11 (final doctrine): the detailed alert is PERMANENT — a
    cancelled/expired chain never deletes anything. Its single UPDATE slot in
    the alerts channel is edited to ⛔ (so the chain visibly closes where it
    started), and an already-published PRO final-alert slot — if any — is
    edited in place to say the position was never activated."""
    closed = False
    try:
        closed = send_setup_update(
            candidate, note_fa=f"❌ {reason}",
            state_fa="⛔ <b>ستاپ بسته شد | پیش از تأیید ابطال/منقضی گردید</b>")
    except Exception as exc:
        print(f"cancel update-slot warning {candidate.signal_id}: {exc}")
    if candidate.metadata.get("approaching_sent"):
        _ch = _setup_chain_get(candidate)
        slot = (_latest_preconfirmation_anchor(candidate, _ch)
                or int(_ch.get("pro") or 0)
                or int(candidate.metadata.get("approaching_message_id") or 0))
        if slot:
            try:
                edit_text_message(
                    slot, str(CHAT_ID_EXECUTION or CHAT_ID_ADMIN),
                    "⛔ <b>ستاپ بسته شد</b> — پوزیشنی فعال نشد.\n"
                    f"{_e(reason)}\n🆔 <code>{_e(_public_code(candidate))}</code>")
                closed = True
            except Exception as exc:
                print(f"cancel pro-slot warning {candidate.signal_id}: {exc}")
    print(f"Alert closed in place {candidate.signal_id}: {reason} • slot={closed}")
    return True


def _published_lifecycle_event(event: dict) -> bool:
    """Fail closed: result channels accept only DB-backed current-v7 publications."""
    signal_id = str(event.get("signal_id") or "")
    if (
        not signal_id.startswith("viva-")
        or event.get("strategy_version") != SETTINGS.strategy_version
        or event.get("confirmation_sent") is not True
        or not event.get("confirmed_at")
    ):
        print(f"Lifecycle notification blocked: invalid publication proof for {signal_id or 'unknown'}")
        return False
    try:
        # Late import avoids coupling message construction to DB initialization.
        from database.repository_v7 import is_lifecycle_event_publishable
        allowed = is_lifecycle_event_publishable(
            signal_id,
            str(event.get("event") or ""),
            str(event.get("result") or "") or None,
        )
    except Exception as exc:
        print(f"Lifecycle notification blocked: publication lookup failed for {signal_id}: {exc}")
        return False
    if not allowed:
        print(f"Lifecycle notification blocked: unpublished signal {signal_id}")
    return allowed


def _event_clock(event: dict) -> tuple[str, str, str]:
    def parse(value):
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if dt.tzinfo is None: dt = dt.replace(tzinfo=ZoneInfo("UTC"))
            return dt
        except Exception: return None
    opened, happened = parse(event.get("confirmed_at")), parse(event.get("event_at"))
    iran = happened.astimezone(ZoneInfo("Asia/Tehran")).strftime("%Y-%m-%d %H:%M:%S") if happened else "—"
    if opened and happened:
        delta = happened - opened
        mins = max(0, int(delta.total_seconds() // 60))
        duration = f"{mins//1440:02d}D {mins%1440//60:02d}H {mins%60:02d}M"
    else: duration = "—"
    # This is message-publication latency from the closed market event, not
    # trade duration. Keep it explicit so channel timing is auditable.
    if happened:
        lag_seconds = max(0, int((datetime.now(ZoneInfo("UTC")) - happened.astimezone(ZoneInfo("UTC"))).total_seconds()))
        latency = f"{lag_seconds // 60}m {lag_seconds % 60}s"
    else:
        latency = "—"
    return iran, duration, latency


def _setup_display(value: str) -> str:
    code = str(value or "").upper()
    # ── Viva 09-21: «هر الگویی اسم داره» — every setup now carries BOTH its
    # brand name (the sticker / channel language he asked for) and the Persian
    # meaning of the pattern family, so a member and the owner read the same
    # line without decoding an English slug.
    return {
        "PINVAL": "Pinval · پین‌وال کلاسیک",
        "PINWALL": "Pinval · پین‌وال کلاسیک",
        "PINWALLQ": "Pinval · پین‌وال کیفیت",
        "PINWALL_QUALITY": "Pinval · پین‌وال کیفیت",
        "ALBROX": "Alborox · بازپس‌گیری بیس",
        "TLBREAK": "Alborox-TLB · شکست خط روند",
        "TECHCLASSIC": "TECE · الگوی کلاسیک پیوتی",
    }.get(code, code or "SETUP")


def _event_timing_lines(event: dict, include_confirmed: bool = False) -> str:
    """Compact Persian timing block shared by Main and Win Rate templates."""
    def iran(value):
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=ZoneInfo("UTC"))
            return dt.astimezone(ZoneInfo("Asia/Tehran")).strftime("%m-%d • %H:%M")
        except Exception:
            return "—"
    _event_iran, duration, latency = _event_clock(event)
    rows = ["⏰️ <b>زمان‌ها — ایران</b>"]
    if include_confirmed:
        rows.append(f"🟢 Confirmed: <b>{iran(event.get('confirmed_at'))}</b>")
    rows.extend([
        f"🕛 رویداد بازار: <b>{iran(event.get('event_at'))}</b>",
        f"📨 ارسال ربات: <b>{datetime.now(ZoneInfo('Asia/Tehran')).strftime('%m-%d • %H:%M')}</b>",
        f"⏱ مدت پوزیشن: <b>{duration}</b>",
    ])
    if latency not in {"—", "0m 0s"}:
        rows.append(f"📡 تأخیر ارسال: <b>{latency}</b>")
    return "\n".join(rows)


def _tp_status_lines(event: dict) -> str:
    # r42 (Viva 09-26, «تا تی پی ۳ داریم … درصدهای خروج هم اشتباه زده»): the
    # status table shows the canonical THREE-pill ladder with its REAL exits
    # 60/20/20 — the old hardcoded five-row table was a lie on
    # both counts. The event's own weights win when the monitor sends them.
    hit = max(0, min(3, int(event.get("hit_index") or 0)))
    try:
        weights = [float(w) for w in (event.get("weights")
                                      or event.get("ladder_weights") or [])][:3]
    except Exception:
        weights = []
    if len(weights) < 3 or any(not (w >= 0) for w in weights):
        weights = list(EXIT_WEIGHTS)
    rows = []
    for i, weight in enumerate(weights, start=1):
        if i <= hit:
            rows.append(f"🎯 TP{i}  |  {weight:.0f}%  |  ✅️")
        else:
            rows.append(f"⏳ TP{i}  |  {weight:.0f}%  |  💰")
    return "\n".join(rows)


def _lifecycle_stop_state(event: dict) -> Tuple[bool, float, float]:
    """Return (protected, displayed stop, original stop) for every setup.

    The trade engine already persists the moved ``sl`` after TP.  Presentation
    must therefore use that authoritative lifecycle value on protected-exit
    cards instead of relabelling the immutable initial stop as if it were still
    active.  This helper is deliberately setup-agnostic and changes no detector
    or trade-management rule.
    """
    def _number(*keys: str) -> float:
        for key in keys:
            try:
                value = float(event.get(key) or 0)
            except (TypeError, ValueError):
                continue
            if value > 0:
                return value
        return 0.0

    original = _number("original_sl", "publish_original_sl")
    current = _number("current_trailing_sl", "new_sl", "sl", "stop")
    hit = int(event.get("hit_index") or 0)
    protected = bool(event.get("trailing_used")) or bool(
        hit > 0 and current > 0
        and (original <= 0 or abs(current - original) > 1e-9)
    )
    return protected, (current if protected else original or current), original


def send_tp1_event(signal: dict) -> int:
    """Legacy results-channel TP mirror, retained for reversible full mode."""
    if not intermediate_results_enabled(signal):
        return 0
    event_key = str(signal.get("event") or "")
    if not event_key.startswith("TP") or not _published_lifecycle_event(signal):
        return 0
    sid = str(signal.get("signal_id") or "")
    stage = event_key.lower()
    file_id = _stage_file_id(sid, stage, signal)
    if not file_id:
        print(f"Results TP blocked {sid}/{stage}: owner artifact missing/mismatched")
        return 0
    target = CHAT_ID_RESULTS or CHAT_ID_ADMIN
    link_id = _exact_event_message_id(
        sid, event_key,
        int(signal.get("pro_event_message_id")
            or signal.get("first_tp_message_id")
            or signal.get("pro_message_id") or 0),
    )
    link = _telegram_message_link(CHAT_ID_EXECUTION or CHAT_ID_ADMIN, link_id)
    code = _e(signal.get("public_code") or sid)
    code_line = (f'<a href="{link}">🆔 <code>{code}</code></a>'
                 if link else f"🆔 <code>{code}</code>")
    setup = _setup_display(signal.get("source") or signal.get("strategy_fa"))
    text = (
        f"🎯 <b>{_e(event_key)} HIT</b>   {code_line}\n\n"
        f"🏷 <b>{_e(setup)}</b>\n\n"
        f"🏦 <b>{_e(signal['symbol'])}</b> • {_e(signal.get('trigger_timeframe') or signal.get('style', ''))} • {_e(signal.get('style',''))} • {_e(signal.get('direction',''))}\n\n"
        f"━━━━━━━━━━━━━━━━━━\n{_event_timing_lines(signal, include_confirmed=True)}\n"
        f"━━━━━━━━━━━━━━━━━━\n🔰 Entry: <b>{_price(float(signal.get('entry') or 0))}</b>\n"
        f"⭕️ First Stop: <b>{_price(float(signal.get('original_sl') or 0))}</b>\n"
        f"📈 Live Price: <b>{_price(float(signal.get('live_price') or 0))}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n📊 <b>جزئیات این پله</b>\n\n"
        f"• حجم بسته‌شده: <b>{float(signal.get('weight', 0)):.0f}%</b>\n\n"
        f"• حرکت قیمت: <b>{float(signal.get('leg_price_move_pct', 0)):+.2f}%</b>\n\n"
        f"• سود پله: <b>${float(signal.get('leg_profit_usd', 0)):+.2f}</b>\n\n"
        f"• بازده پله با اهرم: <b>{float(signal.get('leg_full_roi_pct', 0)):+.2f}%</b>\n\n"
        f"• اثر بر کل مارجین: <b>{float(signal.get('leg_margin_roi_pct', 0)):+.2f}%</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n💼 مارجین: <b>${float(signal.get('margin') or 0):.2f}</b>    ⚙️ اهرم: <b>{int(signal.get('leverage') or 1)}x</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n🔒 Trailing SL جدید: <b>{_price(float(signal.get('new_sl') or signal.get('sl') or 0))}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n📌 <b>VIVAMON-Labs-Pro</b>"
    )
    if not _stage_delivered(sid, stage, "results", target):
        send_signal_separator(target)
    _photo, tp_mid = _post_stage_chart_then_text(
        sid, stage, "results", None, text, target,
        label=_chart_label(symbol=str(signal.get("symbol") or ""),
                           code=str(signal.get("public_code") or ""),
                           title_fa=f"هدف {event_key[2:]} زده شد"),
        file_id=file_id)
    tp_mid = int(tp_mid or 0)
    if not tp_mid:
        return 0
    try:
        tf_channel_mark_hit(str(signal.get("public_code") or ""),
                            stage, target, tp_mid, f"{event_key} HIT")
    except Exception as exc:
        print(f"TF-channel tick skipped ({event_key}): {exc}")
    return tp_mid

def send_stop_event_to_results(event: dict, pro_mid: int) -> int:
    """Legacy results-channel stop mirror, retained for reversible full mode."""
    if not intermediate_results_enabled(event):
        return 0
    kind = str(event.get("event") or "")
    if kind not in {"TRAIL_STOP", "STOP"}:
        return 0
    sid = str(event.get("signal_id") or "")
    file_id = _stage_file_id(sid, "stop", event)
    if not file_id:
        print(f"Results stop blocked {sid}: owner artifact missing/mismatched")
        return 0
    target = CHAT_ID_RESULTS or CHAT_ID_ADMIN
    code = _e(event.get("public_code") or sid)
    main_link = _telegram_message_link(CHAT_ID_EXECUTION or CHAT_ID_ADMIN,
                                       int(pro_mid or 0))
    code_line = (f'<a href="{main_link}">🆔 <code>{code}</code></a>'
                 if main_link else f"🆔 <code>{code}</code>")
    setup = _setup_display(event.get("source") or event.get("strategy_fa"))
    hit = int(event.get("hit_index") or 0)
    trailed, displayed_sl, _original_sl = _lifecycle_stop_state(event)
    title = (f"🔐 TP{hit} HIT • خروجِ محافظت‌شده باقی‌مانده"
             if trailed else "⛔ STOP LOSS HIT")
    stop_line = (
        f"🔒 Trailing Stop: <b>{_price(displayed_sl)}</b>"
        if trailed else f"⭕️ First Stop: <b>{_price(displayed_sl)}</b>"
    )
    text = (
        f"{title}   {code_line}\n\n"
        f"🏷 <b>{_e(setup)}</b>\n\n"
        f"🏦 <b>{_e(event.get('symbol'))}</b> • {_e(event.get('trigger_timeframe') or event.get('style'))} • "
        f"{_e(event.get('style'))} • {_e(event.get('direction'))}\n\n"
        f"━━━━━━━━━━━━━━━━━━\n{_event_timing_lines(event)}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🔰 Entry: <b>{_price(float(event.get('entry') or 0))}</b>\n"
        f"{stop_line}\n"
        f"📍 استاپِ اجراشده: <b>{_price(float(event.get('stop') or event.get('sl') or 0))}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"• سود/ضرر تجمعی: <b>${float(event.get('realized_profit_usd', 0)):+.2f}</b>\n\n"
        f"• اثر نهایی بر کل مارجین: <b>{float(event.get('realized_margin_roi_pct', 0)):+.2f}%</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n📌 <b>VIVAMON-Labs-Pro</b>"
    )
    if not _stage_delivered(sid, "stop", "results", target):
        send_signal_separator(target)
    _photo, stop_mid = _post_stage_chart_then_text(
        sid, "stop", "results", None, text, target,
        label=_chart_label(symbol=str(event.get("symbol") or ""),
                           code=str(event.get("public_code") or ""),
                           title_fa="استاپ / تریل"),
        file_id=file_id)
    stop_mid = int(stop_mid or 0)
    if not stop_mid:
        return 0
    try:
        tf_channel_mark_hit(str(event.get("public_code") or ""),
                            "trail_stop" if trailed else "stop",
                            target, stop_mid,
                            "خروج با استاپ" if not trailed
                            else f"خروج محافظت‌شده TP{hit}",
                            stop_price=displayed_sl)
    except Exception as exc:
        print(f"TF-channel stop tick skipped: {exc}")
    return stop_mid

def _final_lifecycle_anchor(event: dict) -> int:
    """Anchor every FINAL package to this position's exact Confirmed receipt.

    TP and stop cards keep their own ladder chain, but the owner's explicit
    contract is unambiguous: both WIN and LOSS final summaries reply directly
    to Confirmed—not to the last TP and not to Stop.
    """
    signal_id = str(event.get("signal_id") or "")
    return _exact_event_message_id(
        signal_id, "CONFIRMED", int(event.get("pro_message_id") or 0))


def send_no_fill_event(event: dict) -> bool:
    """Close an untouched confirmed scenario without creating a trade result."""
    if str(event.get("event") or "") != "NO_FILL":
        return False
    target = CHAT_ID_EXECUTION or CHAT_ID_ADMIN
    reply_id = _exact_event_message_id(
        str(event.get("signal_id") or ""), "CONFIRMED", int(event.get("pro_message_id") or 0)
    ) or None
    code = _e(event.get("public_code") or event.get("signal_id"))
    reason = "کندل ورود و استاپ هم‌زمان بود؛ ترتیب اجرا از OHLC قابل اثبات نیست." if event.get("reason") == "AMBIGUOUS_ENTRY_STOP_SAME_CANDLE" else "قیمت در مهلت تعیین‌شده به Entry نرسید."
    return bool(send_message(
        f"⚪ <b>NO FILL • NO TRADE</b> • <code>{code}</code>\n\n"
        f"🪙 {_e(event.get('symbol'))} • {_e(event.get('trigger_timeframe') or event.get('style'))}\n"
        f"🎯 Entry: <b>{_price(float(event.get('entry') or 0))}</b>\n"
        f"📌 {reason}\n"
        f"این سناریو Cancelled شد؛ <b>نه Win است، نه Loss و در Win Rate حساب نمی‌شود.</b>",
        target, reply_to_message_id=reply_id
    ))


def _event_ts(value) -> Optional[pd.Timestamp]:
    """Parse a stored event/candidate timestamp into naive UTC."""
    if not value:
        return None
    try:
        _t = pd.Timestamp(str(value))
    except Exception:
        return None
    try:
        if _t.tzinfo is not None:
            _t = _t.tz_convert("UTC").tz_localize(None)
    except Exception:
        pass
    return _t


def _tool_band(candidate: SignalCandidate) -> tuple[float, float]:
    """(bottom, top) of the immutable drawn Long/Short tool.

    The band uses the frozen initial stop and the exact canonical TP3—not a
    mutable trailing stop or the legacy scalar TP pair.
    """
    targets, _weights = _render_ladder_plan(candidate)
    entry = float(getattr(candidate, "planned_entry", 0) or 0)
    sl = _initial_tool_stop(candidate)
    levels = [x for x in [entry, *targets] if float(x or 0) > 0]
    if not levels:
        return 0.0, 0.0
    if str(getattr(candidate, "direction", "LONG")).upper() == "LONG":
        return (min([entry, sl] if sl > 0 else [entry]), max(levels))
    return (min(levels), max([entry, sl] if sl > 0 else [entry]))


def _is_spot_position_tool(candidate: SignalCandidate) -> bool:
    md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
    market = str(md.get("market") or getattr(candidate, "market", "") or "").upper()
    return bool(md.get("is_spot") or market == "SPOT")


def _target_event(candidate: SignalCandidate) -> str:
    md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
    return str(md.get("target_event") or "").strip().upper()


def _position_open_after_event(candidate: SignalCandidate) -> bool:
    """Whether executable weight remains open after the represented event."""
    md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
    event = _target_event(candidate)
    if event in {"STOP", "TRAIL_STOP", "CLOSED", "LADDER_COMPLETE", "NO_FILL"}:
        return False
    if str(getattr(candidate, "status", "") or "").upper() in {
            "CLOSED", "CANCELLED", "VOID", "EXPIRED"}:
        return False
    ladder = md.get("target_ladder") if isinstance(md.get("target_ladder"), dict) else {}
    if ladder.get("closed"):
        return False
    targets = list(ladder.get("targets") or [])
    weights = [float(value) for value in (ladder.get("weights") or [])]
    hit = int(ladder.get("hit_index") or md.get("hit_index") or 0)
    if targets and hit >= len(targets):
        return False
    if weights and sum(weights[:max(0, hit)]) >= 100.0 - 1e-9:
        return False
    return True


def _temporal_escape_count(candidate: SignalCandidate,
                           frame: Optional[pd.DataFrame], *,
                           cutoff: Optional[pd.Timestamp] = None,
                           strict_cutoff: bool = False) -> int:
    """Count closed trigger candles whose OPEN is at/after the right boundary."""
    _left, right = tool_time_anchors(candidate, persist=False)
    if right is None or frame is None or getattr(frame, "empty", True):
        return 0
    out = 0
    for _, row in frame.iterrows():
        ts = _event_ts(row.get("timestamp"))
        if ts is None or ts < right:
            continue
        if cutoff is not None:
            if strict_cutoff and ts >= cutoff:
                continue
            if not strict_cutoff and ts > cutoff:
                continue
        out += 1
    return out


def _tool_escape(candidate: SignalCandidate, frame: Optional[pd.DataFrame],
                 now: Optional[pd.Timestamp] = None) -> int:
    """Count temporal escapes on a CLOSED trigger tape.

    Price is intentionally absent: TP, initial-stop and trailing-stop wicks
    inside the horizontal span never authorize a timeframe change.  ``now`` is
    API compatibility only; without candle evidence the answer is always zero.
    Event charts are capped at their own market candle so a delayed render
    cannot retroactively move an in-span TP/Stop to 2H.
    """
    _ = now
    md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
    event_at = _event_ts(md.get("target_event_at"))
    return _temporal_escape_count(candidate, frame, cutoff=event_at)


def _pick_view_tf(candidate: SignalCandidate, now: Optional[pd.Timestamp] = None, step: int = 0) -> str:
    """Return the authorized display transition (supports 30m→1h→2h chain)."""
    _ = now
    base = str(candidate.trigger_timeframe or "15m").lower()
    ladder = LIFECYCLE_VIEW_LADDER.get(base) or []
    if step < len(ladder):
        return str(ladder[step])
    return base


def _escape_note(base: str, view: str, escaped: int) -> str:
    """Short message explanation; never painted over chart candles."""
    return (
        f"🕒 پس از بسته‌شدن {_fa_num(int(escaped))} کندل بیرون لبهٔ زمانی ابزار، "
        f"این پوزیشن در تایم فریم {_TF_FA.get(view, view.upper())} نمایش داده "
        f"شده است (تایم تریگر: {_TF_FA.get(base, base.upper())}).\n"
        "ابزار از کندلِ شامل دقیقهٔ تأیید شروع می‌شود و تعداد کندل‌های عرض آن "
        "حفظ شده؛ قیمت دقیق ورود، استاپ اولیه و TPها جابه‌جا نشده‌اند."
    )


def _lifecycle_view_plan(candidate: SignalCandidate,
                         now: Optional[pd.Timestamp] = None,
                         frame: Optional[pd.DataFrame] = None) -> tuple[str, int, str]:
    """Return ``(view_tf, escaped_closed_candles, note_fa)``.

    This policy belongs only to futures TECHCLASSIC/ALBROX/TLBREAK/PINVAL tools.
    It is temporal-only and has one possible transition (1H→2H).  A terminal
    event on the first outside candle stays on Trigger TF because the position
    did not remain open after that candle.  If an earlier outside candle closed
    while it was still open, later final artifacts retain the authorized 2H
    view.  A missing tape never falls back to the wall clock.
    """
    from database.repository_v7 import TF_MINUTES
    base = str(candidate.trigger_timeframe or "15m").lower()
    if base not in TF_MINUTES:
        return str(candidate.trigger_timeframe or "15m"), 0, ""
    setup = str(getattr(candidate, "setup_code", "") or "").upper()
    if (_is_spot_position_tool(candidate)
            or setup not in POSITION_TOOL_TIME_STEP_SETUPS
            or base not in LIFECYCLE_VIEW_LADDER):
        return base, 0, ""
    try:
        escaped = int(_tool_escape(candidate, frame, now=now))
    except Exception:
        escaped = 0
    if escaped < 1:
        return base, 0, ""

    if not _position_open_after_event(candidate):
        md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
        event_at = _event_ts(md.get("target_event_at"))
        if event_at is None:
            return base, 0, ""
        prior = _temporal_escape_count(
            candidate, frame, cutoff=event_at, strict_cutoff=True)
        if prior < 1:
            return base, 0, ""
        escaped = int(prior)

    # Multi-step chain: 30m→1h→2h when tape has run far beyond the tool.
    # We pick the highest view that still keeps the *first* escape inside
    # the wider tool (owner: long signals must eventually show in higher TF
    # but the confirmation candle stays the first inside the tool).
    views = LIFECYCLE_VIEW_LADDER.get(base) or []
    view = base
    for idx, cand_view in enumerate(views):
        # Only promote if tape has actually escaped the *current* view's
        # right edge as well; otherwise keep the earlier promotion.
        if idx == 0:
            # First promotion already qualified by escaped>=1 on base
            view = cand_view
        else:
            # Check escape against the *previous* promoted view's right
            prev_view = views[idx - 1]
            prev_left, prev_right = tool_time_anchors(candidate, persist=False, display_tf=prev_view)
            if prev_right is None or frame is None or getattr(frame, "empty", True):
                break
            # Re-count escapes on prev_view's geometry — if still >=1, go wider
            try:
                esc2 = _temporal_escape_count(
                    type("Tmp", (), {"metadata": candidate.metadata, "trigger_timeframe": prev_view})(),  # type: ignore
                    frame)
                # Fallback: use direct right comparison
                if esc2 < 1:
                    break
            except Exception:
                break
            view = cand_view
        # Only one-step promotion per lifecycle call is enough for now;
        # deeper chain will be taken on the *next* lifecycle render when
        # tape has grown further.  Keep single-step semantics to avoid
        # jumping 30m directly to 2h on a 7h old position.
        break
    if view == base:
        # Fallback to legacy single-step helper for 1h base
        view = _pick_view_tf(candidate, now=now)
        if view == base:
            return base, 0, ""
    return view, escaped, _escape_note(base, view, escaped)


def _materialize_lifecycle_event_snapshot(
        candidate: SignalCandidate, frame: pd.DataFrame, event: dict
) -> Optional[pd.DataFrame]:
    """Append one atomic event quote as the chart's youngest candle.

    Lifecycle TP/stop events are decided from a ticker (or a closed monitor
    candle), while the display frame is fetched independently.  The old path
    dropped the forming bucket and then stamped wall-clock time on its stale
    close: DOT TP1 carried 0.6602 in Telegram but 0.6449 in the chart.  This
    function makes the event payload the single owner of both dimensions.

    Only candles fully closed before ``event_at`` remain.  A deterministic
    quote candle is appended at that exact instant, with its close equal to the
    exact event price.  It contains no post-event market data and survives
    outbox retries byte-for-byte through the stage-artifact receipt.
    """
    if frame is None or getattr(frame, "empty", True):
        return None
    try:
        price = float((event or {}).get("live_price") or 0.0)
    except (TypeError, ValueError):
        price = 0.0
    observed = _event_ts((event or {}).get("event_at"))
    if (price <= 0 or not math.isfinite(price) or observed is None
            or pd.isna(observed)):
        return None
    work = frame.copy(deep=True)
    if "timestamp" not in work.columns or "close" not in work.columns:
        return None
    tf = str((candidate.metadata or {}).get("chart_view_tf")
             or candidate.trigger_timeframe or "15m").lower()
    seconds = max(60, int(_tf_minutes(tf)) * 60)
    stamps = pd.to_datetime(work["timestamp"], utc=True, errors="coerce")
    observed_utc = pd.Timestamp(observed).tz_localize("UTC")
    # Keep only buckets that had fully closed by the quote. The forming venue
    # row can contain data a retry fetched *after* the event, so it is never an
    # admissible source for this immutable stage candle.
    closed_mask = stamps.notna() & (
        stamps + pd.to_timedelta(seconds, unit="s") <= observed_utc)
    base = work.loc[closed_mask].copy()
    # Ourbit/native kline timestamps are bucket opens.  If no row can be proven
    # fully closed before the event, fail closed: using a merely earlier bucket
    # could import a close fetched *after* the event and corrupt the synthetic
    # candle's open/high/low provenance.
    if base.empty:
        return None
    previous_close = float(pd.to_numeric(base["close"], errors="coerce").iloc[-1])
    if previous_close <= 0 or not math.isfinite(previous_close):
        return None

    first_ts = pd.Timestamp(work["timestamp"].dropna().iloc[0])
    event_stamp = pd.Timestamp(observed)
    if first_ts.tzinfo is not None:
        event_stamp = event_stamp.tz_localize("UTC")
    row = {column: np.nan for column in work.columns}
    row.update({
        "timestamp": event_stamp,
        "open": previous_close,
        "high": max(previous_close, price),
        "low": min(previous_close, price),
        "close": price,
    })
    if "volume" in row:
        row["volume"] = 0.0
    if "turnover" in row:
        row["turnover"] = 0.0
    out = pd.concat([base, pd.DataFrame([row], columns=work.columns)],
                    ignore_index=True)
    out.attrs.update(getattr(frame, "attrs", {}) or {})

    md = candidate.metadata if isinstance(candidate.metadata, dict) else {}
    candidate.metadata = md
    source = str((event or {}).get("price_source") or (
        "MONITOR_CLOSED_CANDLE" if (event or {}).get("monitor_tf")
        else "REALTIME_VENUE_TICKER"))
    md.update({
        "chart_snapshot_schema": "ATOMIC_EVENT_QUOTE_V2",
        "chart_snapshot_price": price,
        "chart_snapshot_at": observed_utc.isoformat(),
        "chart_snapshot_source": source,
        "chart_snapshot_event": str((event or {}).get("event") or ""),
    })
    return out


def _lifecycle_chart_frame(candidate: SignalCandidate, levels: list[float],
                           now: Optional[pd.Timestamp] = None,
                           allow_higher_tf: bool = False,
                           event: Optional[dict] = None) -> Optional[pd.DataFrame]:
    """Fetch the stage tape without changing the signal's native timeframe.

    The fetched trigger tape includes its forming last candle for the picture;
    only the closed prefix may authorize the sole temporal 1H→2H display step.
    TP/Stop price contact never authorizes that step.
    """
    from data.fetcher import get_klines
    from database.repository_v7 import TF_MINUTES
    base = str(candidate.trigger_timeframe or "15m").lower()
    # The trigger tape is ALWAYS fetched: it is what tells us whether price is
    # still inside the tool.  A lifecycle event gets one uncached fetch (events
    # are rare); if the venue is unavailable, the cached history is sufficient
    # because the exact event quote is appended below from the durable outbox.
    def _fetch(tf: str):
        if event:
            try:
                fresh = get_klines(candidate.symbol, tf, _chart_fetch_size(tf),
                                   closed_only=False, use_cache=False)
                if fresh is not None and not getattr(fresh, "empty", True):
                    return fresh
            except Exception:
                pass
        try:
            return get_klines(candidate.symbol, tf, _chart_fetch_size(tf),
                              closed_only=False, use_cache=True)
        except Exception:
            return None

    # r53: fetch the DICTATED count — spot monitors on 12h/3d/1w must get
    # CryptoCove-depth update charts, not a blind 180-bar span.
    frame = _fetch(base)
    if frame is None or getattr(frame, "empty", True):
        return None
    if not allow_higher_tf:
        candidate.metadata["chart_view_tf"] = base
        candidate.metadata["chart_view_escaped"] = 0
        candidate.metadata["chart_view_note"] = ""
        candidate.metadata["chart_tf_scale"] = 1.0
        return (_materialize_lifecycle_event_snapshot(candidate, frame, event)
                if event else frame)
    # get_klines(..., closed_only=False) deliberately includes the currently
    # forming row.  It remains visible in the chart but can never be the
    # "first fully closed candle" that changes the display timeframe.
    closed_tape = (frame.iloc[:-1].copy() if len(frame) > 1
                   else frame.iloc[0:0].copy())
    view, escaped, note = _lifecycle_view_plan(
        candidate, now=now, frame=closed_tape)
    if view != base:
        _stepped = _fetch(view)
        if _stepped is not None and not getattr(_stepped, "empty", True):
            frame = _stepped
        else:
            # venue cannot serve that frame (or it has no tape yet): stay on
            # the trigger TF WITHOUT the note — honest degradation, never a stall
            view, escaped, note = base, 0, ""
    candidate.metadata["chart_view_tf"] = view
    candidate.metadata["chart_view_escaped"] = int(escaped)
    candidate.metadata["chart_view_note"] = note
    m_base = float(TF_MINUTES.get(base, 15) or 15)
    m_view = float(TF_MINUTES.get(view, m_base) or m_base)
    candidate.metadata["chart_tf_scale"] = (m_base / m_view) if m_view else 1.0
    return (_materialize_lifecycle_event_snapshot(candidate, frame, event)
            if event else frame)


def _is_ladder_exit_sent(signal_id: str) -> bool:
    if not signal_id:
        return False
    try:
        from database.bot_kv import get_json
        return bool(get_json(f"ladder_exit_sent:{signal_id}"))
    except Exception:
        return False


def _mark_ladder_exit_sent(signal_id: str) -> None:
    if not signal_id:
        return
    try:
        from database.bot_kv import set_json
        set_json(f"ladder_exit_sent:{signal_id}", True)
    except Exception:
        pass



def _final_stage_artifact(event: dict):
    """Materialize the sole FINAL chart once, independent of its destination."""
    sid = str(event.get("signal_id") or "")
    file_id = _stage_file_id(sid, "final", event)
    # A retry/mirror with an existing immutable Telegram identity must not load
    # a candidate or fetch tape merely to resend that exact artifact.
    if file_id:
        return None, None, str(file_id)
    candidate = _event_chart_candidate(event)
    chart = None
    if not file_id:
        ladder = (candidate.metadata or {}).get("target_ladder") or {}
        frame = _lifecycle_chart_frame(
            candidate,
            [candidate.planned_entry, candidate.sl,
             *(ladder.get("targets") or []),
             (candidate.metadata or {}).get("current_trailing_sl", 0)],
            allow_higher_tf=True,
            event=event,
        )
        if frame is not None:
            chart, file_id = _stage_chart(
                candidate, "final", frame, confirmed=True,
                live_snapshot=True)
    return candidate, chart, str(file_id or "")

def send_trade_close_event(event: dict) -> int:
    """Legacy main-channel FINAL package; disabled by the cost-saver profile."""
    if not final_to_main_enabled(event):
        return 0
    if (str(event.get("event") or "") != "CLOSED"
            or str(event.get("result") or "") not in {"WIN", "LOSS"}
            or not _published_lifecycle_event(event)):
        return 0
    sid = str(event.get("signal_id") or "")
    target = CHAT_ID_EXECUTION or CHAT_ID_ADMIN
    reply_id = _final_lifecycle_anchor(event) or None
    result = str(event.get("result") or "")
    emoji = "✅" if result == "WIN" else "❌"
    code = _e(event.get("public_code") or sid)
    setup = _setup_display(event.get("source") or event.get("strategy_fa"))
    hit = int(event.get("hit_index") or 0)
    trailed, displayed_sl, _original_sl = _lifecycle_stop_state(event)
    target_count = len(event.get("targets") or []) or 3
    smart = str(event.get("close_reason") or "") == "SMART_EXIT"
    exit_kind = ("خروج هوشمند — تأیید بازگشت در تایم مانیتور" if smart else
                 (f"هر {target_count} پله" if hit >= target_count else
                  (f"TP{hit} + خروجِ محافظت‌شده با استاپ تریل‌شده" if trailed
                   else (f"TP{hit} + خروجِ محافظت‌شده" if hit and result == "WIN"
                         else "استاپ ابتدایی"))))
    reasons = list(event.get("exit_reasons_fa") or [])
    why = ("🧠 علت خروج هوشمند (روی کندل بستهٔ تایم مانیتور):\n"
           + "\n".join(f"• {_e(r)}" for r in reasons) + "\n\n") \
        if smart and reasons else ""
    result_fa = {"WIN": "برد ✅", "LOSS": "باخت ❌"}.get(result,
                                                            "بدون معامله ⚪")
    stop_line = (
        f"🔒 استاپ تریلینگ: <b>{_price(displayed_sl)}</b>"
        if trailed else f"⭕️ استاپ ابتدایی: <b>{_price(displayed_sl)}</b>"
    )
    text = (
        f"{emoji} <b>نتیجه نهایی پوزیشن</b>   🆔 <code>{code}</code>\n\n"
        f"🏷 <b>{_e(setup)}</b>\n\n"
        f"🏦 {_e(event.get('symbol'))} • {_e(event.get('trigger_timeframe') or event.get('style'))} • {_e(event.get('style'))} • {_e(event.get('direction'))}\n\n"
        f"━━━━━━━━━━━━━━━━━━\n{_event_timing_lines(event, include_confirmed=True)}\n"
        f"━━━━━━━━━━━━━━━━━━\n🔰 ورود: <b>{_price(float(event.get('entry') or 0))}</b>\n"
        f"{stop_line}\n"
        f"📈 قیمت زنده/خروج: <b>{_price(float(event.get('live_price') or 0))}</b>\n"
        f"🏁 TPهای زده‌شده: <b>{hit}/{target_count}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n📌 نوع خروج: <b>{exit_kind}</b>\n\n"
        f"{why}"
        f"• سود/ضرر نهایی: <b>${float(event.get('profit_usd') or 0):+.2f}</b>\n\n"
        f"• بازده قیمت: <b>{float(event.get('pnl') or 0):+.2f}%</b>\n\n"
        f"• اثر نهایی بر کل مارجین: <b>{float(event.get('margin_roi_pct') or 0):+.2f}%</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n📍 نتیجه: <b>{result_fa}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n📌 <b>VIVAMON-Labs-Pro</b>"
    )

    candidate = _event_chart_candidate(event)
    file_id = _stage_file_id(sid, "final", event)
    chart = None
    if not file_id:
        ladder = (candidate.metadata or {}).get("target_ladder") or {}
        frame = _lifecycle_chart_frame(
            candidate,
            [candidate.planned_entry, candidate.sl,
             *(ladder.get("targets") or []),
             (candidate.metadata or {}).get("current_trailing_sl", 0)],
            allow_higher_tf=True, event=event)
        if frame is not None:
            chart, file_id = _stage_chart(candidate, "final", frame,
                                          confirmed=True, live_snapshot=True)
    if not chart and not file_id:
        print(f"Final chart blocked {sid}: immutable artifact unavailable")
        return 0
    view_note = str(((candidate.metadata if candidate else {}) or {}).get(
        "chart_view_note") or "")
    if view_note:
        text = text.replace("📌 <b>VIVAMON-Labs-Pro</b>",
                            f"{view_note}\n📌 <b>VIVAMON-Labs-Pro</b>")
    photo_mid, text_mid = _post_stage_chart_then_text(
        sid, "final", "execution", chart, text, target,
        reply_to=reply_id,
        label=_chart_label(symbol=str(event.get("symbol") or ""),
                           code=str(event.get("public_code") or ""),
                           title_fa="نتیجه نهایی پوزیشن"),
        file_id=file_id)
    mid = int(text_mid or 0)
    if not mid:
        return 0
    file_id = file_id or _stage_file_id(sid, "final", event)
    if journal_enabled(event) and CHAT_ID_VIVA_SIGNALS:
        main_link = _telegram_message_link(str(target), mid)
        mirror_mid = _sig_mirror(
            str(event.get("public_code") or ""), "result", text,
            None if file_id else chart,
            reply_kind="confirmed",
            link=main_link, link_text="🔗 همین پیام در کانال اصلی",
            file_id=file_id, signal_id=sid, stage="final", subject=event)
        if not mirror_mid:
            return 0
    return mid

def build_weekly_results_digest() -> str:
    """PROP-3 (Viva 09-16 approved, verbatim): «هر جمعه تعداد پوزیشنهای هر
    ستاپ و وین و لوز و درصد هر کدوم و سود و ضرر دلاری هر کدوم رو در یک پیام
    بده با خط کشی و ایموجی و شیک و تر و تمیز» — ONE chic message, per-setup
    rows + an overall total, from the closed-results ledger of the last
    seven days (Tehran week boundary)."""
    from datetime import datetime, timezone, timedelta
    from database.db import get_recent_signals
    teh = timezone(timedelta(hours=3, minutes=30))
    now = datetime.now(teh)
    week_ago = now - timedelta(days=7)
    groups: dict = {}
    tot = {"n": 0, "w": 0, "l": 0, "usd": 0.0}
    for sig in get_recent_signals(600):
        closed = str(sig.get("closed_at") or "")
        if not closed:
            continue
        try:
            dt = datetime.fromisoformat(closed.replace("Z", "+00:00"))
        except Exception:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if dt < week_ago:
            continue
        res = str(sig.get("result") or "").upper()
        if res not in ("WIN", "LOSS"):
            continue
        usd = (float(sig.get("margin_usd") or 0) * float(sig.get("leverage") or 1)
               * float(sig.get("pnl_pct") or 0) / 100.0)
        g = groups.setdefault(str(sig.get("source") or "?"),
                              {"n": 0, "w": 0, "l": 0, "usd": 0.0})
        for bucket in (g, tot):
            bucket["n"] += 1
            bucket["usd"] += usd
            bucket["w" if res == "WIN" else "l"] += 1
    lines = ["📊 <b>گزارش هفتگی نتایج ستاپ‌ها</b>",
             f"🗓 هفتهٔ منتهی به {now.strftime('%Y/%m/%d')} (تهران)",
             VIVA_SEP]
    if not groups:
        lines.append("• این هفته نتیجهٔ بسته‌شده‌ای ثبت نشده است؛ هفتهٔ بعد در خدمتیم.")
    for code, g in sorted(groups.items(), key=lambda kv: (-kv[1]["n"], kv[0])):
        wr = (100.0 * g["w"] / g["n"]) if g["n"] else 0.0
        lines += [f"• <b>{_setup_display(code)}</b>",
                  f"   🔢 تعداد پوزیشن: {g['n']} | ✅ برد: {g['w']} | ❌ باخت: {g['l']}",
                  f"   🎯 وین‌ریت: <b>{wr:.0f}٪</b> | 💵 سود/ضرر: <b>{g['usd']:+.2f}$</b>",
                  VIVA_SEP_ITEM]
    wr_tot = (100.0 * tot["w"] / tot["n"]) if tot["n"] else 0.0
    lines += [VIVA_SEP,
              "🧮 <b>جمع کل هفته</b>",
              f"• 🔢 {tot['n']} پوزیشن | ✅ {tot['w']} | ❌ {tot['l']} | 🎯 وین‌ریت <b>{wr_tot:.0f}٪</b>",
              f"• 💵 سود/ضرر دلاری کل: <b>{tot['usd']:+.2f}$</b>",
              "━━━━━━━━━━━━━━━━━━",
              "📌 <b>VIVAMON-Labs-Pro</b>"]
    return "\n".join(lines)


def send_weekly_results_digest() -> int:
    """Friday digest to the results ledger channel AND the clean journal
    (VIVA-MON-SIGNALS); the main channel stays untouched per «کیفیت کانال
    اصلی همین بمونه»."""
    text = build_weekly_results_digest()
    mid = 0
    chats = [CHAT_ID_RESULTS]
    if journal_enabled() and CHAT_ID_VIVA_SIGNALS:
        chats.append(CHAT_ID_VIVA_SIGNALS)
    for chat in chats:
        if chat:
            try:
                send_signal_separator(chat)
                mid = int(send_message(text, chat) or 0) or mid
            except Exception as exc:
                print(f"weekly digest warning {chat}: {exc}")
    return mid


def send_trade_result(event: dict) -> int:
    """Mirror the final result with the exact FINAL-stage artifact."""
    result = str(event.get("result") or "")
    if (event.get("event") != "CLOSED" or result not in {"WIN", "LOSS"}
            or not _published_lifecycle_event(event)):
        return 0
    sid = str(event.get("signal_id") or "")
    candidate, chart, file_id = _final_stage_artifact(event)
    if not chart and not file_id:
        print(f"Results final blocked {sid}: immutable artifact unavailable")
        return 0
    target = CHAT_ID_RESULTS or CHAT_ID_ADMIN
    emoji = "✅" if result == "WIN" else "❌"
    anchor_mid = _final_lifecycle_anchor(event)
    link = _telegram_message_link(CHAT_ID_EXECUTION or CHAT_ID_ADMIN,
                                  anchor_mid)
    code = _e(event.get("public_code") or sid)
    link_line = (f'<a href="{link}">🆔 <code>{code}</code></a>\n'
                 if link else f"🆔 <code>{code}</code>\n")
    setup = _setup_display(event.get("source") or event.get("strategy_fa"))
    target_count = len(event.get("targets") or []) or 3
    trailed, displayed_sl, _original_sl = _lifecycle_stop_state(event)
    stop_line = (
        f"🔒 Trailing Stop: <b>{_price(displayed_sl)}</b>"
        if trailed else f"⭕️ First Stop: <b>{_price(displayed_sl)}</b>"
    )
    text = (
        f"{emoji} <b>نتیجه نهایی پوزیشن</b>   {link_line}\n"
        f"🏷 <b>{_e(setup)}</b>\n\n"
        f"🏦 <b>{_e(event.get('symbol'))}</b> • {_e(event.get('trigger_timeframe') or event.get('style', ''))} • {_e(event.get('style', ''))} • {_e(event.get('direction',''))}\n\n"
        f"━━━━━━━━━━━━━━━━━━\n{_event_timing_lines(event, include_confirmed=True)}\n"
        f"━━━━━━━━━━━━━━━━━━\n🔰 Entry: <b>{_price(float(event.get('entry') or 0))}</b>\n"
        f"{stop_line}\n"
        f"📈 Live / Exit Price: <b>{_price(float(event.get('live_price') or 0))}</b>\n"
        f"🏁 TPهای زده‌شده: <b>{int(event.get('hit_index') or 0)}/{target_count}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n📊 <b>نتیجه نهایی</b>\n\n"
        f"• سود/ضرر نهایی: <b>${float(event.get('profit_usd', 0)):+.2f}</b>\n\n"
        f"• بازده قیمت: <b>{float(event.get('pnl', 0)):+.2f}%</b>\n\n"
        f"• اثر نهایی بر کل مارجین: <b>{float(event.get('margin_roi_pct') or 0):+.2f}%</b>\n\n"
        f"📍 نتیجه: <b>{_e(result)}</b>\n"
        f"━━━━━━━━━━━━━━━━━━\n📌 <b>VIVAMON-Labs-Pro</b>"
    )
    view_note = str(((candidate.metadata if candidate else {}) or {}).get(
        "chart_view_note") or "")
    if view_note:
        text = text.replace("📌 <b>VIVAMON-Labs-Pro</b>",
                            f"{view_note}\n📌 <b>VIVAMON-Labs-Pro</b>")
    if (public_separators_enabled(event)
            and not _stage_delivered(sid, "final", "results", target)):
        send_signal_separator(target)
    _photo, result_mid = _post_stage_chart_then_text(
        sid, "final", "results", chart, text, target,
        label=_chart_label(symbol=str(event.get("symbol") or ""),
                           code=str(event.get("public_code") or ""),
                           title_fa="نتیجه نهایی پوزیشن"),
        file_id=file_id)
    result_mid = int(result_mid or 0)
    if not result_mid:
        return 0
    if setup_status_edits_enabled(event):
        try:
            tf_channel_mark_hit(str(event.get("public_code") or ""), "final",
                                target, result_mid, f"نتیجه نهایی {result}",
                                stop_price=displayed_sl if trailed else 0.0,
                                results_photo_mid=int(_photo or 0))
        except Exception as exc:
            print(f"TF-channel final-link refresh skipped: {exc}")
    return result_mid

def send_startup_message(symbol_count: int) -> bool:
    return send_message(
        f"🚀 <b>Viva Signal Bot {SETTINGS.version} Started</b>\n"
        f"📢 {_e(SETTINGS.channel_name)}\n"
        f"📊 Dynamic symbols: {symbol_count}\n"
        f"⏱ Full scan: {SETTINGS.full_scan_minutes}m • Monitor: {SETTINGS.monitor_minutes}m\n"
        f"📚 Educational ≥ {SETTINGS.educational_min_score}/10\n"
        f"✅ Execution ≥ {SETTINGS.execution_min_score}/10 + mandatory gates\n"
        f"🆔 Signal IDs: viva-*",
        CHAT_ID_ADMIN,
    )


def _iran_now() -> str:
    return datetime.now(ZoneInfo("Asia/Tehran")).strftime("%Y-%m-%d %H:%M")


def _event_chart_candidate(event: dict) -> SignalCandidate:
    targets = list(event.get("targets") or [])[:3]   # r61.3-R62: TP1..TP3 only
    entry = float(event.get("entry") or 0)
    protected_stop, current_stop, original_stop = _lifecycle_stop_state(event)
    sl = float(original_stop or event.get("sl") or 0)
    tp1 = float(targets[0]) if targets else entry
    tp2 = float(targets[1]) if len(targets) > 1 else tp1
    direction = str(event.get("direction") or "LONG").upper()
    risk = max(abs(entry - sl), 1e-12)
    rr1, rr2 = abs(tp1-entry)/risk, abs(tp2-entry)/risk
    # Viva 2026-09-14 «ترندها را چرا برداشتی؟!» + SCORE 0/10 on confirmed
    # boxes: lifecycle charts must NOT render from a stripped synthetic
    # candidate. Load the chain's REAL row first — trendline points, zone,
    # score, RR and the market label all live in its metadata — and only fall
    # back to event-only geometry when the store no longer has the candidate.
    cand = None
    try:
        from database.candidate_store import get_candidate
        cand = get_candidate(str(event.get("signal_id") or ""))
    except Exception:
        cand = None
    if cand is None:
        cand = SignalCandidate(
            signal_id=str(event.get("signal_id") or ""), symbol=str(event.get("symbol") or ""),
            style=str(event.get("style") or "DAYTRADE"), setup_code=str(event.get("source") or "SETUP"),
            setup_name=str(event.get("source") or "SETUP"), strategy_fa=str(event.get("strategy_fa") or event.get("source") or "SETUP"),
            direction=direction, score=int(event.get("score") or 0), status="CONFIRMED", entry_zone_bottom=entry,
            entry_zone_top=entry, planned_entry=entry, sl=sl, tp1=tp1, tp2=tp2,
            rr_tp1=rr1, rr_tp2=rr2, bias="BULLISH" if direction == "LONG" else "BEARISH",
            trigger_timeframe=str(event.get("trigger_timeframe") or ("5m" if str(event.get("style")) == "SCALP" else "15m")),
            confirmed_at=str(event.get("confirmed_at") or ""), metadata={},
        )
    cand.metadata = dict(cand.metadata or {})
    _snapshot = cand.metadata.get("confirmed_snapshot")
    _snapshot_complete = bool(
        isinstance(_snapshot, dict)
        and len(_snapshot.get("targets") or []) == 3
        and len(_snapshot.get("weights") or []) == 3)
    # Only a complete snapshot may outrank the authoritative lifecycle event.
    # Legacy PAXG rows had entry/SL scalars but empty target arrays; applying
    # such a snapshot first rebuilt a different display ladder.  SQL/event
    # targets are already the executable ladder and must repair that hole.
    if _snapshot_complete:
        try:
            from analysis.quality_engine import apply_confirmed_snapshot
            apply_confirmed_snapshot(cand)
        except Exception:
            pass
    lifecycle_ladder = copy.deepcopy(cand.metadata.get("target_ladder") or {})
    if not _snapshot_complete and len(targets) == 3:
        lifecycle_ladder["targets"] = [float(value) for value in targets]
        _event_weights = list(event.get("weights") or [])[:3]
        lifecycle_ladder["weights"] = (
            [float(value) for value in _event_weights]
            if len(_event_weights) == 3 else list(EXIT_WEIGHTS))
        cand.tp1 = float(targets[0])
        cand.tp2 = float(targets[-1])
    elif len(lifecycle_ladder.get("targets") or []) != 3:
        lifecycle_ladder["targets"] = targets or build_ladder(
            entry, sl, direction, {}, tp2,
            trigger_tf=str(event.get("trigger_timeframe") or "15m")).get("targets", [])
    if len(lifecycle_ladder.get("weights") or []) != 3:
        lifecycle_ladder["weights"] = list(EXIT_WEIGHTS)
    lifecycle_ladder["hit_index"] = int(event.get("hit_index") or 0)
    cand.metadata.update({
        "target_event": str(event.get("event") or ""),
        "target_event_at": str(event.get("event_at") or ""),
        "public_code": event.get("public_code") or cand.metadata.get("public_code") or cand.signal_id,
        "target_ladder": lifecycle_ladder,
        "original_sl": float(original_stop or sl),
        "current_trailing_sl": float(current_stop if protected_stop else 0),
        "hit_index": int(event.get("hit_index") or 0),
    })
    # Lifecycle charts use the active stop as their primary stop line once the
    # position is protected.  The immutable first stop remains in metadata for
    # audit/ledger context, but can no longer masquerade as the active stop.
    if protected_stop and current_stop > 0:
        cand.sl = float(current_stop)
    # Time geometry belongs to the candle bucket containing confirmation—not
    # the later fill minute.  Entry *price* remains the exact executable value.
    if event.get("confirmed_at") and not cand.metadata.get("tool_confirmation_ts"):
        cand.metadata["tool_confirmation_ts"] = str(event.get("confirmed_at"))
    if not cand.metadata.get("tool_entry_ts"):
        cand.metadata["tool_entry_ts"] = str(event.get("confirmed_at")
                                               or event.get("entry_filled_at") or "")
    if not cand.metadata.get("tool_anchor_ts"):
        cand.metadata["tool_anchor_ts"] = str(event.get("confirmed_at")
                                              or event.get("entry_filled_at") or "")
    # Only a synthetic legacy candidate without a confirmed snapshot may take
    # its native TF from the event. Display step-up lives in chart_view_tf.
    if (not isinstance(cand.metadata.get("confirmed_snapshot"), dict)
            and str(event.get("trigger_timeframe") or "")):
        cand.trigger_timeframe = str(event["trigger_timeframe"])
    return cand


def _ladder_reply_id(event: dict, kind: str) -> Optional[int]:
    """Viva ladder law (re-confirmed 2026-09-15, verbatim): «تی پی ها هر کدوم
    به تی پی قبلی لینک بشه، فقط اولین تی پی به پیام تایید سیگنال لینک میشه،
    تی پی ۲ به ۱، تی پی ۳ به ۲، ۴ به ۳ و ۵ به ۴، و پیام نتیجه به ۵».
    TP1 quotes the Confirmed receipt (pro_message_id); every later TP quotes
    the previous TP receipt (last_tp_message_id). Stop/trailing receipts quote
    Confirmed. The FINAL summary is intentionally separate from this ladder and
    always anchors directly to Confirmed via ``_final_lifecycle_anchor``."""
    sid = str(event.get("signal_id") or "")
    if kind.startswith("TP"):
        try:
            number = int(kind[2:] or 0)
        except Exception:
            number = 0
        if number > 1:
            prior = _exact_event_message_id(sid, f"TP{number - 1}")
            return int(prior or 0) or None
        confirmed = _exact_event_message_id(
            sid, "CONFIRMED", int(event.get("pro_message_id") or 0))
        return int(confirmed or 0) or None
    confirmed = _exact_event_message_id(
        sid, "CONFIRMED", int(event.get("pro_message_id") or 0))
    return int(confirmed or 0) or None


def send_ladder_event(event: dict) -> bool:
    """Detailed live TP/trailing reply in VivaMon."""
    kind = str(event.get("event") or "")
    if kind not in {"TP1", "TP2", "TP3", "TP4", "TP5", "TRAIL_STOP", "STOP"}:
        return False
    target = CHAT_ID_EXECUTION or CHAT_ID_ADMIN
    reply_id = _ladder_reply_id(event, kind)
    if kind.startswith("TP"):
        try:
            _tp_number = int(kind[2:] or 0)
        except Exception:
            _tp_number = 0
        if _tp_number > 1 and not reply_id:
            print(f"Lifecycle parent missing {event.get('signal_id')}/{kind}")
            return 0
    code = _e(event.get("public_code") or event.get("signal_id"))
    setup = _setup_display(event.get("source") or event.get("strategy_fa"))
    _mtf = str(event.get("monitor_tf") or "")
    protected_stop, displayed_sl, original_sl = _lifecycle_stop_state(event)
    if not kind.startswith("TP") and protected_stop:
        stop_line = f"🔒 Trailing Stop: <b>{_price(displayed_sl)}</b>"
    else:
        stop_line = f"⭕️ First Stop: <b>{_price(original_sl or displayed_sl)}</b>"
    common = (
        f"🏷 <b>{_e(setup)}</b>\n\n"
        f"🏦 <b>{_e(event.get('symbol'))}</b> • {_e(event.get('trigger_timeframe') or event.get('style'))} • {_e(event.get('style'))} • {_e(event.get('direction'))}"
        + (f" • مانیتور {_e(_mtf)}" if _mtf else "") + "\n\n"
        f"━━━━━━━━━━━━━━━━━━\n{_event_timing_lines(event)}\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🔰 Entry: <b>{_price(float(event.get('entry') or 0))}</b>\n"
        f"{stop_line}\n"
        f"📈 Live Price: <b>{_price(float(event.get('live_price') or 0))}</b>\n"
    )
    if kind.startswith("TP"):
        text = (
            f"🎯 <b>{_e(kind)} HIT</b>   🆔 <code>{code}</code>\n\n" + common + "\n"
            f"━━━━━━━━━━━━━━━━━━\n📍 <b>وضعیت اهداف</b>\n\n{_tp_status_lines(event)}\n"
            f"━━━━━━━━━━━━━━━━━━\n📊 <b>جزئیات این پله</b>\n\n"
            f"• حجم بسته‌شده: <b>{float(event.get('weight', 0)):.0f}%</b>\n\n"
            f"• حرکت قیمت: <b>{float(event.get('leg_price_move_pct', 0)):+.2f}%</b>\n\n"
            f"• سود پله: <b>${float(event.get('leg_profit_usd', 0)):+.2f}</b>\n\n"
            f"• شیوۀ محاسبه: <code>{float(event.get('weight', 0)):.0f}%</code> × "
            f"<code>${float(event.get('margin') or 0) * int(event.get('leverage') or 1):,.0f}</code> × "
            f"<code>{float(event.get('leg_price_move_pct', 0)):+.2f}%</code> — ناخالص؛ کارمزد در پیام نتیجه کسر می‌شود\n\n"
            f"• بازده پله با اهرم: <b>{float(event.get('leg_full_roi_pct', 0)):+.2f}%</b>\n\n"
            f"• اثر بر کل مارجین: <b>{float(event.get('leg_margin_roi_pct', 0)):+.2f}%</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n💼 مارجین: <b>${float(event.get('margin') or 0):.2f}</b>    ⚙️ اهرم: <b>{int(event.get('leverage') or 1)}x</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n🔒 Trailing SL جدید: <b>{_price(float(event.get('new_sl') or event.get('sl') or 0))}</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n📌 <b>VIVAMON-Labs-Pro</b>"
        )
    else:
        hit_index = max(0, min(5, int(event.get("hit_index") or 0)))
        if kind == "TRAIL_STOP" and hit_index:
            # Once any TP is hit, the remaining size is a protected exit — it
            # must never be presented to members as a stop-loss.
            title = f"TP{hit_index} HIT • خروج محافظت‌شده باقی‌مانده"
            price_label = "📍 قیمت بسته‌شدن باقی‌مانده"
        else:
            title = "STOP LOSS HIT"
            price_label = "📍 Stop اجرا شد"
        icon = "🔐" if kind == "TRAIL_STOP" and hit_index else "⛔"
        text = (
            f"{icon} <b>{title}</b>   🆔 <code>{code}</code>\n\n" + common + "\n"
            f"━━━━━━━━━━━━━━━━━━\n📍 <b>وضعیت اهداف</b>\n\n{_tp_status_lines(event)}\n"
            f"━━━━━━━━━━━━━━━━━━\n{price_label}: <b>{_price(float(event.get('stop') or event.get('sl') or 0))}</b>\n\n"
            f"• سود/ضرر تجمعی: <b>${float(event.get('realized_profit_usd', 0)):+.2f}</b>\n\n"
            f"• اثر نهایی بر کل مارجین: <b>{float(event.get('realized_margin_roi_pct', 0)):+.2f}%</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n📌 <b>VIVAMON-Labs-Pro</b>"
        )
    stage = kind.lower() if kind.startswith("TP") else "stop"
    if not lifecycle_hit_charts_enabled(event):
        mid = _post_stage_text_only(
            str(event.get("signal_id") or ""), stage, "execution",
            text, target, reply_to=reply_id)
        if mid and setup_status_edits_enabled(event):
            try:
                protected = bool(not kind.startswith("TP") and protected_stop)
                tf_channel_mark_hit(
                    str(event.get("public_code") or ""),
                    ("trail_stop" if protected else stage),
                    str(target), int(mid),
                    (f"{kind} HIT" if kind.startswith("TP")
                     else ("خروج محافظت‌شده" if protected else "خروج با استاپ")),
                    stop_price=(displayed_sl if protected else 0.0))
            except Exception as exc:
                print(f"TF-channel text-only hit tick skipped: {exc}")
        return int(mid or 0)

    candidate = _event_chart_candidate(event)
    ladder = (candidate.metadata or {}).get("target_ladder") or {}
    frame = _lifecycle_chart_frame(
        candidate,
        [candidate.planned_entry, candidate.sl,
         *(ladder.get("targets") or []),
         (candidate.metadata or {}).get("current_trailing_sl", 0)],
        allow_higher_tf=True,
        event=event,
    )
    chart, file_id = (_stage_chart(candidate, stage, frame, confirmed=True,
                                   live_snapshot=True)
                      if frame is not None else (None, _stage_file_id(
                          str(event.get("signal_id") or ""), stage, event)))
    if not chart and not file_id:
        print(f"Lifecycle chart blocked {event.get('signal_id')}/{stage}")
        return 0

    title = f"هدف {kind[2:]} زده شد" if kind.startswith("TP") else "استاپ / تریل"
    photo_mid, text_mid = _post_stage_chart_then_text(
        str(event.get("signal_id") or ""), stage, "execution",
        chart, text, target, reply_to=reply_id,
        label=_chart_label(symbol=str(event.get("symbol") or ""),
                           code=str(event.get("public_code") or ""),
                           title_fa=title),
        file_id=file_id)
    mid = int(text_mid or 0)
    if not mid:
        return 0
    if setup_status_edits_enabled(event):
        try:
            protected = bool(not kind.startswith("TP") and protected_stop)
            tf_channel_mark_hit(
                str(event.get("public_code") or ""),
                ("trail_stop" if protected else stage),
                str(target), int(mid),
                (f"{kind} HIT" if kind.startswith("TP")
                 else ("خروج محافظت‌شده" if protected else "خروج با استاپ")),
                stop_price=(displayed_sl if protected else 0.0))
        except Exception as exc:
            print(f"TF-channel charted hit tick skipped: {exc}")
    file_id = file_id or _stage_file_id(
        str(event.get("signal_id") or ""), stage, event)

    # Journal receives the exact Telegram artifact, never a second render.
    if journal_enabled(event) and CHAT_ID_VIVA_SIGNALS:
        public_code = str(event.get("public_code") or "")
        main_link = _telegram_message_link(str(target), mid)
        if kind.startswith("TP"):
            number = int(kind[2:] or 0)
            mirror_mid = _sig_mirror(
                public_code, f"tp{number}", text,
                None if file_id else chart,
                reply_kind="confirmed" if number == 1 else f"tp{number - 1}",
                link=main_link, link_text="🔗 همین پیام در کانال اصلی",
                file_id=file_id, signal_id=str(event.get("signal_id") or ""),
                stage=stage, subject=event)
        else:
            mirror_mid = _sig_mirror(
                public_code, "stop", text, None if file_id else chart,
                reply_kind="confirmed", link=main_link,
                link_text="🔗 همین پیام در کانال اصلی", file_id=file_id,
                signal_id=str(event.get("signal_id") or ""), stage=stage,
                subject=event)
        if not mirror_mid:
            return 0
    return mid



def send_trailing_note(event: dict) -> int:
    """Viva 09-19 smart-trailing ruling: SHORT lifecycle notes — profit-floor
    upgrades (🔒) and orange exit warnings (🟠) land in the main channel and
    the journal mirror. No chart (consumption law); these are one-liners."""
    kind = str(event.get("event") or "")
    if kind not in {"PROFIT_FLOOR", "EXIT_WARNING"}:
        return 0
    target = CHAT_ID_EXECUTION or CHAT_ID_ADMIN
    code = _e(event.get("public_code") or event.get("signal_id"))
    setup = _setup_display(event.get("source") or event.get("strategy_fa"))
    hit = int(event.get("hit_index") or 0)
    # Viva 09-19 (verbatim): the short note REPLIES to the last TP-HIT receipt
    # of the same unique code; the journal mirror then buttons back to it.
    reply_id = 0
    for _n in range(hit, 0, -1):
        reply_id = int(_exact_event_message_id(str(event.get("signal_id") or ""), f"TP{_n}") or 0)
        if reply_id:
            break
    reply_id = reply_id or int(event.get("pro_message_id") or 0) or None
    _mtf = str(event.get("monitor_tf") or "")
    head = (f"🏷 <b>{_e(setup)}</b>\n"
            f"🏦 <b>{_e(event.get('symbol'))}</b> • {_e(event.get('trigger_timeframe') or event.get('style'))} • {_e(event.get('direction'))}"
            + (f" • مانیتور {_e(_mtf)}" if _mtf else "") + "\n"
            f"🆔 <code>{code}</code>")
    if kind == "PROFIT_FLOOR":
        # r42 (Viva 09-26, «گاهی چند تا پیام تکراری میاد»): the ratchet fires
        # a PROFIT_FLOOR event every monitor cycle once armed — members read
        # the repeated notes as duplicate TP hits. Telegram gets the FIRST
        # activation per TP level and only MEANINGFUL jumps (≥0.20% of price
        # beyond the last announced floor); micro-ratchets stay app-only (the
        # app cards have shown the live trailing SL since r41). Fail-open.
        try:
            from database.bot_kv import get_json as _gj42, set_json as _sj42
            _key42 = f"floor_note|{event.get('signal_id')}|{hit}"
            _st42 = _gj42(_key42) or {}
            _new42 = float(event.get("new_sl") or event.get("sl") or 0)
            _last42 = float(_st42.get("last") or 0)
            if _last42 > 0 and _new42 > 0:
                _need42 = 0.002 * _new42
                if abs(_new42 - _last42) < _need42:
                    return 0
            _sj42(_key42, {"last": _new42})
        except Exception:
            pass
        text = (
            f"🔒 <b>کف حفاظتی سود فعال شد</b> (پس از TP{hit})\n\n{head}\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"استاپ محافظتی: <b>{_price(float(event.get('new_sl') or event.get('sl') or 0))}</b>\n"
            f"طبق فرمول مرحله‌ای، استاپ از این سطح در جهت ضرر برنمی‌گردد.\n"
            f"📌 <b>VIVAMON-Labs-Pro</b>"
        )
        _ttl = "کف حفاظتی سود"
    else:
        reasons = list(event.get("reasons_fa") or [])
        text = (
            f"🟠 <b>هشدار خروج — {int(event.get('score') or 0)} نشانهٔ بازگشت در تایم مانیتور</b>\n\n{head}\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            + "\n".join(f"• {_e(r)}" for r in reasons) + "\n"
            f"اقدام: فقط هشدار — استاپ محافظتی فعال است. خروج کامل با تأیید قرمز (۳ نشانهٔ هم‌زمان) یا استاپ.\n"
            f"📌 <b>VIVAMON-Labs-Pro</b>"
        )
        _ttl = "هشدار خروج"
    _ph, mid = _post_chart_then_text(
        None, text, target, reply_to=reply_id,
        label=_chart_label(symbol=str(event.get("symbol") or ""),
                           code=str(event.get("public_code") or ""), title_fa=_ttl))
    mid = int(mid or 0)
    if mid:
        _lnk = _telegram_message_link(str(target), mid)
        _sig_mirror(str(event.get("public_code") or ""), "stop", text, None,
                    reply_kind=(f"tp{hit}" if hit else "confirmed"),
                    link=_lnk, link_text="🔗 همین پیام در کانال اصلی",
                    subject=event)
    return mid



def send_reentry_note(event: dict) -> int:
    """Viva 09-20 (round 9) — «سیگنال ورود مجدد روی همان پول‌بک».

    After TP1 was banked and the protection phase closed the remainder, a
    pullback that holds with a confirmed candle is a fresh entry on the SAME
    code. The note replies to the last TP receipt of that code so the chain
    shows: TP1 receipt → protected exit → this re-entry.
    """
    if str(event.get("event") or "") != "REENTRY_SIGNAL":
        return 0
    target = CHAT_ID_EXECUTION or CHAT_ID_ADMIN
    code = _e(event.get("public_code") or event.get("signal_id"))
    setup = _setup_display(event.get("source") or event.get("strategy_fa"))
    hit = int(event.get("hit_index") or 0)
    reply_id = 0
    for _n in range(max(hit, 1), 0, -1):
        reply_id = int(_exact_event_message_id(str(event.get("signal_id") or ""), f"TP{_n}") or 0)
        if reply_id:
            break
    reply_id = reply_id or int(event.get("pro_message_id") or 0) or None
    text = (
        f"🔁 <b>سیگنال ورود مجدد روی پول‌بک</b>\n\n"
        f"🏷 <b>{_e(setup)}</b>\n"
        f"🏦 <b>{_e(event.get('symbol'))}</b> • {_e(event.get('trigger_timeframe') or event.get('style'))} • {_e(event.get('direction'))}\n"
        f"🆔 <code>{code}</code>\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"ورود: <b>{_price(float(event.get('entry') or 0))}</b>\n"
        f"استاپ: <b>{_price(float(event.get('sl') or 0))}</b>\n"
        f"هدف اول: <b>{_price(float(event.get('tp1') or 0))}</b> • هدف بعدی: <b>{_price(float(event.get('tp2') or 0))}</b>\n"
        f"{_e(event.get('reason_fa') or '')}\n"
        f"🔒 سود هدف اول قبلاً گرفته و قفل شده است؛ این ورود فقط روی پول‌بک همان سناریو است.\n"
        f"📌 <b>VIVAMON-Labs-Pro</b>"
    )
    _ph, mid = _post_chart_then_text(
        None, text, target, reply_to=reply_id,
        label=_chart_label(symbol=str(event.get("symbol") or ""),
                           code=str(event.get("public_code") or ""), title_fa="ورود مجدد"))
    mid = int(mid or 0)
    if mid:
        _lnk = _telegram_message_link(str(target), mid)
        _sig_mirror(str(event.get("public_code") or ""), "stop", text, None,
                    reply_kind=(f"tp{hit}" if hit else "confirmed"),
                    link=_lnk, link_text="🔗 همین پیام در کانال اصلی",
                    subject=event)
    return mid

def _technoclassic_preview_candidate(ev: dict):
    """Lightweight, never-saved SignalCandidate used ONLY to render a
    preview chart (break-pending / standby / fade plan) with the validated
    pattern lines and the E&M/Brooks overlay kit."""
    from analysis.models import SignalCandidate
    line = float(ev.get("line_price") or 0.0)
    fade = ev.get("fade") or {}
    is_fade = str(ev.get("state")) == "REJECTION_FADE" or bool(fade)
    direction = str((fade.get("direction") if is_fade else ev.get("direction")) or "LONG").upper()
    price = float(fade.get("entry") or ev.get("live") or line)
    stop = line
    if is_fade:
        tgt = float(fade.get("target") or line)
        stop = float(fade.get("stop") or line)
        pct = (tgt - price) / price * 100.0 if price else 0.0
        proj = {"from": price, "to": tgt, "direction": direction, "pct": round(pct, 1)}
        stage = "REJECTED_AT_EDGE"
    else:
        proj = dict(ev.get("measured") or {}, direction=str(ev.get("direction") or "LONG"))
        stage = "JUST_BROKE" if str(ev.get("state")) == "BREAK_READY" else "NEAR"
    tgt = float(proj.get("to") or 0.0)
    # real numbers so the renderer's scenario/TP machinery draws the plan, not zeros
    tp1 = tp2 = tgt
    risk = abs(price - stop)
    reward = abs(tgt - price) if tgt else 0.0
    rr1 = rr2 = round(reward / risk, 2) if risk > 0 and reward > 0 else 0.0
    atr_band = max(abs(float(proj.get("from") or line) * 0.001), 1e-9)
    return SignalCandidate(
        signal_id=f"tc-preview-{ev['symbol']}-{ev.get('pattern_tf')}-{ev.get('ref_ts','')}"[:64],
        symbol=str(ev["symbol"]), style="SWING", setup_code="TECHCLASSIC",
        setup_name="TechnoClassic pre-break preview",
        strategy_fa="تکنوکلاسیک | پیش‌نمایش (نه سیگنال)",
        direction=direction, score=int(ev.get("structure_score") or 0),
        status="EDUCATIONAL",
        entry_zone_bottom=price - 0.15 * atr_band, entry_zone_top=price + 0.15 * atr_band,
        planned_entry=price, sl=stop, tp1=tp1, tp2=tp2, rr_tp1=rr1, rr_tp2=rr2,
        bias="BULLISH" if direction == "LONG" else "BEARISH",
        trigger_timeframe=str(ev.get("pattern_tf") or "4h"),
        mandatory_gates={"technoclassic_preview_only": False},
        market=dict(ev.get("market") or {}),
        metadata={
            "strategy_variant": "TECHCLASSIC_NATIVE",
            "public_family": "TECE",
            "public_board": "TECE",
            "viva_state_machine_contract": "CLASSIC_EDGE_V1",
            "public_code": "",  # registry-reserved in send_technoclassic_preview
            "tc_clean": True,
            "tc_scenario": "fade" if is_fade else ("ready" if stage == "JUST_BROKE" else "near"),
            "tl_context_tf": ev.get("pattern_tf"), "tl_pattern": ev.get("pattern"),
            "tl_pattern_fa": ev.get("pattern_fa") or ev.get("pattern"),
            "tl_stage": stage,
            "tl_line": line, "tl_touches": ev.get("touches", 0),
            "viva_upper_points": ev.get("upper_points") or [],
            "viva_lower_points": ev.get("lower_points") or [],
            "viva_breakout_line": line,
            "tc_projection": proj,
            "tc_base": ev.get("base_box") or [],
            "tc_mid": (float(fade.get("tp_mid")) if is_fade and fade.get("tp_mid") else 0.0),
            "tc_fade": bool(is_fade),
        },
    )


def edit_text_message(message_id: int, chat_id: str, text: str) -> bool:
    """In-place text edit of an existing message (chart-less fallback of
    edit_chart_message). Same lifecycle rule: updates replace, never pile up."""
    if not TOKEN or not chat_id or not message_id:
        return False
    try:
        r = _http_session().post(
            f"https://api.telegram.org/bot{TOKEN}/editMessageText",
            json={"chat_id": str(chat_id), "message_id": int(message_id),
                  "text": text[:4000], "parse_mode": "HTML",
                  "disable_web_page_preview": True}, timeout=12)
        return bool(r.ok and (r.json() or {}).get("ok"))
    except Exception:
        return False


def edit_chart_message(message_id: int, chat_id: str, image: bytes, caption: str,
                       reply_markup: Optional[dict] = None) -> bool:
    """Replace a photo message IN PLACE (chart + caption) — the mechanism that
    makes 'updates supersede the previous update' real instead of a trail of
    new posts. Telegram keeps the reply-link to the original anchor."""
    if not TOKEN or not chat_id or not message_id or not image:
        return False
    import json as _j
    media = {"type": "photo", "media": "attach://photo",
             "caption": _fit_caption(caption), "parse_mode": "HTML"}
    if reply_markup:
        media["reply_markup"] = reply_markup
    payload = {"chat_id": str(chat_id), "message_id": str(int(message_id)),
               "media": _j.dumps(media)}
    res = _tg_post(
        f"https://api.telegram.org/bot{TOKEN}/editMessageMedia",
        data=payload, files={"photo": ("viva-chart.png", image, "image/png")}, timeout=35)
    return bool(res and res.get("ok"))


def send_pattern_violation(ev: dict) -> bool:
    """Viva 09-24 (his nature sheets + txt verbatim): the wrong-side break of a
    ONE-NATURE pattern warns ONLY — «تنها باید هشدار و توضیحاتش بیاد اما نباید
    سیگنال صعودی بده یا حتی نزولی بده». Light text on the execution/admin
    chain; 24h cooldown per (symbol, tf, edge) so a live violation does not
    spam on every scan."""
    import time as _tpv
    from database.bot_kv import get_json as _gk, set_json as _sk
    target = CHAT_ID_EXECUTION or CHAT_ID_ADMIN
    if not target:
        return False
    key = (f"pv:{str(ev.get('symbol') or '?')}:{str(ev.get('pattern_tf') or '?')}"
           f":{str(ev.get('break_edge') or '?')}")
    now = _tpv.time()
    try:
        prev = _gk(key) or {}
        if now - float(prev.get("ts", 0) or 0) < 24 * 3600:
            return False
    except Exception:
        pass
    text = ("⛔ <b>هشدار نقض الگو</b> — "
            f"{str(ev.get('symbol') or '')}\n"
            f"{str(ev.get('violation_fa') or '')}\n"
            f"قیمت لحظه‌ای: <code>{ev.get('live')}</code> · فاصله: "
            f"{ev.get('distance_atr')} ATR")
    sent = send_message(text, chat_id=target)
    if sent:
        try:
            _sk(key, {"ts": now})
        except Exception:
            pass
    return bool(sent)


def send_technoclassic_preview(ev: dict) -> bool:
    """Edge alert in the SAME caption family as the other setups' approaching
    alerts, on Viva's chain-lifecycle rule (2026-09-11): the FIRST alert is
    the permanent anchor; every later state of the same (symbol, timeframe)
    edge is ONE update message that REPLACES the previous update in place and
    replies to the anchor. Nothing is 100% before confirmation."""
    # A standalone preview is not one of the owner's four public lifecycle
    # artifacts (detect, READY, confirm, final).  Keep its full implementation
    # for one-switch restoration, but stop before fetch/render in cost mode.
    if not techclassic_preview_enabled():
        return False
    import time as _t
    from data.fetcher import get_klines
    from database.bot_kv import get_json as _gk, set_json as _sk
    target = CHAT_ID_EXECUTION or CHAT_ID_ADMIN
    sym = str(ev["symbol"]).upper()
    tf = str(ev.get("pattern_tf") or "4h")
    # A fresh daily preview is a retired futures Setup lane. Preserve updates
    # to a still-live legacy chain, but never create a new 1d alert.
    if tf.strip().lower() == "1d":
        _old = _gk(f"tc_chain|{sym}|{tf}", {}) or {}
        _old_fresh = (
            bool(_old.get("anchor"))
            and (_t.time() - float(_old.get("ts") or 0)) < 48 * 3600
            and _old.get("pattern") == str(ev.get("pattern"))
        )
        if not _old_fresh:
            return False
    state = str(ev.get("state") or "")
    react = ev.get("reactions") or {}
    fade = ev.get("fade") or {}
    scen = ev.get("scenarios") or {}
    is_fade = state == "REJECTION_FADE"
    # Viva 2026-09-14 «مگه امتیاز ۲ هم داریم؟ پایین‌تر از ۶ رو بستیم!» — a
    # preview below the education floor must never speak in any channel.
    if int(ev.get("structure_score") or 0) < int(getattr(SETTINGS, "educational_min_score", 6) or 6):
        return False
    cand = None
    frame = None
    try:
        frame = get_klines(sym, tf, _chart_fetch_size(tf), closed_only=False, use_cache=False)
    except Exception as exc:
        print(f"TECHCLASSIC preview tape unavailable: {exc}")
    cand = _technoclassic_preview_candidate(ev)
    if not _publication_score_gate(cand, "techclassic_preview"):
        return False

    def _chart_for(public_code: str):
        """Reserve one immutable alert artifact after the code is settled."""
        if frame is None or getattr(frame, "empty", True):
            return None, ""
        cand.metadata["public_code"] = public_code
        cand.signal_id = str(public_code or cand.signal_id)
        return _stage_chart(cand, "alert", frame, confirmed=False)

    side_fa = "سقف" if ev.get("side") == "upper" else "کف"
    ck = f"tc_chain|{sym}|{tf}"
    chain = _gk(ck, {}) or {}
    now = _t.time()
    fresh = bool(chain.get("anchor")) and (now - float(chain.get("ts") or 0)) < 48 * 3600 \
        and chain.get("pattern") == str(ev.get("pattern"))
    # Re-check after the chart/preflight work: a daily legacy chain that expired
    # during the call must not be silently recreated as a fresh Setup alert.
    if tf.strip().lower() == "1d" and not fresh:
        return False
    if not fresh:
        # ── new ANCHOR: full alert, permanent, starts a fresh unique code ──
        badge, _ = _setup_badge(cand)
        # Viva 2026-09-12: the preview channel shares the ONE identifier
        # engine — registry-backed unique VIVA-TECHCLASSIC-T##### codes. The old
        # TC-SYM-tf-date mashup was not unique at all and broke the format law.
        try:
            from database.repository_v7 import reserve_public_code as _reserve
            code = _reserve(cand)
        except Exception:
            from analysis.models import generate_viva_public_code
            code = generate_viva_public_code("TECHCLASSIC", "SWING")
            cand.metadata["public_code"] = code
        chart, file_id = _chart_for(code)
        if not chart and not file_id:
            print(f"TECHCLASSIC alert blocked {code}: required chart artifact missing")
            return False
        plan_line = ""
        if is_fade and fade:
            plan_line = (f"↩️ پلنِ بازگشت روی ضلع (کمک‌تأیید قانون آلفونسو): ورود {_price(fade.get('entry'))} • "
                         f"استاپ {_price(fade.get('stop'))} • TP میانه {_price(fade.get('tp_mid'))} • "
                         f"TP ضلع مقابل {_price(fade.get('target'))}\n")
        dir_fa = ("سناریوی احتمالی فروش" if str(ev.get("direction")) == "SHORT"
                    else "سناریوی احتمالی خرید")
        plan_sec = (VIVA_SEP + "\n" + plan_line) if plan_line else ""
        # Viva 2026-09-12 (format law, verbatim skeleton): 🏷 + 🆔 header,
        # educational block, 🪙 with STYLE + TF beside the symbol, ━━━ sections,
        # 🔎 zone block, the standard ⛔/✅ tail and 📢 footer.
        # Viva 09-17 «هشدار نهایی رو برگردان» — the preview body IS the
        # final-warning skeleton (MESSAGE_REFERENCE §2), verbatim order.
        _react = ev.get("reactions") or {}
        _comp = ev.get("compression") or {}
        _dir_fa = ("نزولی (SHORT)" if str(ev.get("direction")) == "SHORT"
                   else "صعودی (LONG)")
        _rej = int(_react.get("rejects", 0) or 0)
        _brk = int(_react.get("breaks", 0) or 0)
        _tot = max(1, _rej + _brk)
        caption = (
            f"🏷 <b>VIVA __ TecnoClasic</b>\n{VIVA_SEP}\n"
            f"⚡<b>هشدار نهایی | آماده‌سازی ورود</b>\n\n"
            f"🪙 <b>{_e(sym)}</b> • {_e(str(getattr(cand, 'style', '') or 'SWING'))} • "
            f"{_e(str(ev.get('direction') or ''))}\n{VIVA_SEP}\n"
            f"🔎 در آستانه شکست — تکنوکلاسیک (پیش‌نمایش؛ سیگنال نیست)\n"
            f"📐 خط روند اصلی روی تایم {_e(str(ev.get('pattern_tf') or ''))} • ضلع {side_fa}\n"
            f"{VIVA_SEP}\n"
            f"🎯 جهت محتمل پس از شکست معتبر: {_dir_fa}\n"
            f"📏 فاصله زنده تا خط: {float(ev.get('distance_atr') or 0):.2f} ATR • "
            f"پیوت‌های معتبر: {ev.get('touches')} (خطای فیت "
            f"{float(ev.get('fit_error_atr') or 0):.2f} ATR)\n"
            f"{VIVA_SEP}\n"
            f"⚖️ تاریخچۀ برخورد روی این خط: {_rej} دفع / {_brk} شکست از {_tot} برخورد "
            f"(نرخ دفع {int(float(_react.get('reject_rate', 0) or 0) * 100)}٪)\n"
            f"🌀 کامپرشن: {'قوی' if _comp.get('squeeze_ok') else 'ضعیف'} • "
            f"دوجی/کندل کوچک: {int(_comp.get('doji_count', 0) or 0)}\n"
            f"{VIVA_SEP}\n"
            f"سیگنال واقعی فقط با Close معتبرِ شکست (یا تأیید هوشمندِ توهم) — پولبک/BOS فقط نقشهٔ ورود پوزیشن بعدی "
            f"صادر می‌شود.\n"
            f"{VIVA_SEP}\n"
            f"🆔<code>{_e(code)}</code>"
        )
        try:  # once-per-day separator
            today = _iran_now()[:10]
            if (_gk("tc_pro_sep", {}) or {}).get("day") != today:
                _mid = send_message("<b>━━━━━━━━ VIVA-MON-LABS ━━━━━━━━</b>", target)
                if _mid:
                    _sk("tc_pro_sep", {"day": today, "mid": int(_mid)})
        except Exception:
            pass
        # Viva 2026-09-11 family spec (now for EVERY setup incl. TC): the
        # alerts channel keeps the permanent DETAILED alert and receives a
        # compact copy replying to it; PRO carries the COMPACT alert as the
        # single live slot — every later update/final state replaces THIS post
        # in place and the 📚 button points at the detailed alert.
        # Viva 2026-09-13 «اگر قوانینش با تکنوکلاسیک یکی هست، این باید پاک
        # بشه»: the preview no longer mirrors a SECOND detailed alert into the
        # alerts channel. It lives only as the main/PRO live slot; a real TC
        # alert (DB-backed chain) keeps the permanent detailed post there.
        edu_mid = 0
        _dist = float(ev.get("distance_atr") or 0)
        _dist = float(ev.get('distance_atr') or 0)
        # (the retired preview pair no longer posts into the alerts channel)
        markup = None
        if edu_mid:
            link = _telegram_message_link(CHAT_ID_EDUCATION or CHAT_ID_ADMIN, int(edu_mid))
            if link:
                markup = {"inline_keyboard": [[{"text": "📚 چارت و توضیحات هشدار اولیه",
                                                "url": link}]]}
        _ph, mid = _post_stage_chart_then_text(
            cand, "alert", "execution", chart, caption, target,
            reply_markup=markup,
            label=_chart_label(symbol=str(getattr(cand, "symbol", "") or ""),
                               code=code, title_fa="هشدار نهایی"),
            file_id=file_id)
        if mid:
            # PRO anchor == the permanent compact; the first state change
            # posts a REPLACEMENT update above it and replies to this anchor.
            _sk(ck, {"anchor": int(mid), "anchor_photo": int(_ph or 0),
                     "edu": int(edu_mid or 0), "update": 0, "upd_n": 0,
                     "ts": now, "last_upd_ts": now, "code": code, "pattern": str(ev.get("pattern")),
                     "state": state, "fade": bool(is_fade)})
            # confirmation messages quote the PRO anchor — updates never move that link
            _sk(f"tc_link|{sym}|{tf}", {"mid": int(mid), "ts": now, "state": state})
        return bool(mid)
    # ── existing anchor: state must have MOVED, else stay silent ────────────
    if chain.get("state") == state and bool(chain.get("fade")) == bool(is_fade):
        return False
    # Viva 2026-09-14 «۵ هشدار روی یک ناحیه و قیمت یکسان» — the FIRST state
    # change after the anchor speaks; every further preview update waits for a
    # NEW pattern bar. Intra-candle flips must not ping-pong the channel.
    _bar = str(ev.get("ref_ts") or "")[:16] or f"bar{int(now // 3600)}"
    if chain.get("upd_bar") == _bar:
        return False
    code = str(chain.get("code") or cand.metadata.get("public_code") or "")
    cand.metadata["public_code"] = code
    # The sole intermediate update is text-only by law; do not render and then
    # discard a fresh market image here.
    upd_n = int(chain.get("upd_n") or 0) + 1
    # r46 (Viva 09-27, «آپدیت‌های زیاد … هنوز داره آپدیت میاد واسشون» + the
    # 09-14 UPDATE-SPAM(3) law): a chain posts at most THREE numbered updates;
    # past that it goes quiet — the chain still lives and can confirm, but the
    # channel is no longer flooded with «آپدیت ۳۰».
    # r61.1 THE UPDATE FLOW LAW: ONE update between alert and confirm, and it
    # is the final warning WITHOUT a chart («اونهم فقط یک موضوع و اون هم
    # هشدار نهایی است بدون چارت»).
    if upd_n > 1:
        return False
    state_fa = {"REJECTION_FADE": "↩️ کندلِ دفع در کانال — پلنِ بازگشت روی تابلو (تأییدِ تایم‌پایین لازم)",
                "BREAK_READY": "⏱ آماده‌باشِ شکست — خط تست شد؛ تأییدِ کلوز لازم است",
                "EDGE_NEAR": "👀 هنوز فقط نزدیکِ ضلع؛ ربات منتظرِ نشانه است"}.get(state, state)
    plan = ""
    if is_fade and fade:
        plan = (f"↩️ پلن: ورود {_price(fade.get('entry'))} • استاپ {_price(fade.get('stop'))} • "
                f"TP میانه {_price(fade.get('tp_mid'))} • TP مقابل {_price(fade.get('target'))}")
    # ONE update template for EVERY setup (Viva 2026-09-12): same numbered
    # caption, separators, rule line and 🆔 position as TLBREAK/ALBROX/PINVAL
    # — only the note carries the preview state.
    caption = _setup_update_caption(
        cand, note_fa=(state_fa + "\n" + plan) if plan else state_fa,
        state_fa="🔁 <b>به‌روزرسانیِ پیش‌نمایش (همان شناسه)</b>", upd_n=upd_n)
    anchor_mid = int(chain.get("anchor") or 0)
    upd = int(chain.get("update") or 0)
    edu_mid = int(chain.get("edu") or 0)
    markup = None
    if edu_mid:
        link = _telegram_message_link(CHAT_ID_EDUCATION or CHAT_ID_ADMIN, edu_mid)
        if link:
            markup = {"inline_keyboard": [[{"text": "📚 چارت و توضیحات هشدار اولیه",
                                            "url": link}]]}
    # Viva 2026-09-12: «چرا در کانال اصلی پیام آپدیت میاد؟!» — never again.
    # TC state changes post UNDER the detailed alert in the alerts channel;
    # the main channel keeps only its permanent compact anchor. A legacy chain
    # without a stored edu id falls back to the old PRO-slot behaviour.
    _alerts_chat = str(CHAT_ID_EDUCATION or CHAT_ID_ADMIN or "")
    _under_detail = bool(edu_mid) and bool(_alerts_chat)
    upd_chat = _alerts_chat if _under_detail else str(target)
    reply_to = (int(edu_mid) if _under_detail else (anchor_mid or None)) or None
    new_mid = int(send_message(caption, upd_chat,
                               reply_to_message_id=reply_to or None,
                               reply_markup=markup) or 0)
    done = bool(new_mid)
    if done:
        if upd and upd != anchor_mid:
            try:
                delete_message(str(chain.get("upd_chat") or target), upd)
                _oph = int(chain.get("update_photo") or 0)
                if _oph:
                    delete_message(str(chain.get("upd_chat") or target), _oph)
            except Exception:
                pass
        upd = int(new_mid)
        _sk(ck, {"anchor": anchor_mid, "update": upd, "edu": edu_mid, "ts": now,
                 "upd_n": upd_n, "upd_chat": upd_chat, "code": code,
                 "upd_bar": _bar, "last_upd_ts": now,
                 "update_photo": 0,
                 "pattern": str(ev.get("pattern")),
                 "state": state, "fade": bool(is_fade)})
        try:  # keep the anchor→confirmation link state fresh without moving it
            _link = _gk(f"tc_link|{sym}|{tf}", {}) or {}
            if _link.get("mid"):
                _sk(f"tc_link|{sym}|{tf}", {"mid": int(_link["mid"]), "ts": now, "state": state})
        except Exception:
            pass
    return done
