"""مدیریت سرمایه VSM — قوانین مالک ۲۰۲۶-۱۲-۲۲ و ۲۰۲۶-۱۲-۲۴.

مجموعه قواعد هر معامله (کارت‌های VSM):
- سرمایه کل: $1,000 (کراس).
- ورود هر معامله: ۱۰٪ از سرمایه = $100.
- ورود (بخش خرید، دو ناحیه): ۶۰٪ از ورود ($60) در ناحیه‌ی زنده/محرک و ۴۰٪ ($40)
  در ناحیه‌ی امن/ورود دوم (e2).
- خروج (بخش خروج، سه هدف): ۶۰٪ از سطح معامله ($60) در هدف اول (TP1)، ۲۰٪ ($20)
  در هدف دوم (TP2) و ۲۰٪ ($20) در هدف سوم (TP3) — فرمت ۲۰۲۶-۱۲-۲۴.
- اهرم ۲۰× روی مارجین اعمال می‌شود (قانون مالک ۲۰۲۶-۱۲-۲۶؛ کد اصلی
  البروکس هم همین بود: `margin × leverage × pnl%`): سایز پوزیشن $100
  «مارجین» است، ناتشنال $2,000 (پله اول $60 ← $1,200). همه اعداد سود/
  ریسک روی کارت‌ها روی ناتشنال حساب می‌شوند؛ درصدها بازده روی مارجین‌اند.
- نتیجه: هر معامله‌ای که به هدف اول رسید (یا به‌طور کلی در سود بسته شود)
  «وین» است — از جمله خروج در نقطه ورود بعد از تاچ تی پی یک.
- خروج اضطراری: در سود، اگر جریان جانب سفارشی قوی بخوابد (فروش سنگین در
  لانگ / خرید سنگین در شورت) یا پترن برگشت کندل بسته‌شده روی تایم‌فریم
  پایش ظاهر شود → خروج فوری.

همه‌ی محاسبات خالص روی اعداد شناورند تا کاملاً قابل تست واحد باشند.

کالیبراسیون ۲۰۲۶-12-27 (بکاپ خط مبنا: CALIB-BASELINE-20261227) — مالک:
- ورود دوم (e2) حذف شد؛ ورود تک‌نقطه‌ای با استاپ ساختاری دقیق‌تر.
- مارجین/اهرم بر اساس حجم ۲۴ ساعته (رده‌بندی زیر) و سقف ریسک دلاری ثابت
  ($10 = ۱٪ سرمایه): مارجین = min(سقف رده، بودجه‌ریسک ÷ فاصله‌ی استاپ).
  قبلاً $100 ثابت با اهرم ۲۰× یعنی در فاصله‌ی استاپ ۷.۵٪ ریسک $150 (۱۵٪
  سرمایه) — ریسک کنترل‌نشده. بکاپ کامل تنظیمات قبلی در
  ops/calibration/CALIB-BASELINE-20261227/.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

# ── owner rules (2026-12-22 + 2026-12-24) ────────────────────────────────
ACCOUNT_USD = 1_000.0
POSITION_PCT = 0.10            # 10% of the capital per position
POSITION_USD = 100.0           # $1,000 × 10%
LIVE_LEG_PCT = 60.0            # 60% of the position at the live zone
SAFE_LEG_PCT = 40.0            # 40% of the position at the safe zone
EXIT_LEG_PCTS = (60.0, 20.0, 20.0)  # 60/20/20 exit across TP1/TP2/TP3
BREAKEVEN_BUFFER_PCT = 0.0020  # +0.20% breakeven buffer after TP1 (ALBROX)

# ── calibration round 2026-12-27 (owner-approved; baseline CALIB-BASELINE-20261227) ──
RISK_BUDGET_USD = 10.0         # max $ at risk per trade (1% of $1,000) at the initial stop
MIN_MARGIN_USD = 10.0          # smallest tradable margin after risk-based shrinking
# Volume tiers on 24h quote turnover (USD), descending floors:
#   (min_usd24, margin_cap_usd, leverage)
VOLUME_TIERS = (
    (7_000_000.0, 70.0, 20),
    (3_000_000.0, 50.0, 15),
    (500_000.0, 40.0, 12),
    (0.0, 20.0, 10),
)

__all__ = [
    "ACCOUNT_USD", "POSITION_PCT", "POSITION_USD",
    "LIVE_LEG_PCT", "SAFE_LEG_PCT", "EXIT_LEG_PCTS", "BREAKEVEN_BUFFER_PCT",
    "RISK_BUDGET_USD", "MIN_MARGIN_USD", "VOLUME_TIERS",
    "volume_tier", "margin_for_trade",
    "position_usd", "live_leg_usd", "safe_leg_usd",
    "exit_leg_usd", "exit_leg_pct", "be_gap_sl", "sl_distance_pct",
    "total_pnl", "expected_pnl_at", "exit_plan",
    "fmt_usd", "fmt_signed_usd", "fmt_pct",
    "money_block_lines", "hit_money_line", "close_money_lines",
]


def position_usd() -> float:
    """Notional $ per position (10% of the capital)."""
    return float(POSITION_USD)


def live_leg_usd() -> float:
    return float(POSITION_USD * LIVE_LEG_PCT / 100.0)


def safe_leg_usd() -> float:
    return float(POSITION_USD * SAFE_LEG_PCT / 100.0)


def exit_leg_pct(index: int) -> float:
    """Exit leg percentage (0–2 → TP1/TP2/TP3)."""
    if 0 <= int(index) < len(EXIT_LEG_PCTS):
        return float(EXIT_LEG_PCTS[int(index)])
    return 0.0


def exit_leg_usd(index: int, position: float | None = None) -> float:
    pos = float(position or position_usd())
    return float(pos * exit_leg_pct(index) / 100.0)


def _sign(direction: str) -> float:
    return 1.0 if str(direction or "").upper() == "LONG" else -1.0


def be_gap_sl(entry: float, direction: str) -> float:
    """Trailing-stop breakeven level = just above entry (ALBROX: +0.20%)."""
    e = float(entry or 0.0)
    if e <= 0:
        return 0.0
    return e * (1.0 + _sign(direction) * BREAKEVEN_BUFFER_PCT)


def sl_distance_pct(direction: str, entry: float, sl: float) -> float:
    """Risk distance as a fraction of entry (0.0 when impossible)."""
    e = float(entry or 0.0)
    s = float(sl or 0.0)
    if e <= 0 or s <= 0:
        return 0.0
    dist = (e - s) if _sign(direction) > 0 else (s - e)
    if dist <= 0:
        return 0.0
    return dist / e


def volume_tier(usd24: float) -> tuple[float, int, str]:
    """(margin_cap_usd, leverage, label) for a symbol's 24h USD turnover.

    Calibration 2026-12-27 (owner proposal, professionalised): thin coins
    trade smaller and with less leverage; unknown/zero turnover falls into
    the safest tier.
    """
    v = float(usd24 or 0.0)
    for floor, margin, lev in VOLUME_TIERS:
        if v >= floor:
            if floor >= 7_000_000.0:
                label = "حجم ۲۴ ساعته بالای ۷ میلیون دلار"
            elif floor >= 3_000_000.0:
                label = "حجم ۲۴ ساعته بین ۳ تا ۷ میلیون دلار"
            elif floor >= 500_000.0:
                label = "حجم ۲۴ ساعته بین ۵۰۰ هزار تا ۳ میلیون دلار"
            else:
                label = "حجم ۲۴ ساعته زیر ۵۰۰ هزار دلار"
            return float(margin), int(lev), label
    return 20.0, 10, "حجم ۲۴ ساعته زیر ۵۰۰ هزار دلار"


def margin_for_trade(usd24: float, entry: float, stop: float,
                     direction: str, *,
                     risk_budget_usd: float = RISK_BUDGET_USD) -> dict[str, Any]:
    """Risk-distance-aware margin for one trade (calibration 2026-12-27).

    margin = min(tier cap, risk_budget / (leverage x stop_fraction)), floored at
    MIN_MARGIN_USD.  The stop is NEVER moved to fit the size — when the
    structural stop is wide the position shrinks instead, so the $ risk at
    the initial stop is capped at the risk budget whatever the coin.
    """
    cap, lev, label = volume_tier(usd24)
    frac = sl_distance_pct(direction, entry, stop)
    budget = float(risk_budget_usd or RISK_BUDGET_USD)
    risk_based = (budget / (lev * frac)) if frac > 0 else cap
    margin = min(cap, risk_based)
    if margin < MIN_MARGIN_USD:
        margin = MIN_MARGIN_USD
    return {
        "margin_usd": round(float(margin), 2),
        "leverage": int(lev),
        "tier_cap_usd": float(cap),
        "tier_label": label,
        "stop_frac": float(frac),
        "risk_usd": round(float(margin) * float(lev) * float(frac), 2),
    }


def _position_pct_fa(pos: float) -> str:
    """Position share of the $1,000 capital as Persian card text."""
    if abs(float(pos or 0.0) - POSITION_USD) < 0.01:
        return "۱۰٪"
    return f"{float(pos or 0.0) / ACCOUNT_USD * 100.0:.1f}٪"


def realized_leg_pnl(direction: str, entry: float, exit_px: float,
                     usd_amount: float) -> float:
    """Signed $ PnL for ``usd_amount`` of notional moved entry→exit_px."""
    e = float(entry or 0.0)
    px = float(exit_px or 0.0)
    usd = float(usd_amount or 0.0)
    if e <= 0 or px <= 0 or usd <= 0:
        return 0.0
    return usd * _sign(direction) * (px - e) / e


def _notional(position: float | None = None,
              leverage: int | None = None) -> tuple[float, float, float]:
    """(margin, leverage, notional) — owner 2026-12-26: the $100 position
    is MARGIN; at 20x the traded notional is $2,000 (first leg $60 -> $1,200).
    The original ALBROX result cards computed ``margin x leverage x pnl%``
    the same way; ``money_block_lines`` once only *displayed* the leverage,
    understating every $ figure on VSM cards 20x (MOVE card: $11 shown for
    what is really $220)."""
    margin = float(position or position_usd())
    lev = float(leverage or 1)
    return margin, lev, margin * lev


def exit_plan(direction: str, entry: float, targets: Sequence[float],
              *, position: float | None = None,
              leverage: int | None = None) -> list[dict[str, Any]]:
    """The exit plan: 60% at TP1, 20% at TP2, 20% at TP3 (owner 2026-12-24).

    Returns per-target rows: ``{target, leg_pct, leg_usd, pnl_usd, pnl_pct,
    cum_usd, cum_pct}`` — the cumulative PnL after that leg, for the card's
    «سود/زیان تقریبی هر هدف» line.  ``leg_usd`` is the NOTIONAL leg (margin
    x leverage); ``pnl_pct``/``cum_pct`` are returns ON MARGIN (price move
    x leverage), matching the original win-rate card semantics.
    """
    margin, lev, notional = _notional(position, leverage)
    e = float(entry or 0.0)
    rows: list[dict[str, Any]] = []
    cum_usd = 0.0
    for i, tgt in enumerate(targets or ()):
        t = float(tgt or 0.0)
        if t <= 0 or i >= len(EXIT_LEG_PCTS):
            continue
        leg_pct = exit_leg_pct(i)
        leg_margin = margin * leg_pct / 100.0
        leg_usd = notional * leg_pct / 100.0
        pnl = realized_leg_pnl(direction, e, t, leg_usd)
        cum_usd += pnl
        rows.append({
            "target": t,
            "leg_pct": leg_pct,
            "leg_usd": leg_usd,
            "leg_margin_usd": leg_margin,
            "pnl_usd": pnl,
            "pnl_pct": (pnl / leg_margin * 100.0) if leg_margin > 0 else 0.0,
            "cum_usd": cum_usd,
            "cum_pct": (cum_usd / margin * 100.0) if margin > 0 else 0.0,
        })
    return rows


def total_pnl(direction: str, entry: float, *,
              tp1_px: float | None = None, tp2_px: float | None = None,
              tp3_px: float | None = None, exit_px: float = 0.0,
              position: float | None = None,
              leverage: int | None = None, **_compat) -> dict[str, Any]:
    """Total-position PnL with the 60/20/20 exit split.

    Each TP that was hit realizes its own leg (60% / 20% / 20% of the
    notional) at the TP price; the remainder of the position realizes at the
    final exit price.  ``position`` is the MARGIN; with ``leverage`` the
    legs trade margin × leverage (owner 2026-12-26) and ``total_pct`` is the
    return ON MARGIN.  Backward-compatible with the pre-2026-12-24 call
    signature (``tp1_hit=True`` was implied by ``tp1_px`` being given).
    """
    margin, _lev, notional = _notional(position, leverage)
    pos = notional
    e = float(entry or 0.0)
    exit_px = float(exit_px or 0.0)
    legs_hit: list[dict[str, Any]] = []
    realized = 0.0
    remaining = 1.0
    for i, px in enumerate((tp1_px, tp2_px, tp3_px)):
        v = float(px or 0.0)
        if v <= 0:
            continue
        leg_pct = exit_leg_pct(i)
        amt = pos * leg_pct / 100.0
        pnl = realized_leg_pnl(direction, e, v, amt)
        realized += pnl
        legs_hit.append({"index": i, "price": v, "pct": leg_pct,
                         "usd": amt, "pnl": pnl})
        remaining -= leg_pct / 100.0
    remainder_usd = pos * remaining
    remainder_pnl = realized_leg_pnl(direction, e, exit_px, remainder_usd) \
        if remaining > 1e-9 and exit_px > 0 else 0.0
    realized += remainder_pnl
    total = realized
    return {
        "tp1_hit": bool(tp1_px and float(tp1_px) > 0),
        "legs": legs_hit,
        # Backward-compatible keys (pre-2026-12-24 close cards): the 60% live
        # leg + the remainder (notional amounts when leverage is given).
        "live_usd": legs_hit[0]["usd"] if legs_hit else (pos if not legs_hit else 0.0),
        "safe_usd": remainder_usd,
        "live_leg_pnl": legs_hit[0]["pnl"] if legs_hit else (total if exit_px > 0 else 0.0),
        "safe_leg_pnl": remainder_pnl,
        "total_usd": total,
        "total_pct": (total / margin * 100.0) if margin > 0 else 0.0,
    }


def expected_pnl_at(direction: str, entry: float, targets: Sequence[float],
                    *, position: float | None = None,
                    leverage: int | None = None) -> list[dict[str, Any]]:
    """Gross $/% PnL of the FULL position (60%+40% notional) at each target.

    ``position`` is margin; with ``leverage`` the full notional trades and
    ``pnl_pct`` is the return on margin."""
    margin, _lev, notional = _notional(position, leverage)
    out: list[dict[str, Any]] = []
    for tgt in targets or ():
        t = float(tgt or 0.0)
        if t <= 0:
            continue
        pnl = realized_leg_pnl(direction, entry, t, notional)
        out.append({
            "target": t,
            "pnl_usd": pnl,
            "pnl_pct": (pnl / margin * 100.0) if margin > 0 else 0.0,
        })
    return out


# ── formatting ──────────────────────────────────────────────────────────

def fmt_usd(value: float) -> str:
    v = float(value or 0.0)
    return f"${abs(v):,.2f}"


def fmt_signed_usd(value: float) -> str:
    v = float(value or 0.0)
    return f"{'+' if v >= 0 else '-'}${abs(v):,.2f}"


def fmt_pct(value: float) -> str:
    v = float(value or 0.0)
    return f"{'+' if v >= 0 else ''}{v:.2f}%"


def _fmt_e2(e2: float | None) -> str:
    v = float(e2 or 0.0)
    return f" @ <code>{v:.6g}</code>" if v > 0 else ""


def _leg_pct_fa(pct: float) -> str:
    return f"{int(round(float(pct)))}٪"


def money_block_lines(*, entry: float, stop: float,
                      targets: Sequence[float] = (),
                      direction: str, e2: float | None = None,
                      leverage: int | None = None,
                      position: float | None = None,
                      header: str | None = None,
                      tier_label: str | None = None) -> list[str]:
    """The «مدیریت سرمایه» section of the initial VSM card — Persian-only.

    Calibration 2026-12-27: single-entry plan (e2 removed by owner law) —
    the whole margin enters at the refined structural entry; ``position``
    is that margin and ``tier_label`` carries the 24h-volume tier.  Passing
    an explicit ``e2`` keeps the legacy two-zone rendering (spot cards and
    old callers).  Exit plan unchanged: 60% TP1 + 20% TP2 + 20% TP3.
    """
    pos, lev, notional = _notional(position, leverage)
    e = float(entry or 0.0)
    live_amt = pos * LIVE_LEG_PCT / 100.0
    safe_amt = pos * SAFE_LEG_PCT / 100.0
    has_lev = lev > 1.0
    live_notional = (f" · <b>{fmt_usd(live_amt * lev)}</b> با اهرم {int(lev)}×"
                     if has_lev else "")
    safe_notional = (f" · <b>{fmt_usd(safe_amt * lev)}</b> با اهرم {int(lev)}×"
                     if has_lev else "")
    risk_pct = sl_distance_pct(direction, e, float(stop or 0.0))
    lines = [
        f"💰 <b>{header or 'مدیریت سرمایه (کراس)'}</b>",
        f"💵 <b>سرمایه کل:</b> <code>{int(ACCOUNT_USD):,}</code> دلار · "
        f"<b>ورود به هر معامله:</b> {_position_pct_fa(pos)} (<code>{fmt_usd(pos)}</code> مارجین)"
        + (f" · <b>پوزیشن با اهرم {int(lev)}×:</b> <code>{fmt_usd(notional)}</code>"
             if has_lev else ""),
    ]
    if tier_label:
        lines.append(f"🏷 <b>رده‌ی حجم:</b> {tier_label}")
    if e2 is None:
        lines += [
            "",
            "🟢 <b>ورود — تک‌نقطه‌ای (کل مارجین در نقطه‌ی ورود):</b>",
            f"• <b>ورود:</b> <code>{fmt_usd(pos)}</code> مارجین"
            + (f" · <b>{fmt_usd(notional)}</b> با اهرم {int(lev)}×" if has_lev else ""),
            "",
        ]
    else:
        lines += [
            "",
            "🟢 <b>ورود — دو ناحیه (۶۰٪ / ۴۰٪):</b>",
            f"• <b>بخش اول — ناحیه‌ی زنده (۶۰٪ · {fmt_usd(live_amt)}):</b> "
            f"<b><code>{fmt_usd(live_amt)}</code></b>{live_notional}",
            f"• <b>بخش دوم — ناحیه‌ی امن / ورود دوم (۴۰٪ · {fmt_usd(safe_amt)}):</b> "
            f"<b><code>{fmt_usd(safe_amt)}</code></b>{safe_notional}{_fmt_e2(e2)}",
            "",
        ]
    lines.append(
        f"🧮 <b>ریسک ورود تا استاپ:</b> <code>{risk_pct * 100.0:.2f}٪</code>"
        f" ≈ <code>{fmt_usd(notional * risk_pct)}</code>"
        + (f" · <b>اهرم:</b> {int(lev)}×" if has_lev else ""))
    plan = exit_plan(direction, e, targets, position=pos, leverage=leverage)
    if plan:
        lines.append("")
        lines.append("🎯 <b>خروج — سه هدف (۶۰٪ / ۲۰٪ / ۲۰٪):</b>")
        for i, row in enumerate(plan):
            label = f"TP{i + 1}"
            lines.append(
                f"• <b>{label}</b> <code>{row['target']:.6g}</code> · "
                f"{_leg_pct_fa(row['leg_pct'])} (<b>{fmt_usd(row['leg_usd'])}</b>) · "
                f"<b>{fmt_signed_usd(row['pnl_usd'])}</b> ({fmt_pct(row['pnl_pct'])}) · "
                f"<b>جمع:</b> {fmt_signed_usd(row['cum_usd'])} ({fmt_pct(row['cum_pct'])})")
    return lines


def hit_money_line(*, direction: str, entry: float, price: float,
                   tp_index: int = 1, position: float | None = None,
                   leverage: int | None = None) -> str:
    """One line on TP-hit cards: the leg that closes at that TP (60% / 20% / 20%).

    With ``leverage`` the leg trades margin x leverage and the % is the
    return on the margin leg (price move x leverage)."""
    pos, lev, notional = _notional(position, leverage)
    e = float(entry or 0.0)
    px = float(price or 0.0)
    idx = max(0, min(int(tp_index or 1) - 1, 2))
    leg_margin = pos * exit_leg_pct(idx) / 100.0
    leg_usd = notional * exit_leg_pct(idx) / 100.0
    pnl = realized_leg_pnl(direction, e, px, leg_usd)
    pct = (pnl / leg_margin * 100.0) if leg_margin > 0 else 0.0
    leg_fa = f"۶۰٪" if exit_leg_pct(idx) >= 60.0 else "۲۰٪"
    lev_txt = f" · اهرم {int(lev)}×" if lev > 1.0 else ""
    return (
        f"💸 <b>سود/زیان معامله ({_position_pct_fa(pos)} · {fmt_usd(pos)} · بخش {leg_fa}{lev_txt}):</b> "
        f"<b>{fmt_signed_usd(pnl)}</b> ({fmt_pct(pct)})"
    )


def close_money_lines(direction: str, entry: float, *,
                      tp1_px: float | None = None, tp2_px: float | None = None,
                      tp3_px: float | None = None, tp1_hit: bool = False,
                      exit_px: float, reason: str,
                      position: float | None = None,
                      leverage: int | None = None) -> list[str]:
    """The money-management lines of the final close card — Persian-only.

    The 60/20/20 exit structure: the 60% leg realizes at TP1, the 20% legs
    at TP2/TP3, and the remainder at the final exit price.  With
    ``leverage`` all $ figures are on the leveraged notional and the total
    % is the return on the $100 margin.
    """
    pos, _lev, _notional_v = _notional(position, leverage)
    total = total_pnl(direction, entry, tp1_px=tp1_px, tp2_px=tp2_px,
                      tp3_px=tp3_px, exit_px=exit_px, position=pos,
                      leverage=leverage)
    tp1_px_v = float(tp1_px or 0.0)
    tp1_hit_eff = bool(tp1_hit or tp1_px_v > 0)
    # Owner 2026-12-22: a position that touched TP1 (or was in profit when it
    # closed) is a WIN — including the breakeven trailing exit after TP1.
    win = (_is_win_reason(reason)
           or (tp1_hit_eff and tp1_px_v > 0)
           or float(total.get("total_usd") or 0.0) > 0)
    lines = [
        f"💰 <b>سود/زیان نهایی معامله (کراس · {fmt_usd(pos)}):</b> "
        f"<b>{fmt_signed_usd(total['total_usd'])}</b> ({fmt_pct(total['total_pct'])})",
    ]
    leg_names = ("بخش اول — قیمت زنده (۶۰٪)", "بخش دوم — هدف دوم (۲۰٪)",
                 "بخش سوم — هدف سوم (۲۰٪)")
    parts: list[str] = []
    for leg in total["legs"]:
        idx = int(leg["index"])
        name = leg_names[idx] if idx < len(leg_names) else f"بخش {idx + 1}"
        parts.append(f"<b>{name}</b> · <b>{fmt_signed_usd(leg['pnl'])}</b>")
    remainder = float(total["safe_usd"] or 0.0)
    if remainder > 0:
        parts.append(
            f"<b>بخش دوم — نقطه‌ی امن / باقی‌مانده ({remainder:.0f}$)</b> · "
            f"<b>{fmt_signed_usd(total['safe_leg_pnl'])}</b>")
    if parts:
        lines.append("▪️ " + " · ".join(parts))
    outcome = "🟢 <b>وین پوزیشن</b>" if win else "🔴 <b>لوز پوزیشن</b>"
    lines.append(f"{outcome} · {reason_fa(reason)}")
    return lines


# ── close-reason labels (Persian) ────────────────────────────────────────
_REASON_FA = {
    "CLOSED_TP3": "بستن با هدف سوم (TP3)",
    "CLOSED_WIN_TRAIL": "خروج در نقطه ورود بعد از تاچ هدف اول (TP1)",
    "CLOSED_WIN_TRAIL_TP2": "خروج تریلینگ بعد از هدف اول و دوم (TP1 + TP2)",
    "CLOSED_WIN_EMERGENCY": "خروج اضطراری بعد از هدف اول",
    "CLOSED_EMERGENCY": "خروج اضطراری",
    "CLOSED_TIME_STOP": "بستن زمانی (بدون پیشرفت کافی)",
    "CLOSED_ZONE_EXIT": "خروج در زون مهم",
    "CLOSED_SL": "حد ضرر",
    "CLOSED_VIP_CAP_LOSS": "مدیریت سرمایه VIP — حد ضرر ۱۵ دلاری",
    "CLOSED_VIP_CAP_PROFIT": "مدیریت سرمایه VIP — قفل سود ۳۰ دلاری / تریل ۱۵ دلاری",
}


def reason_fa(reason: str) -> str:
    """Persian label for a close reason code (raw code kept when unknown)."""
    r = str(reason or "").strip().upper()
    if not r:
        return "بستن معامله"
    return _REASON_FA.get(r, r)


def _is_win_reason(reason: str) -> bool:
    r = str(reason or "").upper()
    return (r.startswith("CLOSED_TP3") or r.startswith("CLOSED_WIN"))
