"""r58 — the hybrid shadow law + superiority + spot urgency + the WLD fix.

Viva 09-28, verbatim anchors:
«گفتم پینبارها کوچک گرفته بشه نگفتم که از بادی بگیر فقط .. بعضی کندل‌ها یک
شدو خیلی خیلی بلند دارن که اگر ترند از نوک اون شدو خیلی خیلی بلند رسم بشه
اصلاً قابل ترسیم نیست — اونها رو از بادی بگیره اما در نقاط بعدی همون ترند
شدوهای معقول رو محاسبه بکنه و وصل بکنه بهشون» · «اگر از دورتر و با کندل‌های
بیشتری ببینیم یک ترند دیگر بالای قیمت است … آن معتبرتر است و باید ملاک قرار
بگیره» · «روشی پیدا بکن که هم موقعیت‌های اسپوت از بین نره هم مصرف بهینه
ریلوی» · «چرا این یک چارت اینجوریه؟» (the WLD 3d blank chart).
"""
import os
import sys
import time

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _wave_frame(n=140, base=100.0, freq="4h"):
    wave = base + 6 * np.sin(np.arange(n) * 0.35)
    ts = pd.date_range("2026-06-01", periods=n, freq=freq, tz="UTC")
    return pd.DataFrame({"timestamp": ts, "open": np.roll(wave, 1),
                         "close": wave, "high": wave + 0.4,
                         "low": wave - 0.4, "volume": np.full(n, 900.0)})


# ── 1. the HYBRID shadow law ───────────────────────────────────────────────
def test_extreme_wick_anchors_body_reasonable_stays_wick():
    from analysis.indicators import pivots
    df = _wave_frame()
    peak = int(np.argmax(df["close"].to_numpy()[5:85])) + 5
    df.loc[peak, "high"] = float(df.loc[peak, "close"]) + 60.0   # EXTREME
    later = peak + 28
    df.loc[later, "high"] = float(df.loc[later, "close"]) + 0.5  # reasonable
    highs, _ = pivots(df, 3, 3, wick_noise_filter=True, wick_policy="hybrid")
    by_idx = {p["index"]: p for p in highs}
    assert by_idx[peak]["anchor"] == "body", "the liquidation spike anchors on the body"
    assert by_idx[peak]["price"] == float(df.loc[peak, "close"])
    if later in by_idx:
        assert by_idx[later]["anchor"] == "wick", "a reasonable wick STAYS a wick"
        assert by_idx[later]["price"] == float(df.loc[later, "high"])
    # the r50 outlier path demotes this spike too (both policies agree here);
    # hybrid's own anchor is the body — asserted above
    highs_out, _ = pivots(df, 3, 3, wick_noise_filter=True)
    assert dict((p["index"], p["price"]) for p in highs_out)[peak] \
        >= by_idx[peak]["price"]


def test_hybrid_connects_reasonable_wicks_later():
    """«در نقاط بعدی همون ترند شدوهای معقول رو محاسبه بکنه و وصل بکنه» — the
    drawn line through a wick-touched descending edge keeps its wick anchors
    where they are reasonable."""
    from analysis.render_kit import detect_patterns
    n = 150
    ts = pd.date_range("2026-04-01", periods=n, freq="4h", tz="UTC")
    line = 1.00 - 0.0018 * np.arange(n)
    close = line - 0.025
    hi = close + 0.004
    for k in range(5):                                # reasonable wick touches
        i = 18 + k * 28
        hi[i - 1:i + 2] = line[i - 1:i + 2] + 0.001
    df = pd.DataFrame({"timestamp": ts, "open": np.roll(close, 1),
                       "close": close, "high": hi, "low": close - 0.01,
                       "volume": np.full(n, 500.0)})
    pats = detect_patterns(df, "LONG", log_axis=True)
    assert pats, "the wick-anchored trend must still be found"


def test_render_uses_hybrid():
    src = open(os.path.join(ROOT, "analysis", "render_kit.py"), encoding="utf-8").read()
    assert 'wick_policy="hybrid"' in src and 'wick_policy="bodies"' not in src


# ── 2. the superiority law ────────────────────────────────────────────────
def test_structural_weight_prefers_the_bigger_structure():
    from analysis.spot_engine import _structural_weight
    big = {"lines": [{"x0": 10, "x1": 300, "points": [{}, {}, {}, {}, {}]},
                     {"x0": 20, "x1": 300, "points": [{}, {}, {}, {}]}]}
    small = {"lines": [{"x0": 250, "x1": 300, "points": [{}, {}]}]}
    assert _structural_weight(big) > 5 * _structural_weight(small)


