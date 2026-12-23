"""Golden-signal signature — owner 2026-12-21.

«این اتفاق‌ها … فرموله بشه … اگر بعدا روی نماد دیگری اتفاق افتاد امتیاز
بالاتر و برچسب گلدن سیگنال با ایموجی طلا اضافه بشه».

The formula is derived from a real audit of the three confirmed post-announcement
runners (market data, Bybit/Gate 12h tapes, 2026-12-15..21):

============  ==========  ===================  ==============================
symbol       alert≈       move after alert     volume signature
============  ==========  ===================  ==============================
SKYAI        0.057        → 0.121  (+112%)     $0.2-0.5M/12h → $3.6M → $13.4M
                                                (10-15× and still expanding)
STRK         ~0.042       → 0.055  (+30%)      $16-28M → $41M → $60M (2.5-3×)
VIRTUAL      ~0.30        → 0.335  (+24%)      $0.4M → $1.9M → $2.5M (4-5×)
============  ==========  ===================  ==============================

Common signature (what our tracked items did BEFORE/AROUND the announcement):

1. **dollar-volume explosion** — the tracked window (2h) runs ≥2.5× its own
   trailing baseline (the alert candle of every runner hit 3-15×);
2. **sustained / expanding** — the NEXT window keeps ≥0.8× of the explosion
   window (a pump-and-dump collapses instead);
3. **token turnover acceleration** — traded token count/turnover ≥2× baseline
   (SKYAI tokens 5M → 56M → 123M; VIRTUAL 1.3M → 7.7M);
4. **price impulse** — ≥ +5% from the alert/anchor price with the recent high
   broken;
5. bonus (live metrics only): aggressive-buy share ≥ 0.58 and depth ratio
   ≥ 1.2 (order book thickening on the bid side).

Weighted score 0..100; ≥ ``GOLDEN_MIN_SCORE`` earns the 🥇 GOLDEN SIGNAL label
and a score boost on the card.  Everything is deterministic and unit-tested in
``tests/test_golden_signal_and_dedup.py``.
"""
from __future__ import annotations

from typing import Any, Mapping

# ── audit anchors (documentation for reviewers) ─────────────────────────
GOLDEN_AUDIT_ANCHORS: tuple[Mapping[str, Any], ...] = (
    {"symbol": "SKYAI", "alert_price": 0.057, "peak": 0.121,
     "vol_expansion": 15.0, "vol_sustain": 1.9, "token_turnover": 10.0},
    {"symbol": "STRK", "alert_price": 0.042, "peak": 0.055,
     "vol_expansion": 2.7, "vol_sustain": 1.45, "token_turnover": 2.2},
    {"symbol": "VIRTUAL", "alert_price": 0.30, "peak": 0.335,
     "vol_expansion": 4.7, "vol_sustain": 1.3, "token_turnover": 4.9},
)

GOLDEN_MIN_SCORE = 70.0
GOLDEN_SCORE_BOOST = 8  # applied to the spot/VSM card score when golden


def golden_signature(
    *,
    vol_expansion: float = 0.0,
    vol_sustain: float = 0.0,
    token_turnover: float = 0.0,
    price_impulse_pct: float = 0.0,
    taker_buy_share: float = 0.0,
    depth_ratio: float = 0.0,
) -> dict[str, Any]:
    """Score the post/pre-announcement continuation signature (0..100).

    Unknown components simply score 0 (the weights never exceed 100).
    """
    try:
        ve = max(0.0, float(vol_expansion or 0.0))
        vs = max(0.0, float(vol_sustain or 0.0))
        tt = max(0.0, float(token_turnover or 0.0))
        imp = float(price_impulse_pct or 0.0)
        tb = max(0.0, float(taker_buy_share or 0.0))
        dr = max(0.0, float(depth_ratio or 0.0))
    except (TypeError, ValueError):
        ve = vs = tt = imp = tb = dr = 0.0

    # 1) volume explosion: full marks at 6×, threshold at 2.5× (max 35).
    s_vol = 0.0
    if ve >= 2.5:
        s_vol = min(35.0, 20.0 + (min(ve, 6.0) - 2.5) * (15.0 / 3.5))
    # 2) sustain: the follow-up window must not collapse (max 15).
    s_sus = 15.0 if vs >= 0.8 else (15.0 * vs / 0.8 if vs > 0 else 0.0)
    # 3) token turnover acceleration (max 15).
    s_tok = 0.0
    if tt >= 2.0:
        s_tok = min(15.0, 10.0 + (min(tt, 6.0) - 2.0) * (5.0 / 4.0))
    # 4) price impulse: full at +15% from the anchor (max 20).
    s_imp = 0.0
    if imp >= 5.0:
        s_imp = min(20.0, 10.0 + (min(imp, 15.0) - 5.0))
    # 5) live-only bonuses (max 15 combined).
    s_tb = 10.0 if tb >= 0.58 else (10.0 * tb / 0.58 if tb > 0 else 0.0)
    s_dr = 5.0 if dr >= 1.2 else (5.0 * dr / 1.2 if dr > 0 else 0.0)

    score = round(s_vol + s_sus + s_tok + s_imp + s_tb + s_dr, 2)
    score = max(0.0, min(100.0, score))
    return {
        "score": score,
        "is_golden": score >= GOLDEN_MIN_SCORE,
        "components": {
            "vol_expansion": round(s_vol, 2),
            "vol_sustain": round(s_sus, 2),
            "token_turnover": round(s_tok, 2),
            "price_impulse": round(s_imp, 2),
            "taker_buy_share": round(s_tb, 2),
            "depth": round(s_dr, 2),
        },
    }


def golden_from_spot_metrics(
    *,
    vol_ratio: float,
    taker_buy_ratio: float = 0.0,
    buy_share: float = 0.0,
    bar_return_pct: float = 0.0,
    persist_ratio: float = 1.0,
) -> dict[str, Any]:
    """Adapter over the Spot-Hunter signal fields.

    ``vol_ratio`` is the engine's 2h-vs-baseline volume multiple,
    ``persist_ratio`` approximates sustain (persistent_bars/2 ≥ 1 means the
    expansion survived the next window), ``taker_buy_ratio`` feeds the
    token-turnover term (aggressive volume vs its own average) and
    ``bar_return_pct`` is the price impulse window.
    """
    return golden_signature(
        vol_expansion=float(vol_ratio or 0.0),
        vol_sustain=max(0.0, min(2.0, float(persist_ratio or 0.0))),
        token_turnover=float(taker_buy_ratio or 0.0),
        price_impulse_pct=float(bar_return_pct or 0.0),
        taker_buy_share=float(buy_share or 0.0),
    )


def golden_from_flow_metrics(
    *,
    vol_ratio: float,
    buy_share: float = 0.0,
    cvd_1h_usd: float = 0.0,
    vol_24h_usd: float = 1.0,
    price_impulse_pct: float = 0.0,
) -> dict[str, Any]:
    """Adapter over the VSM (futures-flow) signal fields."""
    sustain = 1.0
    try:
        # A positive CVD against a heavy tape is the continuation tell.
        if float(cvd_1h_usd or 0.0) > 0 and float(vol_24h_usd or 0.0) > 0:
            sustain = 1.2
    except (TypeError, ValueError):
        sustain = 1.0
    return golden_signature(
        vol_expansion=float(vol_ratio or 0.0),
        vol_sustain=sustain,
        token_turnover=float(vol_ratio or 0.0),
        price_impulse_pct=float(price_impulse_pct or 0.0),
        taker_buy_share=float(buy_share or 0.0),
    )
