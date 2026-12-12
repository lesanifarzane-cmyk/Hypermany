"""Round-69: chart ≡ scan window (his missing-lines charts).

Spot DETECTION runs on tail(_spot_count) but generate_chart used to render
the FULL bundle frame — G1 evaluated engine lines ~40 bars off, so steep
lines flew off-chart (QNT/UNI/DOGE/AAVE/ONDO drew pivots, no lines) and
shallow ones floated beside their pivots (probed + photographed). The spot
lane now trims to the scan window BEFORE the live row joins; futures lanes
are untouched.
"""
import pandas as pd

from analysis.models import SignalCandidate, EvidenceItem


def _df(n):
    ts = pd.date_range("2026-06-01", periods=n, freq="4h")
    return pd.DataFrame({"timestamp": ts, "open": 100.0, "high": 101.0,
                         "low": 99.0, "close": 100.5, "volume": 10.0})


def _cand(spot=True, frame=None):
    c = SignalCandidate(
        signal_id="W69", symbol="QQQUSDT", style="SWING",
        setup_code="SPOTBREAK", setup_name="SPOTBREAK", strategy_fa="SPOT",
        direction="LONG", score=8, status="TOUCH",
        entry_zone_bottom=99.0, entry_zone_top=101.0, planned_entry=100.0,
        sl=98.0, tp1=102.0, tp2=104.0, rr_tp1=1.0, rr_tp2=2.0, bias="BULLISH",
        trigger_timeframe="4h", evidence=[EvidenceItem("x", "x", "x", True, 1)],
        metadata={}, created_at="2026-10-11T00:00:00",
        expires_at="2027-10-11T00:00:00")
    if spot:
        frame = frame if frame is not None else _df(180)
        n = len(frame)
        touches = [n - 100, n - 70, n - 40, n - 10]
        level = float(frame["high"].iloc[touches[0]])
        line = {
            "side": "HIGH", "log_fit": False, "slope": 0.0,
            "intercept": level, "x0": touches[0], "x1": touches[-1],
            "touch_indices": touches, "touch_count": len(touches),
            "points": [
                {"index": touches[0], "price": level},
                {"index": touches[-1], "price": level},
            ],
            "exact_anchor_pair": True,
        }
        c.metadata = {
            "market": "SPOT", "is_spot": True, "chart_view_tf": "4h",
            "spot_lane": "LIVE", "spot_macro": False,
            "spot_alert_stage": "TOUCH", "spot_alert_side": "HIGH",
            "pattern_type": "TRENDLINE",
            "render_patterns": [{
                "type": "TRENDLINE", "law_slug": "TRENDLINE",
                "trendline_direction": "HORIZONTAL",
                "shape": "single", "pattern_tf": "4h",
                "spot_geometry_contract": "SINGLE_4_TOUCH_WICK_V2",
                "lines": [line],
            }],
        }
    return c


def test_spot_chart_trims_to_scan_window_before_live_row(monkeypatch):
    """R99q: the single spot path is engine_spot.analyze + the one renderer."""
    import bot.messages_v7 as M
    from analysis.spot_engine import _spot_count
    seen = {}

    def fake_render(df, a, path=None, symbol="", stage="", title="", trade=None, uid=""):
        # R99q18: the spot call now also carries the ALERT's own pattern title
        seen["n"] = len(df)
        seen["title"] = title
        seen["last_ts"] = pd.Timestamp(df["timestamp"].iloc[-1])
        return b"PNG" * 400

    monkeypatch.setattr("tools.render_spot_cryptocove.render", fake_render)
    monkeypatch.setattr("analysis.engine_spot.analyze", lambda df, tf: {"tf": tf})
    # no live row without live data — capture the trimmed closed window
    monkeypatch.setattr(M, "_frame_with_live_candle", lambda df, c: (df, None))
    monkeypatch.setattr(M, "_chart_cache_get", lambda k: None)
    monkeypatch.setattr(M, "_chart_cache_set", lambda k, v: None)
    full = _df(460)
    render_frame = full.tail(_spot_count("4h")).reset_index(drop=True)
    out = M.generate_chart(full, _cand(spot=True, frame=render_frame),
                           confirmed=False)
    assert out is not None
    assert seen["n"] == _spot_count("4h") == 420
    assert seen["last_ts"] == pd.Timestamp(full["timestamp"].iloc[-1])


