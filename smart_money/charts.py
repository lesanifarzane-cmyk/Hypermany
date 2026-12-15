"""Position charts for the details channel (VIVASMC-Chanel).

Candles come from Ourbit's public futures kline REST (no wallet data, no
trading). The chart marks the entry price and time only. Stops and targets are
set by the owner's rules; no trailing stop is drawn or applied here.
"""
from __future__ import annotations

import io
import json
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Mapping

OURBIT_KLINE = "https://futures.ourbit.com/api/v1/contract/kline/{symbol}"
DETAILS_TITLE = "VIVASMC-Chanel"


def fetch_ourbit_candles(symbol: str, *, end_ms: int, hours: int = 72,
                         opener=None) -> list[dict[str, float]]:
    """Hourly candles ending at ``end_ms``. Raises on transport failure."""
    end_s = int(end_ms // 1000)
    start_s = end_s - hours * 3600
    url = (OURBIT_KLINE.format(symbol=symbol)
           + f"?interval=Min60&start={start_s}&end={end_s}")
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    opener = opener or urllib.request.urlopen
    with opener(request, timeout=20) as response:
        data = json.loads(response.read().decode("utf-8")).get("data") or {}
    rows = []
    for t, o, h, lo, c in zip(data.get("time", []), data.get("open", []),
                              data.get("high", []), data.get("low", []),
                              data.get("close", [])):
        rows.append({"t": float(t), "o": float(o), "h": float(h),
                     "l": float(lo), "c": float(c)})
    if not rows:
        raise ValueError(f"no Ourbit candles for {symbol}")
    return rows


def render_position_chart(candles: list[dict[str, float]], *, symbol: str,
                          direction: str, entry_price: Decimal,
                          entry_time_ms: int) -> bytes:
    """PNG bytes: candles with the entry level and entry time marked."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import pandas as pd

    frame = pd.DataFrame(candles)
    frame["date"] = pd.to_datetime(frame["t"], unit="s", utc=True)
    frame = frame.set_index("date")[["o", "h", "l", "c"]]
    frame.columns = ["open", "high", "low", "close"]

    fig, ax = plt.subplots(figsize=(10, 5.5), dpi=110)
    x = list(range(len(frame)))
    for i, row in enumerate(frame.itertuples()):
        color = "#1b9e4b" if row.close >= row.open else "#d62c2c"
        ax.plot([i, i], [row.low, row.high], color=color, linewidth=1)
        lo, hi = sorted([row.open, row.close])
        ax.add_patch(plt.Rectangle((i - 0.3, lo), 0.6, max(hi - lo, 1e-12), color=color))
    entry = float(entry_price)
    ax.axhline(entry, color="#1f5fbf", linestyle="--", linewidth=1.2)
    ax.text(0.01, entry, f" ورود {entry:g}", transform=ax.get_yaxis_transform(),
            va="bottom", color="#1f5fbf", fontsize=9)
    entry_dt = datetime.fromtimestamp(int(entry_time_ms) / 1000, tz=timezone.utc)
    nearest = min(range(len(frame)),
                  key=lambda i: abs(frame.index[i].timestamp() - entry_dt.timestamp()))
    ax.axvline(nearest, color="#1f5fbf", linewidth=0.8, alpha=0.5)
    side = "لانگ" if str(direction).upper().startswith("LONG") or str(direction).upper() == "OPEN LONG" else "شورت"
    ax.set_title(f"{symbol} · {side} · ورود {entry_dt.strftime('%Y-%m-%d %H:%M')} UTC", fontsize=11)
    ax.set_xticks([])
    ax.grid(alpha=0.2)
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", bbox_inches="tight")
    plt.close(fig)
    return buffer.getvalue()


def chart_caption(event: Any, *, symbol: str) -> str:
    """Caption that links the chart to its initial alert by event ID."""
    entry = float(getattr(event, "entry_price", 0) or 0)
    when = datetime.fromtimestamp(int(event.event_time_ms) / 1000, tz=timezone.utc)
    return (f"🔗 شناسه: {event.event_id}\n"
            f"نماد: {symbol} | جهت: {event.direction}\n"
            f"ورود: {entry:g} | زمان: {when.strftime('%Y-%m-%d %H:%M')} UTC")


OURBIT_TICKER = "https://futures.ourbit.com/api/v1/contract/ticker"


def load_ourbit_catalogue(opener=None) -> dict[str, object]:
    """Listed Ourbit USDT contracts keyed by raw symbol (one public call)."""
    request = urllib.request.Request(OURBIT_TICKER, headers={"User-Agent": "Mozilla/5.0"})
    opener = opener or urllib.request.urlopen
    with opener(request, timeout=20) as response:
        rows = json.loads(response.read().decode("utf-8")).get("data") or []
    return {str(r.get("symbol")): r for r in rows if str(r.get("symbol", "")).endswith("_USDT")}


def make_symbol_resolver(catalogue_loader=load_ourbit_catalogue):
    """Hyperliquid coin -> Ourbit symbol, using a catalogue cached per process."""
    from smart_money.symbols import ourbit_symbol_for_hl_coin

    cache: dict[str, object] = {}

    def resolve(coin: str):
        if not cache:
            try:
                cache.update(catalogue_loader())
            except Exception:
                return None
        return ourbit_symbol_for_hl_coin(coin, cache)

    return resolve
