"""Owner 2026-12-21 contracts:

1. Golden-signal formula (from the real SKYAI/STRK/VIRTUAL audit) — the
   volume/turnover/impulse signature must score the three runners golden and
   a quiet market NOT golden;
2. spot one-active-signal law (2026-12-25): repeats inside the active
   window publish nothing; after expiry a fresh standalone card is sent;
3. universe purity: tokenized stocks (incl. ``1000NVDA``-style venue
   prefixes), fan tokens and stables never reach a card;
4. VSM: analysis TFs are exactly 30m/1h/4h, SCALP/SWING comes from the
   analytical behaviour, one dead timeframe must NOT sink the ALBROX plan,
   and the legacy non-ALBROX chart path is banned.
"""
import time
import types

import pandas as pd
import pytest

import smart_money.golden as golden
from data.ourbit_spot import is_pure_crypto_spot_asset


# ── 1) golden formula ───────────────────────────────────────────────────
def test_golden_audit_runners_all_score_golden():
    for anchor in golden.GOLDEN_AUDIT_ANCHORS:
        sig = golden.golden_signature(
            vol_expansion=anchor["vol_expansion"],
            vol_sustain=anchor["vol_sustain"],
            token_turnover=anchor["token_turnover"],
            price_impulse_pct=(anchor["peak"] / anchor["alert_price"] - 1) * 100.0,
            taker_buy_share=0.62,          # live engine metric at detection
        )
        assert sig["is_golden"], (anchor["symbol"], sig)
        assert sig["score"] >= golden.GOLDEN_MIN_SCORE


def test_golden_quiet_market_is_not_golden():
    sig = golden.golden_signature(
        vol_expansion=1.1, vol_sustain=0.9, token_turnover=1.0,
        price_impulse_pct=1.2, taker_buy_share=0.5, depth_ratio=1.0)
    assert not sig["is_golden"]
    assert sig["score"] < 40


def test_golden_spot_adapter():
    sig = golden.golden_from_spot_metrics(
        vol_ratio=6.0, taker_buy_ratio=4.5, buy_share=0.63,
        bar_return_pct=12.0, persist_ratio=1.6)
    assert sig["is_golden"]


# ── 2) universe purity ─────────────────────────────────────────────────
@pytest.mark.parametrize("base", [
    "NVDA", "1000NVDA", "NVDAX", "SNXX", "SOLX", "KORU", "SAMSUNG",
    "JUV", "1000JUV", "PSG", "USDT", "USDC", "XAU", "SPY", "TSLA1",
])
def test_non_crypto_bases_are_blocked(base):
    assert not is_pure_crypto_spot_asset(base), base


@pytest.mark.parametrize("base", ["SKYAI", "STRK", "VIRTUAL", "SUI", "ONDO"])
def test_real_crypto_bases_pass(base):
    assert is_pure_crypto_spot_asset(base), base


# ── 3) spot domino ─────────────────────────────────────────────────────
def _spot_sig(base: str, price: float, *, score: int = 80):
    from smart_money.spot_hunter import SpotHunterSignal
    now = int(time.time() * 1000)
    return SpotHunterSignal(
        base=base, symbol=f"{base}USDT", primary_venue="OURBIT",
        also_on_binance=True, also_on_ourbit=True,
        price=price, entry_low=price * 0.99, entry_high=price * 1.01,
        invalidation=price * 0.9, targets=(price * 1.15, price * 1.35, price * 1.65),
        vol_2h_usd=1_000_000.0, base_vol_2h_usd=500_000.0, vol_ratio=2.0,
        taker_buy_2h_usd=600_000.0, base_taker_buy_2h_usd=250_000.0,
        taker_buy_ratio=1.5, buy_share=0.55, buy_share_lift=0.1,
        bar_return_pct=3.0, dist_from_low_pct=5.0, prior_range_pct=4.0,
        upper_wick_ratio=0.2, persistent_bars=2, score=score, grade="A",
        detected_at_ms=now, accum_mode="PERSISTENT", market_tier="CORE",
    )


class _FakePublisher:
    def __init__(self):
        self.chat_id = "-100999"
        self.sent = []
        self._next = 100

    def send(self, text, *, reply_to_message_id=0, disable_notification=False):
        self._next += 1
        self.sent.append({"text": text, "reply_to": int(reply_to_message_id or 0),
                          "id": self._next})
        return self._next


def _worker(monkeypatch, signals):
    from smart_money.spot_hunter import SpotHunterConfig, SpotHunterWorker
    pub = _FakePublisher()
    codes = {"n": 0}

    def next_code():
        codes["n"] += 1
        return f"VIVA-HYMY-S{codes['n']:07d}"

    state = {}

    def kv_get(key, default=None):
        return state.get(key, default)

    def kv_set(key, value):
        state[key] = value

    worker = SpotHunterWorker(
        cfg=SpotHunterConfig(enabled=True, use_default_watchlist=False),
        publisher=pub,
        next_code_fn=next_code,
        kv_get=kv_get,
        kv_set=kv_set,
    )
    queue = list(signals)

    def fake_scan(*, now_ms=None):
        return [queue.pop(0)] if queue else []

    worker.scan_once = fake_scan
    return worker, pub


