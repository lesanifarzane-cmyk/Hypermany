"""VIVA Smart Money Radar.

This package is intentionally independent from the VIVA signal engines.  It
reads public Hyperliquid data and produces monitoring events only; it contains
no order, signing, wallet-key, chart-rendering, or signal-routing code.
"""

__all__ = [
    "analytics", "classifier", "config", "discovery", "formatting", "hyperliquid",
    "ids", "models", "runtime", "store", "telegram",
]
