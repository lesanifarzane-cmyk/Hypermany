"""Standalone VIVA-style Smart Money Telegram copy.

This module intentionally does not import ``bot.messages_v7`` and cannot route
through the existing VIVA channels. It follows the same visual grammar only:
strong title/code, compact identity row, major-section rules, and Persian copy.
"""
from __future__ import annotations

import html
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from smart_money.tiers import TIER_LABEL_FA, wallet_tier, win_rate_pct_text
from smart_money.models import (
    EventType, MarketKind, PositionEvent, PositionState, WalletMetrics,
)


VIVA_SEP = "━" * 20
RADAR_SEP = "🔹" * 10
_IRAN = ZoneInfo("Asia/Tehran")
_EVENT_FA = {
    EventType.OPEN: "بازشدن پوزیشن",
    EventType.INCREASE: "افزایش پوزیشن",
    EventType.REDUCE: "کاهش پوزیشن",
    EventType.CLOSE: "بسته‌شدن پوزیشن",
    EventType.REVERSE: "چرخش جهت پوزیشن",
    EventType.LIQUIDATION: "لیکوییدشدن پوزیشن",
}
_EVENT_ICON = {
    EventType.OPEN: "✅", EventType.INCREASE: "➕", EventType.REDUCE: "➖",
    EventType.CLOSE: "🏁", EventType.REVERSE: "🔄", EventType.LIQUIDATION: "🚨",
}