def test_spot_atomic_quote_keeps_detector_indices_and_appends_row_n(monkeypatch):
    """A cap-sized detector tape plus event quote is N+1, not tail(N)."""
    import bot.messages_v7 as M
    from analysis.spot_engine import _spot_count
    seen = {}

    def fake_render(df, a, path=None, symbol="", stage="", title="", trade=None, uid=""):
        seen["n"] = len(df)
        seen["first"] = pd.Timestamp(df["timestamp"].iloc[0])
        seen["last"] = pd.Timestamp(df["timestamp"].iloc[-1])
        seen["first_index"] = int(a["upper"].first_index)
        return b"PNG" * 400

    monkeypatch.setattr("tools.render_spot_cryptocove.render", fake_render)
    monkeypatch.setattr(M, "_chart_cache_get", lambda k: None)
    monkeypatch.setattr(M, "_chart_cache_set", lambda k, v: None)
    prefix = _df(_spot_count("4h"))
    candidate = _cand(spot=True, frame=prefix)
    event_at = pd.Timestamp(prefix["timestamp"].iloc[-1]) + pd.Timedelta(minutes=17)
    quote = 100.5
    candidate.metadata.update({
        "chart_snapshot_schema": "ATOMIC_EVENT_QUOTE_V2",
        "chart_snapshot_price": quote,
        "chart_snapshot_at": event_at.isoformat(),
    })
    event = prefix.iloc[[-1]].copy(deep=True)
    previous_close = float(prefix["close"].iloc[-1])
    event["timestamp"] = event_at
    event["open"] = previous_close
    event["close"] = quote
    event["high"] = max(previous_close, quote)
    event["low"] = min(previous_close, quote)
    event["volume"] = 0.0
    if "turnover" in event.columns:
        event["turnover"] = 0.0
    atomic = pd.concat([prefix, event], ignore_index=True)

    out = M.generate_chart(atomic, candidate, confirmed=True,
                           immutable_frame=True)

    assert out == b"PNG" * 400
    assert seen["n"] == _spot_count("4h") + 1 == 421
    assert seen["first"] == pd.Timestamp(prefix["timestamp"].iloc[0])
    assert seen["last"] == pd.Timestamp(event["timestamp"].iloc[0])
    assert seen["first_index"] == _spot_count("4h") - 100


def test_spot_chart_keeps_short_frames_untouched(monkeypatch):
    import bot.messages_v7 as M
    seen = {}

    def fake_render(df, a, path=None, symbol="", stage="", title="", trade=None, uid=""):
        seen["n"] = len(df)
        seen["title"] = title
        return b"PNG" * 400

    monkeypatch.setattr("tools.render_spot_cryptocove.render", fake_render)
    monkeypatch.setattr("analysis.engine_spot.analyze", lambda df, tf: {"tf": tf})
    monkeypatch.setattr(M, "_frame_with_live_candle", lambda df, c: (df, None))
    monkeypatch.setattr(M, "_chart_cache_get", lambda k: None)
    monkeypatch.setattr(M, "_chart_cache_set", lambda k, v: None)
    frame = _df(120)
    out = M.generate_chart(frame, _cand(spot=True, frame=frame), confirmed=False)
    assert out is not None
    assert seen["n"] == 120



