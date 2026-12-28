"""Owner 2026-12-29 spot laws:

* stables kept reappearing -- the fixed ticker list lags new listings,
  so stability is now a PATTERN law (is_stable_base) inside the shared
  purity gate used by spot hunter, ignite and the flow lane;
* professional volume microstructure in the spot scorer: RVOL
  percentile, close strength, ±2% book bid share, deal-delta
  momentum, effort-vs-result absorption flag (confluence grading);
* one-OPEN-position law: while a spot position is open, NO new
  standalone confirmation on that base (any cooldown state) -- severe
  moves ride short numbered domino UPDATE cards under the ORIGINAL
  unique code/thread with live price and change vs the confirmation;
* a chart at confirmation AND at the final result for EVERY spot
  symbol (chart root + text reply; text-only fallback never loses a
  confirmation).
"""

import pytest

import smart_money.completed_volume as _cv
import smart_money.outcome_log as ol
from data.ourbit_spot import is_pure_crypto_spot_asset, is_stable_base
from smart_money.spot_hunter import (
    SpotHunterConfig,
    SpotHunterSignal,
    SpotHunterWorker,
    score_ourbit_candidate,
)


@pytest.fixture(autouse=True)
def _cv_passing(monkeypatch):
    monkeypatch.setattr(_cv, "completed_volume_ratios",
                        lambda *a, **k: {"ratio_5m": 2.0, "ratio_1m": 1.8})


# ── stable pattern law ─────────────────────────────────────────────────

def test_stable_pattern_catches_new_tickers():
    for s in ("USDT", "USDC", "FDUSD", "USDT0", "USDH", "USD", "USD1",
              "wUSDC", "sUSDE", "XYZUSD", "EURC", "1000USDX", "CRVUSD"):
        assert is_stable_base(s) is True, s
        assert is_pure_crypto_spot_asset(s) is False, s


def test_stable_pattern_spares_legit_tokens():
    for s in ("SOL", "PEPE", "USUAL", "KAS", "BCH"):
        assert is_stable_base(s) is False, s
        assert is_pure_crypto_spot_asset(s) is True, s


# ── scorer microstructure ──────────────────────────────────────────────

def _bars(*, surge_vol=1_200_000.0, surge_close=0.054, surge_high=0.0545,
          surge_open=0.05, surge_low=0.04975, prior_vol=150_000.0, n=30):
    bars = []
    start = 1_797_200_000_000
    for i in range(n - 1):
        t = start + i * 7_200_000
        bars.append({
            "open_time_ms": t, "close_time_ms": t + 7_200_000 - 1,
            "open": 0.05, "high": 0.051, "low": 0.049,
            "close": 0.0501, "volume_quote": prior_vol})
    t = start + (n - 1) * 7_200_000
    bars.append({
        "open_time_ms": t, "close_time_ms": t + 7_200_000 - 1,
        "open": surge_open, "high": surge_high, "low": surge_low,
        "close": surge_close, "volume_quote": surge_vol})
    return bars, t + 7_200_000 + 1000


def _deals(*, newer_buy=True, n=24):
    deals = []
    for i in range(n):
        qty = 1000 + i * 137
        deals.append({"time_ms": 1_000_000 + i * 10_000,
                      "price": 0.05 + i * 0.00001, "qty": qty,
                      "quote_usd": 0.05 * qty, "is_buy": False})
    half = n // 2
    for i, d in enumerate(deals):
        if newer_buy and i >= half or not newer_buy and i < half:
            d["is_buy"] = True
        elif newer_buy and i < n // 4:
            d["is_buy"] = True
    return deals


def _depth():
    return {"bids": [(0.0499, 60_000), (0.0495, 80_000)],
            "asks": [(0.0501, 60_000), (0.0505, 80_000)]}


def _score(bars, now_ms, deals):
    return score_ourbit_candidate(
        "TESTX", bars,
        deals_loader=lambda _p: deals,
        depth_loader=lambda _p: _depth(),
        cfg=SpotHunterConfig(), now_ms=now_ms)