def test_scan_selects_the_superior_reference():
    from analysis.spot_engine import scan_spot_symbol, _structural_weight
    n = 160
    ts = pd.date_range(end=pd.Timestamp.now(tz="UTC").floor("72h"),
                       periods=n, freq="72h", tz="UTC")
    big_line = 1.00 - 0.0012 * np.arange(n)          # the LONG major resistance
    local_line = 0.80 - 0.002 * np.arange(40)        # a small late local line
    close = big_line - 0.03
    for k in range(4):                               # 4 body touches on the major
        i = 15 + k * 40
        close[i - 1:i + 2] = big_line[i - 1:i + 2]
    close[-5:] = np.array([0.76, 0.765, 0.77, 0.775, 0.79])  # the break close
    hi = close + 0.005
    frame = pd.DataFrame({"timestamp": ts, "open": np.roll(close, 1),
                          "close": close, "high": hi, "low": close - 0.01,
                          "volume": np.full(n, 800.0)})
    items = scan_spot_symbol("SUPUSDT", {"3d": frame})
    if items:
        w = _structural_weight((items[0].get("pattern_commands") or [{}])[0])
        assert w > 50, f"the reference must be the big structure (w={w})"


# ── 3. the urgent watch (positions never lost, Railway cost flat) ─────────
def test_urgent_watch_is_fingerprint_scoped_fair_and_closed_slot_bounded():
    src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    assert "_spot_urgent_recheck" in src
    seg = src.split("def _spot_urgent_recheck")[1].split("\ndef ")[0]
    assert "spot_urgent_watch" in seg
    assert "_spot_urgent_due" in seg, "unchanged closed bars spend no fetch budget"
    assert "last_checked_slot" in seg and 'mutate_json as _mut58' in seg
    assert "due_rows.sort" in seg and "syms = [row[1] for row in due_rows]" in seg
    assert "[:6]" not in seg and "SPOT_URGENT_MAX_KEYS_PER_CYCLE" not in seg
    assert "_pin_ttl_sec" in seg, ("pins expire by their TF breakout window, "
                                   "not a flat one-hour clock")
    assert "Symbol+TF+fingerprint" in seg
    # The full pass pins each detector-owned geometry independently.
    seg2 = src.split("# the ladder rides the SAME fetched frames")[1].split("# r57:")[0]
    assert "spot_urgent_watch" in seg2 and "NEAR_BREAK" in seg2
    assert "BREAK_DOWN" in seg2, "the break itself pins the confirm lane"
    assert '"shape"' in seg2
    assert 'f"{symbol}|{_tf58}|{_pid58}"' in seg2
    assert "line_watch" in seg2


def test_urgent_recheck_checks_every_due_geometry_and_persists_slot(monkeypatch):
    monkeypatch.setenv("SPOT_ENGINE_ENABLED", "1")
    import main
    import analysis.spot_engine as engine
    import data.fetcher as fetcher
    import database.bot_kv as kv

    watch = {
        f"COIN{i}USDT|4h|geometry-{i}": {
            "ts": time.time(), "geometry_id": f"geometry-{i}",
            "spot_lane": "LIVE", "shape": {"type": "WEDGE_FALLING"},
            "market_facts": {"symbol": f"COIN{i}USDT"},
        }
        for i in range(8)
    }
    memory = {"spot_urgent_watch": watch}
    monkeypatch.setattr(kv, "get_json",
                        lambda key, default=None: memory.get(key, default))
    monkeypatch.setattr(kv, "set_json",
                        lambda key, value: memory.__setitem__(key, value))

    def mutate(key, updater, default=None):
        memory[key] = updater(memory.get(key, default))
        return memory[key]

    monkeypatch.setattr(kv, "mutate_json", mutate)
    monkeypatch.setattr(engine, "scan_spot_urgent_confirms",
                        lambda *args, **kwargs: [])
    monkeypatch.setattr(engine, "scan_spot_tohom_confirms",
                        lambda *args, **kwargs: [])
    monkeypatch.setattr(engine, "spot_signals_for",
                        lambda *args, **kwargs: [])
    monkeypatch.setattr(engine, "spot_fetch_limits", lambda: {})

    fetched = []

    class Bundle:
        ticker = {}

        @staticmethod
        def get(_tf):
            return None

    def fake_bundle(symbol, tfs, **kwargs):
        assert kwargs.get("category") == "spot"
        fetched.append((symbol, tuple(tfs)))
        return Bundle()

    monkeypatch.setattr(fetcher, "get_market_bundle", fake_bundle)
    assert main._spot_urgent_recheck() == 0
    assert len(fetched) == 8, "the seventh/eighth pins must not starve"
    assert all("last_checked_slot" in row for row in memory[
        "spot_urgent_watch"].values())

    # Same immutable lower-frame slot: a second monitor tick spends no bundle.
    assert main._spot_urgent_recheck() == 0
    assert len(fetched) == 8