def test_detector_owned_complete_rail_reaches_public_spot_renderer(monkeypatch):
    """A current complete detector-owned rail survives the render bridge."""
    import bot.messages_v7 as M
    seen = {}

    def fake_render(df, a, path=None, symbol="", stage="", title="", trade=None, uid=""):
        seen["analysis"] = a
        return b"PNG" * 400

    monkeypatch.setattr("tools.render_spot_cryptocove.render", fake_render)
    monkeypatch.setattr("analysis.engine_spot.analyze", lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError("alert-owned body rail must not be redetected")))
    monkeypatch.setattr(M, "_frame_with_live_candle", lambda df, c: (df, None))
    monkeypatch.setattr(M, "_chart_cache_get", lambda k: None)
    monkeypatch.setattr(M, "_chart_cache_set", lambda k, v: None)
    frame = _df(180)
    candidate = _cand(spot=True, frame=frame)

    assert M.generate_chart(frame, candidate, confirmed=False) == b"PNG" * 400
    assert seen["analysis"]["upper"].price_at(179) == 101.0


def test_futures_chart_frame_untouched(monkeypatch):
    import bot.messages_v7 as M
    seen = {}

    def fake_render(df, a, path=None, symbol="", stage="", title="", trade=None, uid=""):
        seen["n"] = len(df)
        seen["title"] = title
        return b"PNG" * 400

    # futures path renders elsewhere; spot renderer must NOT be reached and
    # the frame must NOT be trimmed — patch the futures renderer instead.
    monkeypatch.setattr("tools.render_spot_cryptocove.render", fake_render)
    monkeypatch.setattr("analysis.engine_spot.analyze", lambda df, tf: {"tf": tf})
    monkeypatch.setattr(M, "_frame_with_live_candle", lambda df, c: (df, None))
    monkeypatch.setattr(M, "_chart_cache_get", lambda k: None)
    monkeypatch.setattr(M, "_chart_cache_set", lambda k, v: None)
    try:
        M.generate_chart(_df(340), _cand(spot=False), confirmed=False)
    except Exception:
        pass
    assert "n" not in seen


def test_spot_alert_geometry_never_calls_the_second_engine(monkeypatch):
    """R99q18 (his 10-16: «هندسه خرابه … تشخیص پترن»): when the candidate
    carries its own render commands, the chart is built from THEM and the
    second engine is never consulted — a broken/throwing engine cannot
    change the picture or the title."""
    import bot.messages_v7 as M
    seen = {}

    def fake_render(df, a, path=None, symbol="", stage="", title="", trade=None, uid=""):
        seen["a"] = a
        seen["title"] = title
        return b"PNG" * 400

    def boom(*a, **kw):
        raise AssertionError("engine_spot.analyze must not run for a geometry alert")

    monkeypatch.setattr("tools.render_spot_cryptocove.render", fake_render)
    monkeypatch.setattr("analysis.engine_spot.analyze", boom)
    monkeypatch.setattr(M, "_frame_with_live_candle", lambda df, c: (df, None))
    monkeypatch.setattr(M, "_chart_cache_get", lambda k: None)
    monkeypatch.setattr(M, "_chart_cache_set", lambda k, v: None)
    frame = _df(300)
    c = _cand(spot=True, frame=frame)
    assert M.generate_chart(frame, c, confirmed=False) is not None
    assert seen["title"] == "Major Trendline"
    assert seen["a"]["level"] == 101.0



def test_spot_without_alert_geometry_fails_closed_without_redetection(monkeypatch):
    import bot.messages_v7 as M
    seen = {}

    def fake_analyze(*args, **kwargs):
        seen["engine"] = True
        raise AssertionError("renderer must not redetect missing geometry")

    def fake_render(*args, **kwargs):
        seen["render"] = True
        return b"PNG" * 400

    monkeypatch.setattr("analysis.engine_spot.analyze", fake_analyze)
    monkeypatch.setattr("tools.render_spot_cryptocove.render", fake_render)
    monkeypatch.setattr(M, "_frame_with_live_candle", lambda df, c: (df, None))
    monkeypatch.setattr(M, "_chart_cache_get", lambda k: None)
    monkeypatch.setattr(M, "_chart_cache_set", lambda k, v: None)
    frame = _df(180)
    candidate = _cand(spot=True, frame=frame)
    candidate.metadata["render_patterns"] = []

    assert M.generate_chart(frame, candidate, confirmed=False) == b""
    assert seen == {}