def test_scorer_microstructure_fields():
    bars, now_ms = _bars()
    sig = _score(bars, now_ms, _deals(newer_buy=True))
    assert sig is not None
    assert sig.vol_percentile == pytest.approx(100.0)
    assert sig.close_strength > 0.75
    assert 0.49 < sig.depth_bid_share < 0.51
    assert sig.delta_momentum > 0.10
    assert sig.absorption is False
    assert any("RVOL percentile" in r for r in sig.reasons)
    assert any("شتاب دلتا" in r for r in sig.reasons)


def test_scorer_absorption_flag():
    # +2.5% intraday push, closed back at +0.9% on heavy volume with
    # 75% buy share: effort without result.
    bars, now_ms = _bars(surge_open=0.05, surge_high=0.05125,
                         surge_low=0.045, surge_close=0.05045)
    sig = _score(bars, now_ms, _deals(newer_buy=True))
    assert sig is not None
    assert sig.absorption is True
    assert any("absorption" in r for r in sig.reasons)


# ── worker harness ─────────────────────────────────────────────────────

class _Pub:
    chat_id = "-100999"

    def __init__(self, mid0=100):
        self.sent: list = []
        self.photos: list = []
        self._mid = mid0

    def send(self, text, reply_to_message_id=0, **_kw):
        self._mid += 1
        self.sent.append((text, int(reply_to_message_id or 0)))
        return self._mid

    def send_photo(self, png, caption, reply_to_message_id=0, **_kw):
        self.photos.append((png, caption, int(reply_to_message_id or 0)))
        return 777


def _worker(pub=None, price_fn=None, klines=None, results=None):
    w = SpotHunterWorker.__new__(SpotHunterWorker)
    w.cfg = SpotHunterConfig()
    w.publisher = pub or _Pub()
    w.results_publisher = results
    w.separator = None
    w._kv_get = lambda k, d=None: None
    w._kv_set = lambda k, v: None
    w._state = {"cooldowns": {}, "recent_ms": [], "pair_ms": {},
                "reject_counts": {}}
    w._reject_counts = w._state["reject_counts"]
    w._price_fn = price_fn
    w._ourbit_klines = klines or (lambda pair, **k: [])
    w._bars_by_base = {}
    w.last_diag = {}
    w.last_error = ""
    w.next_code_fn = lambda: "VIVA-HYMY-S0000007"
    return w


def _rec(**over):
    now = 1_800_000_000_000
    rec = {"code": "VIVA-HYMY-S0000009", "status": "OPEN", "entry": 100.0,
           "first_price": 100.0, "price": 100.0, "sl": 90.0,
           "tp1": 115.0, "tp2": 135.0, "tp3": 165.0, "hits": [],
           "seq": 1, "msg_id": 50, "last_msg_id": 55, "chart_msg_id": 0,
           "chat_id": "-100999", "first_ts": now - 3_600_000,
           "ts": now - 3_600_000, "last_update_price": 100.0,
           "last_update_ms": now - 3_600_000, "score": 80}
    rec.update(over)
    return rec


def _sig(**over):
    kw = dict(base="TEST", symbol="TESTUSDT", primary_venue="OURBIT",
              also_on_ourbit=True, also_on_binance=False, price=100.0,
              entry_low=98.5, entry_high=100.8, invalidation=90.0,
              targets=(115.0, 135.0, 165.0), vol_2h_usd=1_200_000.0,
              base_vol_2h_usd=150_000.0, vol_ratio=8.0,
              taker_buy_2h_usd=900_000.0, base_taker_buy_2h_usd=75_000.0,
              taker_buy_ratio=12.0, buy_share=0.75, buy_share_lift=0.25,
              bar_return_pct=8.0, dist_from_low_pct=5.0,
              prior_range_pct=10.0, upper_wick_ratio=0.1,
              persistent_bars=2, score=80, grade="A",
              detected_at_ms=1_800_000_000_000)
    kw.update(over)
    return SpotHunterSignal(**kw)