def _e(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _n(value: Any, digits: int = 6) -> str:
    try:
        number = Decimal(str(value))
    except Exception:
        return "—"
    if number == 0:
        return "0"
    magnitude = abs(number)
    places = 2 if magnitude >= 1000 else 4 if magnitude >= 1 else digits
    text = f"{number:,.{places}f}".rstrip("0").rstrip(".")
    return text or "0"


def _time(time_ms: int) -> str:
    return datetime.fromtimestamp(time_ms / 1000.0, timezone.utc).astimezone(
        _IRAN).strftime("%Y-%m-%d %H:%M")


def _direction(size: Decimal) -> str:
    if size > 0:
        return "🟢 صعودی"
    if size < 0:
        return "🔴 نزولی"
    return "⚪ بسته"


def estimate_horizon(market: str, metrics: WalletMetrics | Mapping[str, Any] | None) \
        -> tuple[str, str, str]:
    if str(market).upper() == MarketKind.SPOT.value:
        return "SPOT HOLD", "متوسط", "برچسب رفتاری اسپات است، نه وعدهٔ مدت نگهداری"
    if isinstance(metrics, WalletMetrics):
        duration = metrics.average_trade_duration_hours
        samples = metrics.valid_closed_trades_90d
        complete = metrics.data_complete and not metrics.low_confidence_reason
    else:
        data = dict(metrics or {})
        duration = float(data.get("average_trade_duration_hours") or 0.0)
        samples = int(data.get("valid_closed_trades_90d") or 0)
        complete = bool(data.get("data_complete", False)) and not data.get(
            "low_confidence_reason")
    label = "SCALP" if duration and duration <= 18.0 else "SWING"
    confidence = "بالا" if complete and samples >= 50 else (
        "متوسط" if complete and samples >= 20 else "پایین")
    basis = (f"برآورد از میانگین {duration:.1f} ساعت و {samples} معاملهٔ معتبر"
             if duration and samples else
             "دادهٔ رفتاری کافی نیست؛ برآورد محافظه‌کارانه است")
    return label, confidence, basis


def format_event(event: PositionEvent, position: PositionState,
                 *, metrics: WalletMetrics | Mapping[str, Any] | None = None,
                 wallet_rank: int = 0, selection_tier: str = "",
                 awakened_after_days: int = 0) -> str:
    display_type = (EventType.LIQUIDATION
                    if event.event_type is EventType.LIQUIDATION
                    else event.base_event_type)
    event_label = _EVENT_FA[display_type]
    icon = _EVENT_ICON[display_type]
    horizon, _unused_confidence, horizon_basis = estimate_horizon(position.market, metrics)
    level = TIER_LABEL_FA.get(wallet_tier(metrics) or "", "بدون سطح")
    if wallet_tier(metrics):
        level = f"{wallet_tier(metrics)} · {level}"
    win_text = win_rate_pct_text(metrics)
    asset_label = (f"[SPOT] {event.asset}"
                   if str(position.market).upper() == "SPOT" else event.asset)
    wallet_short = f"{event.wallet[:6]}…{event.wallet[-4:]}"
    before = event.before_size
    after = event.after_size
    source_note = (
        "بازیابی‌شده پس از اتصال مجدد"
        if event.origin.value == "RECOVERY" else
        "مشاهده‌شده در پایش دوره‌ای API رسمی"
        if event.origin.value == "POLL" else
        "رویداد زندهٔ عمومی")
    rank = f"رتبهٔ رادار {wallet_rank}" if wallet_rank > 0 else "رتبه نامشخص"
    tier = ({
        "A_ALT_CORE": "Tier A • هستهٔ آلت‌کوینی سخت‌گیرانه",
        "B_PROVEN_CRYPTO": "Tier B • معامله‌گر کریپتوی اثبات‌شده",
    }.get(str(selection_tier), "Tier نامشخص"))
    price = event.fill_price or position.mark_price or position.entry_price
    pnl = event.realized_pnl
    title = (f"{icon} <b>رادار پول هوشمند | {event_label}</b>   "
             f"🆔 <code>{_e(event.position_id)}</code>")
    lines = [
        RADAR_SEP,
        title,
        "",
        f"🏦 نماد <b>{_e(asset_label)}</b> • {_e(position.market)} • {_direction(after)}",
        f"👤 کیف پول <code>{_e(wallet_short)}</code> • {_e(rank)}",
        f"🧩 لایهٔ انتخاب <b>{_e(tier)}</b>",
        f"🏅 سطح <b>{_e(level)}</b> • وین ریت {_e(win_text)}",
        f"🏷 افق تخمینی <b>{_e(horizon)}</b>",
        "",
        VIVA_SEP,
        f"📌 <b>{_e(event_label)}</b>",
        f"• اندازهٔ قبل: <b>{_n(before)}</b>",
        f"• اندازهٔ بعد: <b>{_n(after)}</b>",
        f"• قیمت ثبت‌شده: <b>{_n(price)}</b>",
    ]
    if (pnl != 0 or event.event_type is EventType.LIQUIDATION
            or event.base_event_type in {
                EventType.REDUCE, EventType.CLOSE, EventType.REVERSE}):
        lines.append(f"• سود و زیان محقق‌شدهٔ همین پرشدن: <b>{_n(pnl)}</b>")
    if event.base_event_type is EventType.REVERSE:
        lines.extend([
            "• این چرخش به‌صورت دو بخش حسابداری ثبت شده است:",
            "  ۱) بستن جهت قبلی   ۲) بازشدن جهت تازه",
        ])
    if event.event_type is EventType.LIQUIDATION:
        lines.append("• برچسب لیکویید فقط به‌دلیل شاهد صریح منبع اعمال شده است")
    if bool(event.details.get("new_asset_relative_to_ledger")):
        lines.append("🆕 دارایی تازه برای ledger رادار؛ این برچسب به‌معنای تازه‌لیست‌شدن نیست")
    if awakened_after_days > 0:
        lines.append(
            f"🌅 بیداری آلت‌کوین: نخستین فعالیت معتبر پس از {awakened_after_days} روز")
    lines.extend([
        VIVA_SEP,
        "🧭 <b>برداشت رفتاری</b>",
        f"• {_e(horizon_basis)}",
        f"• منشأ: {_e(source_note)}",
        f"• زمان ایران: {_e(_time(event.event_time_ms))}",
        VIVA_SEP,
        "⚠️ این پیام مشاهدهٔ فعالیت عمومی کیف پول است؛ سیگنال، توصیه یا اثبات قصد آینده نیست.",
        "📌 <b>VIVAMON-Labs-Pro • Smart Money Radar</b>",
    ])
    return "\n".join(lines)


def format_daily_report(*, day: str, rankings: list[WalletMetrics],
                        open_positions: list[PositionState],
                        events: list[PositionEvent],
                        freshness_ms: int,
                        lifecycle: Mapping[str, int] | None = None) -> str:
    realized30 = sum((item.realized_net_30d for item in rankings), Decimal("0"))
    unrealized = sum((item.unrealized_pnl for item in rankings), Decimal("0"))
    lines = [
        "📊 <b>گزارش روزانهٔ رادار پول هوشمند</b>",
        f"🗓 تاریخ: <b>{_e(day)}</b>",
        "",
        VIVA_SEP,
        "🏆 <b>رتبه‌بندی معتبر</b>",
    ]
    if rankings:
        for item in rankings[:10]:
            lines.append(
                f"• {item.rank}. <code>{_e(item.wallet[:6])}…{_e(item.wallet[-4:])}</code> "
                f"امتیاز {_n(item.score, 2)} • سود خالص ۳۰روزه {_n(item.realized_net_30d)} "
                f"• ضریب سود {_n(item.profit_factor_30d, 2)}")
    else:
        lines.append("• هنوز کیف پولی با نمونه و دادهٔ کامل واجد شرایط نیست")
    lines.extend([
        VIVA_SEP,
        "💼 <b>دفتر پوزیشن‌ها</b>",
        f"• پوزیشن باز: <b>{len(open_positions)}</b>",
        f"• تغییرهای ثبت‌شدهٔ روز: <b>{len(events)}</b>",
        f"• سود خالص محقق‌شدهٔ ۳۰روزهٔ رتبه‌بندی: <b>{_n(realized30)}</b>",
        f"• سود و زیان تحقق‌نیافتهٔ فعلی: <b>{_n(unrealized)}</b>",
    ])
    if lifecycle:
        lines.extend([
            VIVA_SEP,
            "🔄 <b>چرخهٔ کیف پول‌ها</b>",
            f"• زیر نظر: <b>{int(lifecycle.get('registry', 0))}</b>",
            f"• Tier A: <b>{int(lifecycle.get('tier_a', 0))}</b>",
            f"• Tier B: <b>{int(lifecycle.get('tier_b', 0))}</b>",
            f"• زنده: <b>{int(lifecycle.get('live', 0))}</b>",
            f"• داده ناقص: <b>{int(lifecycle.get('low_confidence', 0))}</b>",
        ])
    freshness = (_time(freshness_ms) if freshness_ms else "دادهٔ تازهٔ معتبر موجود نیست")
    lines.extend([
        VIVA_SEP,
        f"🕓 تازگی آخرین داده: <b>{_e(freshness)}</b>",
        "⚠️ realized و unrealized عمداً جدا هستند؛ این گزارش از ledger پایدار ساخته شده است.",
        "📌 <b>VIVAMON-Labs-Pro • Smart Money Radar</b>",
    ])
    return "\n".join(lines)