def test_spot_repeat_suppressed_while_active_then_fresh_card(monkeypatch):
    import smart_money.card_text as card_text
    monkeypatch.setattr(card_text, "fetch_live_price", lambda sym, **kw: 0.0)
    monkeypatch.setenv("HYPERMANY_LIVE_PRICE_NET", "0")

    t0 = 1_797_000_000_000
    worker, pub = _worker(monkeypatch, [
        _spot_sig("VIRTUAL", 0.30),
        _spot_sig("VIRTUAL", 0.335, score=96),
        _spot_sig("VIRTUAL", 0.320),
        _spot_sig("VIRTUAL", 0.325),
    ])
    assert worker.step(now_ms=t0, publish=True) == 1
    # Owner 2026-12-25 one-active-signal law: even a score-escalated
    # repeat inside the active window publishes NOTHING (no UPDATE
    # reply, no new standalone card) -- the old 4h/+15 escape is closed.
    assert worker.step(now_ms=t0 + 5 * 3_600_000, publish=True) == 0
    assert worker.last_diag.get("suppressed_repeats", 0) >= 1
    # Owner 2026-12-29 one-OPEN-position law: window expiry ALONE does
    # not free the symbol -- while the position is OPEN (no TP3/SL
    # close yet) still nothing publishes.  Only the close frees it.
    assert worker.step(now_ms=t0 + 9 * 3_600_000, publish=True) == 0
    assert len(pub.sent) == 1
    worker._state["cooldowns"]["VIRTUAL"]["status"] = "CLOSED"
    worker._save_state()
    # After the close the next signal is a FRESH standalone card with
    # a NEW code, never a reply.  Owner 2026-12-29: the daily law bars
    # a same-Tehran-day re-open (t0 is 18:10 Tehran; +9h is still the
    # same 06:00 window) -- the fresh card lands the next trading day.
    assert worker.step(now_ms=t0 + 30 * 3_600_000 + 60_000, publish=True) == 1

    assert len(pub.sent) == 2
    first, second = pub.sent
    assert "VIVA-HYMY-S0000001" in first["text"]
    assert "VIVA-HYMY-S0000002" in second["text"]
    assert "VIVA-HYMY-S0000001" not in second["text"]
    assert first["reply_to"] == 0
    assert second["reply_to"] == 0
    assert "UPDATE" not in second["text"]


def test_golden_boost_and_label_on_spot_card(monkeypatch):
    import smart_money.card_text as card_text
    monkeypatch.setattr(card_text, "fetch_live_price", lambda sym, **kw: 0.0)
    monkeypatch.setenv("HYPERMANY_LIVE_PRICE_NET", "0")
    t0 = 1_797_000_000_000
    hot = _spot_sig("SKYAI", 0.07, score=62)
    hot.vol_ratio = 9.0
    hot.taker_buy_ratio = 6.0
    hot.buy_share = 0.66
    hot.bar_return_pct = 18.0
    hot.persistent_bars = 4
    worker, pub = _worker(monkeypatch, [hot])
    worker.step(now_ms=t0, publish=True)
    assert "🥇 <b>GOLDEN SIGNAL</b>" in pub.sent[0]["text"]
    assert "امتیاز انباشت: <b>70/100</b>" in pub.sent[0]["text"]  # 62 + boost 8


# ── 4) VSM timeframes / style / robustness ─────────────────────────────
def test_vsm_pick_tfs_are_exactly_owner_set():
    from smart_money import vsm_albrox
    assert vsm_albrox.PICK_TFS == ("30m", "1h", "4h")


def _fake_best(tf: str, *, atr: float, risk: float, span: float, entry: float,
               vol_slope: float = 1.0):
    frame = pd.DataFrame({"turnover": [100.0] * 20 + [100.0 * vol_slope] * 4})
    return {
        "tf": tf, "atr": atr, "risk": risk,
        "ladder": {"targets": (entry * (1 + span / 200), entry * (1 + span / 100),
                               entry * (1 + span / 50))},
        "frame": frame,
    }


def test_classify_style_scalp_and_swing():
    from smart_money.vsm_albrox import classify_style
    entry = 100.0
    # 30m with meaningful velocity → SCALP
    assert classify_style(_fake_best("30m", atr=1.0, risk=1.2, span=3.0,
                                     entry=entry), entry) == "SCALP"
    # 4h with wide targets → SWING
    assert classify_style(_fake_best("4h", atr=2.0, risk=5.0, span=12.0,
                                     entry=entry), entry) == "SWING"
    # 1h explosive volume + tight span → SCALP; calm + wide → SWING
    assert classify_style(_fake_best("1h", atr=1.0, risk=1.0, span=5.0,
                                     entry=entry, vol_slope=3.0), entry) == "SCALP"
    assert classify_style(_fake_best("1h", atr=2.0, risk=0.6, span=14.0,
                                     entry=entry, vol_slope=1.0), entry) == "SWING"