def test_open_position_blocks_new_standalone_after_cooldown():
    pub = _Pub()
    codes = []
    w = _worker(pub=pub, price_fn=lambda s: 100.0)
    w.next_code_fn = lambda: codes.append(1) or "VIVA-HYMY-S0000099"
    now = 1_800_000_000_000
    # 30h old OPEN position -- cooldown long expired, still no close.
    w._state["cooldowns"]["TEST"] = _rec(ts=now - 30 * 3_600_000,
                                         first_ts=now - 30 * 3_600_000,
                                         last_update_ms=now - 30 * 3_600_000)
    w.scan_once = lambda now_ms=None: [_sig()]
    assert w.step(now_ms=now, publish=True) == 0
    assert pub.sent == []          # no new card, no update (no move)
    assert codes == []             # no new unique code consumed
    assert w._state["cooldowns"]["TEST"]["code"] == "VIVA-HYMY-S0000009"


def test_severe_move_domino_update_numbered_and_threaded():
    pub = _Pub(mid0=55)
    px = {"v": 108.0}
    w = _worker(pub=pub, price_fn=lambda s: px["v"])
    now = 1_800_000_000_000
    rec = _rec()
    w._state["cooldowns"]["TEST"] = rec
    w._check_positions(now, publish=True)
    assert len(pub.sent) == 1
    text, reply_to = pub.sent[0]
    assert reply_to == 55                       # domino: previous msg
    assert "آپدیت #2" in text
    assert "قیمت لایو" in text and "108" in text
    assert "+8.0٪" in text                      # vs confirmation card
    assert "VIVA-HYMY-S0000009" in text         # original unique code
    assert rec["seq"] == 2
    assert rec["last_update_price"] == 108.0
    assert rec["last_msg_id"] == 56
    # Same price again: no churn.  Another jump inside 30m: throttled.
    w._check_positions(now + 60_000, publish=True)
    px["v"] = 117.0
    w._check_positions(now + 120_000, publish=True)
    assert len(pub.sent) == 1
    # After the 30m window the next severe move dominoes as #3.
    w._check_positions(now + 1_920_000, publish=True)
    assert len(pub.sent) == 2
    text3, reply3 = pub.sent[1]
    assert reply3 == 56
    assert "آپدیت #3" in text3


def _chart_bars(n=20):
    bars = []
    t = 1_797_200_000_000
    for i in range(n):
        bars.append({"open_time_ms": t + i * 3_600_000,
                     "open": 100.0, "high": 102.0, "low": 99.0,
                     "close": 101.0, "volume_quote": 10_000.0})
    return bars


def test_confirmation_chart_root_and_text_reply():
    pub = _Pub()
    w = _worker(pub=pub, klines=lambda pair, **k: _chart_bars())
    w.scan_once = lambda now_ms=None: [_sig()]
    assert w.step(now_ms=1_800_000_000_000, publish=True) == 1
    assert len(pub.photos) == 1
    assert pub.photos[0][0][:4] == b"\x89PNG"     # a real chart render
    assert len(pub.sent) == 1
    assert pub.sent[0][1] == 777                 # text replies to chart


def test_confirmation_text_survives_missing_tape(monkeypatch):
    pub = _Pub()
    w = _worker(pub=pub, klines=lambda pair, **k: [])
    w.scan_once = lambda now_ms=None: [_sig()]
    assert w.step(now_ms=1_800_000_000_000, publish=True) == 1
    assert pub.photos == []
    assert len(pub.sent) == 1                    # never lose the card


def test_final_result_chart_in_dm(monkeypatch):
    monkeypatch.setattr(ol, "record_outcome", lambda **kw: True)
    res = _Pub(mid0=900)
    w = _worker(pub=_Pub(), results=res,
                price_fn=lambda s: 166.0,
                klines=lambda pair, **k: _chart_bars())
    now = 1_800_000_000_000
    rec = _rec()
    w._state["cooldowns"]["TEST"] = rec
    w._check_positions(now, publish=True)
    assert rec["status"] == "CLOSED"
    assert len(res.sent) == 1                    # final text in DM
    assert len(res.photos) == 1                  # + final chart
    assert res.photos[0][0][:4] == b"\x89PNG"
    assert res.photos[0][2] == res.sent[0][0] or res.photos[0][2] > 0
