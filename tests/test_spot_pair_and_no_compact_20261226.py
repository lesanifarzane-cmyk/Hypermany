"""Owner 2026-12-26 (TRXUSDT/AAVEUSDT compact-card leak):

* Ourbit spot getters must normalize ``TRXUSDT`` → ``TRX_USDT`` (they
  appended ``_USDT`` blindly → ``TRXUSDT_USDT`` → empty klines/deals/
  depth → the full VSMS builder got no bars);
* the ignite legacy compact confirm ("✅ تایید ورود فوری" + registry-%
  targets) must NEVER publish for VSM/SPOT -- an unbuilt full card
  withholds the confirmation instead.
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    import data.ourbit as ob
    import data.ourbit_spot as ob_spot
    import data.venue_fallback as vf
    import smart_money.card_text as ct
    import smart_money.completed_volume as cv

    monkeypatch.setattr(vf, "_binance_futures_klines", lambda *a, **k: None)
    monkeypatch.setattr(vf, "_binance_spot_klines", lambda *a, **k: None)
    monkeypatch.setattr(vf, "_binance_spot_klines_vision", lambda *a, **k: None)
    monkeypatch.setattr(vf, "_bitget_spot_klines", lambda *a, **k: None)
    monkeypatch.setattr(ob, "get_ourbit_tickers", lambda use_cache=True: [])
    monkeypatch.setattr(ct, "fetch_live_price",
                        lambda sym, fallback=0.0: float(fallback or 0.0))
    monkeypatch.setattr(cv, "completed_volume_section", lambda *a, **k: "")
    monkeypatch.setattr(cv, "executed_flow_summary", lambda *a, **k: None)
    # speed: skip the venue throttle sleep in getter tests
    monkeypatch.setattr(ob_spot, "_OURBIT_MIN_INTERVAL", 0.0)


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def _capturing_getter(payload, seen: list):
    def getter(url, params=None, timeout=None):
        seen.append(dict(params or {}))
        return _Resp(payload)
    return getter


# ── pair normalization ───────────────────────────────────────────────────

def test_spot_pair_normalizes_all_caller_shapes():
    from data.ourbit_spot import _spot_pair
    assert _spot_pair("TRXUSDT") == "TRX_USDT"
    assert _spot_pair("TRX") == "TRX_USDT"
    assert _spot_pair("TRX_USDT") == "TRX_USDT"
    assert _spot_pair("trxusdt") == "TRX_USDT"
    assert _spot_pair("AAVEUSDT") == "AAVE_USDT"
    assert _spot_pair("") == ""


def test_spot_klines_getter_gets_canonical_pair():
    from data.ourbit_spot import get_ourbit_spot_klines
    seen: list = []
    payload = {"data": {
        "t": [1_800_000_000, 1_800_000_300, 1_800_000_600],
        "o": ["0.280", "0.281", "0.282"], "h": ["0.283"] * 3,
        "l": ["0.279"] * 3, "c": ["0.282", "0.283", "0.284"],
        "q": ["1000", "2000", "3000"], "v": ["283", "566", "849"]}}
    bars = get_ourbit_spot_klines("TRXUSDT", interval="Min5", limit=3,
                                  getter=_capturing_getter(payload, seen))
    assert seen and seen[0]["symbol"] == "TRX_USDT"
    assert len(bars) == 3 and bars[-1]["close"] == pytest.approx(0.284)


def test_spot_deals_getter_gets_canonical_pair():
    from data.ourbit_spot import get_ourbit_spot_deals
    seen: list = []
    payload = {"data": {"data": [
        {"p": "0.286", "q": "100", "T": 1, "t": 1_800_000_000_000}]}}
    deals = get_ourbit_spot_deals("AAVEUSDT",
                                  getter=_capturing_getter(payload, seen))
    assert seen and seen[0]["symbol"] == "AAVE_USDT"
    assert len(deals) == 1 and deals[0]["is_buy"] is True


def test_spot_depth_getter_gets_canonical_pair():
    from data.ourbit_spot import get_ourbit_spot_depth
    seen: list = []
    payload = {"data": {"bids": [["0.285", "10"]], "asks": [["0.287", "10"]]}}
    book = get_ourbit_spot_depth("TRXUSDT",
                                 getter=_capturing_getter(payload, seen))
    assert seen and seen[0]["symbol"] == "TRX_USDT"
    assert book["bids"] and book["asks"]


# ── ignite: no compact fallback for VSM/SPOT ─────────────────────────────

def _engine(lane_klines, lane_deals=None):
    from smart_money.volume_ignite import IgnitionEngine, VolumeIgnitionRegistry
    sent, charts = [], []

    def pub(text, lane):
        sent.append((text, lane))
        return 777

    def chart_pub(png, title, text, lane):
        charts.append((png, title, text, lane))
        return 880, 881

    eng = IgnitionEngine(
        ticker_fns={"VSM": lambda: [], "SPOT": lambda: []},
        lane_klines=lane_klines,
        lane_deals=lane_deals or {"VSM": lambda s: [], "SPOT": lambda s: []},
        publish=pub, chart_publish=chart_pub,
        registry=VolumeIgnitionRegistry(min_window_usd=0.0,
                                        min_minute_usd=0.0),
        now_fn=lambda: 1_800_000_000_000 / 1000.0,
    )
    return eng, sent, charts


_PAYLOAD = {
    "kind": "5m", "label_code": "VIVA-HYMY-ITRX001", "price": 0.28652,
    "ratio": 12.3, "ratio_5m": 12.3, "ratio_1m": 0.0,
    "vol_base": 220_821.0, "vol_usd": 63_335.0,
    "base_1m": 0.0, "usd_1m": 0.0,
    "buy_tokens": 150_000.0, "sell_tokens": 70_821.0,
    "bar_ms": 1_800_000_000_000 - 300_000,
}


def test_spot_confirm_with_no_bars_publishes_nothing(monkeypatch):
    import smart_money.completed_volume as cv
    monkeypatch.setattr(cv, "buy_sell_net", lambda *a, **k: {
        "buy_usd": 40_000.0, "sell_usd": 20_000.0, "net_usd": 20_000.0,
        "buy_share": 0.667, "source": "ourbit_spot_deals"})
    eng, sent, charts = _engine(
        {"SPOT": lambda s, i, l: [], "VSM": lambda s, i, l: []})
    eng._burst_lane["TRXUSDT"] = "SPOT"
    eng._confirm("TRXUSDT", dict(_PAYLOAD), lane="SPOT")
    # Full builder cannot build (no bars) -> WITHHELD, never compact.
    assert sent == [] and charts == []


def test_vsm_confirm_with_no_bars_publishes_nothing():
    eng, sent, charts = _engine(
        {"SPOT": lambda s, i, l: [], "VSM": lambda s, i, l: []})
    eng._burst_lane["TRXUSDT"] = "VSM"
    eng._confirm("TRXUSDT", dict(_PAYLOAD), lane="VSM")
    assert sent == [] and charts == []


def test_spot_confirm_full_card_via_runtime_loader_shape(monkeypatch):
    """End-to-end: runtime-style `_spot_klines("TRXUSDT")` against the REAL
    get_ourbit_spot_klines (venue-faithful fake getter: wrong pair → empty)
    must yield the full VSMS card, not the legacy compact."""
    import smart_money.completed_volume as cv
    import data.ourbit_spot as ob_spot
    monkeypatch.setattr(cv, "buy_sell_net", lambda *a, **k: {
        "buy_usd": 40_000.0, "sell_usd": 20_000.0, "net_usd": 20_000.0,
        "buy_share": 0.667, "source": "ourbit_spot_deals"})
    monkeypatch.setattr(ob_spot, "get_ourbit_spot_depth",
                        lambda sym, **k: {
                            "bids": [(0.285, 50_000.0)],
                            "asks": [(0.287, 50_000.0)]})

    n = 60
    t0 = 1_800_000_000
    cols = {
        "t": [t0 + i * 300 for i in range(n)],
        "o": [f"{0.28 + i * 0.0001:.4f}" for i in range(n)],
        "h": [f"{0.281 + i * 0.0001:.4f}" for i in range(n)],
        "l": [f"{0.279 + i * 0.0001:.4f}" for i in range(n)],
        "c": [f"{0.2805 + i * 0.0001:.4f}" for i in range(n)],
        "q": ["1000"] * n, "v": ["283"] * n,
    }

    def venue_getter(url, params=None, timeout=None):
        # Faithful venue: only the canonical pair returns data.
        if (params or {}).get("symbol") != "TRX_USDT":
            return _Resp({"data": {}})
        return _Resp({"data": cols})

    def runtime_spot_klines(sym, interval, limit):
        # Mirrors smart_money/runtime.py `_spot_klines` exactly.
        return ob_spot.get_ourbit_spot_klines(
            sym, interval={"5m": "Min5"}.get(str(interval), str(interval)),
            limit=int(limit), getter=venue_getter)

    eng, sent, charts = _engine(
        {"SPOT": runtime_spot_klines, "VSM": lambda s, i, l: []})
    eng._burst_lane["TRXUSDT"] = "SPOT"
    eng._confirm("TRXUSDT", dict(_PAYLOAD), lane="SPOT")
    texts = [t for t, _ in sent] + [c[2] for c in charts]
    assert len(texts) == 1
    text = texts[0]
    assert "VSMS · جریان سفارشات اسپات" in text
    assert "تایید ورود فوری" not in text.splitlines()[1]
