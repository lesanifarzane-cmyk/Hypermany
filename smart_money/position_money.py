"""VSM money management — owner rules 2026-12-22.

Per-position rule set (VSM cards):
- Capital: $1,000 (CROSS margin).
- Position: 10% of capital = $100 entry per position.
- Entry split («one leg at live price, one at safe entry»):
  60% of the position ($60) at the live/trigger price and
  40% of the position ($40) at the safe-entry / second entry (e2).
- Bit-ahead exit semantics: after TP1 the position is in profit.  At TP1 the
  60% leg ($60) is realised at the live price; the remaining 40% ($40)
  continues — its trailing stop rides to just above entry (breakeven + 0.20%
  buffer, ALBROX policy), then to TP1 after TP2.
- Outcome: a position that touched TP1 (or more generally, is in profit when
  it closes) is a WIN — including the breakeven exit after TP1, which is
  «خروج در نقطه ورود بعد از تاچ تی پی یک» and never a loss.
- Emergency exit: while in profit, if the alert-side flow fades (sell-heavy
  in a LONG / buy-heavy in a SHORT) OR a closed-candle reversal pattern
  appears on the monitor timeframe → immediate exit.  Same engine family
  as the wallet pipeline (detect_reversal_candle + ATR/SMA gates).
- Emergency-exit + win semantics: a position that hit TP1 and then rides the
  trailing stop, or exits by emergency-exit, is a WIN.

All math is pure over plain floats so it stays fully unit-testable.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

# ── owner rules (2026-12-22) ────────────────────────────────────────────
ACCOUNT_USD = 1_000.0
POSITION_PCT = 0.10            # 10% of the capital per position
POSITION_USD = 100.0           # $1,000 × 10%
LIVE_LEG_PCT = 60.0            # 60% of the position at the live price at TP1
SAFE_LEG_PCT = 40.0            # 40% of the position at the safe entry (e2)
BREAKEVEN_BUFFER_PCT = 0.0020  # +0.20% breakeven buffer after TP1 (ALBROX)

__all__ = [
    "ACCOUNT_USD", "POSITION_PCT", "POSITION_USD",
    "LIVE_LEG_PCT", "SAFE_LEG_PCT", "BREAKEVEN_BUFFER_PCT",
    "position_usd", "live_leg_usd", "safe_leg_usd",
    "be_gap_sl", "sl_distance_pct",
    "total_pnl", "expected_pnl_at",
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


def realized_leg_pnl(direction: str, entry: float, exit_px: float,
                     usd_amount: float) -> float:
    """Signed $ PnL for ``usd_amount`` of notional moved entry→exit_px."""
    e = float(entry or 0.0)
    px = float(exit_px or 0.0)
    usd = float(usd_amount or 0.0)
    if e <= 0 or px <= 0 or usd <= 0:
        return 0.0
    return usd * _sign(direction) * (px - e) / e


def total_pnl(direction: str, entry: float, *,
              tp1_px: float | None = None, exit_px: float,
              tp1_hit: bool = False,
              position: float | None = None) -> dict[str, Any]:
    """Total-position PnL with the 60/40 entry split.

    TP1 hit: 60% of the position realises at the live price at TP1; the
    remaining 40% realises at the final exit price.  No TP1: the whole
    position realises at the final exit price.
    """
    pos = float(position or position_usd())
    if tp1_hit and tp1_px and float(tp1_px) > 0:
        live_amt = pos * LIVE_LEG_PCT / 100.0
        safe_amt = pos * SAFE_LEG_PCT / 100.0
        live = realized_leg_pnl(direction, entry, float(tp1_px), live_amt)
        safe = realized_leg_pnl(direction, entry, float(exit_px or 0.0), safe_amt)
        total = live + safe
        return {
            "tp1_hit": True,
            "live_usd": live_amt, "safe_usd": safe_amt,
            "live_leg_pnl": live, "safe_leg_pnl": safe,
            "total_usd": total,
            "total_pct": (total / pos * 100.0) if pos > 0 else 0.0,
        }
    total = realized_leg_pnl(direction, entry, float(exit_px or 0.0), pos)
    return {
        "tp1_hit": False,
        "live_usd": pos, "safe_usd": 0.0,
        "live_leg_pnl": total, "safe_leg_pnl": 0.0,
        "total_usd": total,
        "total_pct": (total / pos * 100.0) if pos > 0 else 0.0,
    }


def expected_pnl_at(direction: str, entry: float, targets: Sequence[float],
                    *, position: float | None = None) -> list[dict[str, Any]]:
    """Gross $/% PnL of the FULL position (60%+40% notional) at each target."""
    pos = float(position or position_usd())
    out: list[dict[str, Any]] = []
    for tgt in targets or ():
        t = float(tgt or 0.0)
        if t <= 0:
            continue
        pnl = realized_leg_pnl(direction, entry, t, pos)
        out.append({
            "target": t,
            "pnl_usd": pnl,
            "pnl_pct": (pnl / pos * 100.0) if pos > 0 else 0.0,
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


def money_block_lines(*, entry: float, stop: float,
                      targets: Sequence[float] = (),
                      direction: str, e2: float | None = None,
                      leverage: int | None = None,
                      position: float | None = None) -> list[str]:
    """The «مدیریت سرمایه» section of the initial VSM card."""
    pos = float(position or position_usd())
    e = float(entry or 0.0)
    live_amt = pos * LIVE_LEG_PCT / 100.0
    safe_amt = pos * SAFE_LEG_PCT / 100.0
    risk_pct = sl_distance_pct(direction, e, float(stop or 0.0))
    lines = [
        "💰 <b>مدیریت سرمایه (کراس)</b>",
        f"💵 <b>سرمایه:</b> <code>{int(ACCOUNT_USD):,}</code> دلار · "
        f"<b>ورود هر پوزیشن:</b> ۱۰٪ = <code>{fmt_usd(pos)}</code>",
        f"⚡️ <b>E1 «قیمت لایو»:</b> <b>۶۰٪ ({fmt_usd(live_amt)})</b>"
        f" · 🛡️ <b>E2 «نقطه‌ی امن / ورود دوم»:</b> <b>۴۰٪ ({fmt_usd(safe_amt)})</b>"
        + _fmt_e2(e2),
        f"🧮 <b>ریسک ورود→استاپ:</b> <code>{risk_pct * 100.0:.2f}%</code> "
        f"≈ <code>{fmt_usd(pos * risk_pct)}</code>"
        + (f" · <b>اهرم پیشنهادی:</b> {int(leverage)}×" if leverage else ""),
    ]
    legs = expected_pnl_at(direction, e, targets, position=pos)
    if legs:
        leg_txt = " · ".join(
            f"TP{i + 1} <b>{fmt_signed_usd(x['pnl_usd'])}</b> ({fmt_pct(x['pnl_pct'])})"
            for i, x in enumerate(legs))
        lines.append(f"🎯 <b>سود/زیان تقریبی هر هدف:</b> {leg_txt}")
    return lines


def hit_money_line(*, direction: str, entry: float, price: float,
                   position: float | None = None) -> str:
    """One line on TP-hit cards: live-leg PnL at the hit price."""
    pos = float(position or position_usd())
    e = float(entry or 0.0)
    px = float(price or 0.0)
    pnl = realized_leg_pnl(direction, e, px, pos)
    pct = (pnl / pos * 100.0) if pos > 0 else 0.0
    return (
        f"💸 <b>سود/زیان پوزیشن (۱۰٪ · {fmt_usd(pos)}):</b> "
        f"<b>{fmt_signed_usd(pnl)}</b> ({fmt_pct(pct)})"
    )


def close_money_lines(direction: str, entry: float, *,
                      tp1_px: float | None = None, tp1_hit: bool,
                      exit_px: float, reason: str,
                      position: float | None = None) -> list[str]:
    """The money-management lines of the final close card."""
    pos = float(position or position_usd())
    total = total_pnl(direction, entry, tp1_px=tp1_px, exit_px=exit_px,
                      tp1_hit=tp1_hit, position=pos)
    win = _is_win_reason(reason)
    lines = [
        f"💰 <b>سود/زیان نهایی (پوزیشن {fmt_usd(pos)} · کراس):</b> "
        f"<b>{fmt_signed_usd(total['total_usd'])}</b> ({fmt_pct(total['total_pct'])})",
    ]
    if total["tp1_hit"]:
        lines.append(
            f"• <b>E1 «قیمت لایو» (۶۰٪ · {fmt_usd(total['live_usd'])}):</b> "
            f"<b>{fmt_signed_usd(total['live_leg_pnl'])}</b> · "
            f"<b>E2 «نقطه‌ی امن» (۴۰٪ · {fmt_usd(total['safe_usd'])}):</b> "
            f"<b>{fmt_signed_usd(total['safe_leg_pnl'])}</b>")
    outcome = "🟢 وین پوزیشن" if win else "🔴 لوز پوزیشن"
    lines.append(f"{outcome} · {reason}")
    return lines


def _is_win_reason(reason: str) -> bool:
    r = str(reason or "").upper()
    return (r.startswith("CLOSED_TP3") or r.startswith("CLOSED_WIN"))
