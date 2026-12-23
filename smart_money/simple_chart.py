"""Lightweight candlestick chart for the auxiliary cards.

The VSM card has the full ALBROX chart pipeline; every other card (Spot
Hunter, 60-minute review / label / confirm) shows the SAME chart-first
shape — a candlestick chart with the live candle refit to the moment, the
live price line, and no text on the candles.  Renders with plain
matplotlib (Agg) — optional dependency, returns None honestly.
"""
from __future__ import annotations

import io
import time
from typing import Any, Mapping, Sequence


def render_candlestick_png(bars: Sequence[Mapping[str, Any]], *,
                          symbol: str, tf_label: str,
                          live_price: float = 0.0) -> bytes | None:
    """Render a clean candlestick chart; returns PNG bytes or None.

    ``bars`` rows: ``open/high/low/close`` + ``open_time_ms``.  Uses the
    last ~60 bars.  The live candle is refit to ``live_price`` (or the last
    close) so the chart never shows a stale future synthetic candle.
    """
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return None
    seq = [dict(b) for b in list(bars or ())]
    if len(seq) < 8:
        return None
    seq = seq[-60:]
    live = float(live_price or 0.0)
    if live <= 0:
        try:
            live = float(seq[-1].get("close") or 0.0)
        except Exception:
            live = 0.0
    if live <= 0:
        return None
    now_ms = int(time.time() * 1000)
    last = seq[-1]
    last_close_time = int(last.get("close_time_ms") or 0)
    if last_close_time >= now_ms:
        # Last row IS the forming candle — refit it.
        last["close"] = live
        last["high"] = max(float(last.get("high") or 0.0), live)
        last["low"] = min(float(last.get("low") or 0.0), live) if float(last.get("low") or 0.0) > 0 else live
        last["live"] = True
    else:
        slot = now_ms - (now_ms % 300_000)
        seq.append({
            "open_time_ms": slot,
            "open": float(last.get("close") or live),
            "high": max(float(last.get("close") or live), live),
            "low": min(float(last.get("close") or live), live),
            "close": live,
            "live": True,
        })
    hi_all = 0.0
    lo_all = 1e18
    for b in seq:
        o = float(b.get("open") or 0.0)
        c = float(b.get("close") or 0.0)
        h = max(float(b.get("high") or 0.0), o, c)
        l = min(float(b.get("low") or 0.0), o, c)
        if h <= 0:
            continue
        hi_all = max(hi_all, h)
        if l > 0:
            lo_all = min(lo_all, l)
    if hi_all <= 0 or lo_all >= hi_all:
        return None
    fig, ax = plt.subplots(figsize=(10.6, 5.6), dpi=160)
    fig.patch.set_facecolor("#0f1420")
    ax.set_facecolor("#0f1420")
    for i, b in enumerate(seq):
        o = float(b.get("open") or 0.0)
        c = float(b.get("close") or 0.0)
        h = max(float(b.get("high") or 0.0), o, c)
        l = min(float(b.get("low") or 0.0), o, c)
        live_row = bool(b.get("live"))
        color = "#22c55e" if c >= o else "#ef4444"
        edge = "#f8fafc" if live_row else color
        ax.plot([i, i], [l, h], color=edge,
                linewidth=2.6 if live_row else 1.4, zorder=3 if live_row else 2)
        ax.add_patch(plt.Rectangle(
            (i - 0.34, min(o, c)), 0.68, max(abs(c - o), 1e-12),
            facecolor=("#f2c94c" if live_row else color),
            edgecolor=edge, linewidth=2.0 if live_row else 1.2,
            zorder=4 if live_row else 3))
    # Live-price line + tag.
    ax.axhline(live, color="#94a3b8", linestyle=(0, (6, 4)), linewidth=1.1, zorder=1)
    ax.annotate(f"{live:.6g}", xy=(len(seq) - 0.5, live), xytext=(8, 0),
                textcoords="offset points",
                ha="left", va="center", fontsize=9, color="#e2e8f0",
                fontweight="bold")
    ax.set_xlim(-1.0, len(seq) - 0.5)
    pad = max((hi_all - lo_all) * 0.12, hi_all * 0.004, 1e-9)
    ax.set_ylim(lo_all - pad * 1.8, hi_all + pad * 1.8)
    ax.set_xticks([])
    ax.set_yticks([])
    for side in ("top", "right", "bottom", "left"):
        ax.spines[side].set_visible(False)
    ax.set_title(f"{symbol} · {tf_label}", color="#e2e8f0", fontsize=15,
                 fontweight="bold", pad=10)
    fig.tight_layout(pad=0.6)
    try:
        buf = io.BytesIO()
        fig.savefig(buf, format="png", facecolor=fig.get_facecolor(),
                    bbox_inches="tight", pad_inches=0.1)
        plt.close(fig)
        data = buf.getvalue()
        return data if data[:8] == b"\x89PNG\r\n\x1a\n" else None
    except Exception:
        try:
            plt.close(fig)
        except Exception:
            pass
        return None