def test_urgent_recheck_uses_the_reply_chain():
    src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    # R65 added the urgent-confirm lane inside this function — the
    # contract is about the WHOLE mini-pass, so scan the whole function.
    seg = src.split("def _spot_urgent_recheck")[1].split("def run_monitor_cycle")[0]
    assert "reply_to=int(_alert_kv.get" in seg
    assert "_spot_stamp(" in seg     # dedupe law holds in the mini-pass too


# ── 4. the WLD fix: dead rows invalidate the frozen zoom ──────────────────
def test_dead_rows_invalidate_frozen_zoom():
    src = open(os.path.join(ROOT, "bot", "messages_v7.py"), encoding="utf-8").read()
    assert "dropped_dead_rows" in src
    seg = src.split("frame = _clean_render_frame(df, window=_lookback)")[1][:700]
    assert "chart_zoom_frozen" in seg and "zoom_freeze:" in seg


def test_clean_frame_flags_dead_rows():
    from bot.messages_v7 import _clean_render_frame
    n = 60
    ts = pd.date_range("2026-07-01", periods=n, freq="1d")
    close = np.full(n, 0.5)
    close[:20] = 1e-9
    frame = pd.DataFrame({"timestamp": ts, "open": close, "high": close,
                          "low": close, "close": close,
                          "volume": np.linspace(1, 9, n)})
    _clean_render_frame(frame, window=60)
    assert getattr(_clean_render_frame, "dropped_dead_rows", None) is True
    clean = frame.tail(40).copy()
    _clean_render_frame(clean, window=40)
    assert getattr(_clean_render_frame, "dropped_dead_rows", None) is False


# ── 5. the rectangle naming ───────────────────────────────────────────────
def test_rect_break_gets_the_classical_name():
    src = open(os.path.join(ROOT, "analysis", "spot_engine.py"), encoding="utf-8").read()
    assert "مستطیل صعودی" in src
    assert "_rect_fa or pattern_info(kind)" in src


def test_futures_trade_policy_untouched():
    from analysis.viva_tlbreak import load_config
    assert getattr(load_config(), "wick_policy", "outlier") == "outlier"


# ── 6. r58.1 — spot updates ride a LIVE chart (Viva 09-28) ────────────────
def test_spot_event_candidate_is_spot_and_lawful():
    from bot.messages_v7 import _spot_event_candidate
    ev = {"symbol": "WLD", "tf": "3d", "kind": "vol", "close": 0.5407}
    c = _spot_event_candidate(ev)
    assert c.metadata.get("is_spot") is True
    assert c.symbol == "WLD" and c.trigger_timeframe == "3d"
    assert c.planned_entry * 0.90 <= c.sl < c.planned_entry  # spot stop ≤10%
    assert c.planned_entry == 0.5407                 # anchored on the LIVE close


def test_send_spot_event_routes_chart_into_main_domino(monkeypatch):
    import bot.messages_v7 as M
    ev = {"symbol": "NEAR", "tf": "4h", "kind": "touch_high",
          "text_fa": "برخورد به سقف ساختاری", "close": 2.0,
          "geometry_id": "geo-near"}
    captured = {}

    def alert(item, chart, **kwargs):
        captured.update(item=item, chart=chart)
        return 778

    monkeypatch.setattr(M, "send_spot_alert", alert)
    assert M.send_spot_event(ev, chart=b"\x89PNG-fake") is True
    assert captured["chart"].startswith(b"\x89PNG")
    assert captured["item"]["stage"] == "TOUCH"
    assert captured["item"]["spot_pattern_id"] == "geo-near"
    assert captured["item"]["_event_source"] == "live"
    assert M.send_spot_event(ev, chart=None) is False


def test_legacy_update_scanner_cannot_publish_chartless_spot_events():
    src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    seg = src.split("Generic volume/displacement chatter stays disabled")[1][:1300]
    assert "_spot_update_events_enabled" in seg
    assert "send_spot_event(_ev57)" in seg
    assert "generate_chart" not in seg and "_chart57" not in seg
    sender = open(os.path.join(ROOT, "bot", "messages_v7.py"),
                  encoding="utf-8").read()
    event_body = sender.split("def send_spot_event(", 1)[1].split("\ndef ", 1)[0]
    assert "if not chart:" in event_body
    assert "return False" in event_body
    assert "send_spot_alert(item, chart" in event_body
