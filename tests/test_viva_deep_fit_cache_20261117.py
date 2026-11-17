"""Deep edge fitting is cached per tape candle; live monitoring stays cheap."""
from types import SimpleNamespace
import pandas as pd
from analysis import pattern_engine as pe


def test_edge_fit_cache_reuses_same_window_and_refits_on_new_candle(monkeypatch):
    pe._EDGE_FIT_CACHE.clear()
    calls = []

    def fake_fit(frame, side, cfg, n):
        calls.append(side)
        return SimpleNamespace(side=side, first_index=0, last_index=n)

    monkeypatch.setattr(pe, "fit_edge_line", fake_fit)
    cfg = SimpleNamespace(min_touches=3)
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-11-01", periods=100, freq="4h", tz="UTC"),
        "close": range(100),
    })
    a = pe._fit_edges_cached(frame, cfg, "BTCUSDT", "4h")
    b = pe._fit_edges_cached(frame.copy(), cfg, "BTCUSDT", "4h")
    assert a == b
    assert calls == ["HIGH", "LOW"]

    next_frame = pd.concat([
        frame.iloc[1:],
        pd.DataFrame({"timestamp": [pd.Timestamp("2026-11-17T00:00:00Z")],
                      "close": [100]}),
    ], ignore_index=True)
    pe._fit_edges_cached(next_frame, cfg, "BTCUSDT", "4h")
    assert calls == ["HIGH", "LOW", "HIGH", "LOW"]