def _mk_bars(n=60, step_ms=3_600_000):
    t0 = 1_797_000_000_000
    return [{"open_time_ms": t0 + i * step_ms, "open": 100.0, "high": 101.0,
             "low": 99.0, "close": 100.5, "volume_quote": 1_000_000.0}
            for i in range(n)]


def test_load_albrox_frames_survives_one_dead_timeframe():
    from smart_money.vsm_albrox import load_albrox_frames

    def loader(symbol, *, interval, limit=200):
        if interval == "1d":
            raise RuntimeError("venue hiccup")
        return _mk_bars(step_ms={"30m": 1_800_000, "1h": 3_600_000,
                                 "4h": 14_400_000}.get(interval, 3_600_000))

    bundle = load_albrox_frames("STRKUSDT", klines_loader=loader)
    assert bundle is not None
    assert "1h" in bundle and "4h" in bundle and "30m" in bundle
    assert "1d" not in bundle                       # dead TF skipped, not fatal


def test_load_albrox_frames_none_only_when_all_pick_tfs_dead():
    from smart_money.vsm_albrox import load_albrox_frames

    def loader(symbol, *, interval, limit=200):
        raise RuntimeError("down")

    assert load_albrox_frames("STRKUSDT", klines_loader=loader) is None


def test_vsm_publish_never_uses_legacy_chart(monkeypatch):
    """The legacy flow chart is BANNED (owner 2026-12-21): a plan miss sends
    the card chartless instead of a non-ALBROX chart."""
    import smart_money.flow_engine as fe

    calls = {"legacy": 0, "sent": 0, "charts": 0}

    def boom(*a, **k):
        calls["legacy"] += 1
        raise AssertionError("legacy chart must never render")

    monkeypatch.setattr(fe, "render_flow_chart", boom)
    monkeypatch.setattr(fe, "format_flow_signal_card_fa",
                        lambda sig, code: f"CARD {code}")
    monkeypatch.setattr("smart_money.vsm_albrox.build_albrox_plan",
                        lambda *a, **k: None)

    class Pub:
        chat_id = "-1001"

        def send(self, text, **kw):
            calls["sent"] += 1
            return 55

    class Sep:
        def maybe_send_before(self, *a, **k):
            return None

        def mark_posted(self, *a, **k):
            return None

    eng = fe.FlowEngineWorker.__new__(fe.FlowEngineWorker)
    eng.publisher = Pub()
    eng.separator = Sep()
    eng.next_code_fn = lambda: "VIVA-HYMY-V0000007"
    eng.klines_fn = lambda *a, **k: []
    eng.cfg = types.SimpleNamespace()
    eng._hourly_cap_ok = lambda now: True
    eng._mark_sent = lambda *a, **k: None
    eng._sent_at = []
    eng.last_diag = {}
    sig = {"symbol": "ABCUSDT", "base": "ABC", "direction": "LONG",
           "price": 1.0, "mm": {},
           # Owner 2026-12-26: real-volume evidence legs for _publish.
           # Quality round 2026-12-27: magnitudes above the new floors
           # (55% split, gross5 >= $5k, CVD magnitude, 15m alignment).
           "vol_24h_usd": 1_000_000.0,
           "buy_usd_5m": 9_000.0, "sell_usd_5m": 1_000.0, "cvd_1h_usd": 20_000.0,
           "executed_buy_15m_usd": 8_000.0, "executed_sell_15m_usd": 2_000.0,
           "depth_unknown": False, "bid_5pct_usd": 5_000.0,
           "ask_5pct_usd": 4_000.0}
    assert eng._publish(sig, [], 1_797_000_000_000) in (True, False, None)
    assert calls["legacy"] == 0
    assert calls["sent"] == 1


def test_vsm_card_shows_style_tf_and_golden():
    from smart_money.flow_engine import format_flow_signal_card_fa
    sig = {
        "symbol": "STRKUSDT", "direction": "SHORT", "lane": "DISTRIB_FLOW",
        "price": 0.0538, "golden": True,
        "albrox": {"style": "SCALP", "tf": "30m"},
        "mm": {"entry": 0.0538, "sl": 0.056, "tp1": 0.052, "tp2": 0.05,
               "tp3": 0.048, "trailing": "—", "leverage": 10},
        "detected_at_ms": 0,
    }
    card = format_flow_signal_card_fa(sig, code="VIVA-HYMY-V0000009")
    assert "شورت</b> · <b>SCALP · 30m</b>" in card
    assert "🥇 <b>GOLDEN SIGNAL</b>" in card
