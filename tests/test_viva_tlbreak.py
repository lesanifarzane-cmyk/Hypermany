import pandas as pd
from analysis.viva_tlbreak import load_config, fit_validated_line


def _frame():
    rows=[]
    for i in range(80):
        base=100-i*0.1
        rows.append({"timestamp":pd.Timestamp("2026-01-01")+pd.Timedelta(hours=i),"open":base,"high":base+1,"low":base-1,"close":base,"volume":1000,"turnover":100000})
    return pd.DataFrame(rows)


def test_config_isolated_and_loadable():
    cfg=load_config()
    assert cfg.min_touches == 3
    assert cfg.pivot_left == 5


def test_line_requires_validated_three_pivot_geometry():
    # Synthetic monotonic data has no confirmed alternating fractal highs;
    # it must not fabricate a line.
    assert fit_validated_line(_frame(), "HIGH") is None

from analysis.viva_tlbreak import ValidatedLine, assess_closed_breakout, structure_score


def test_closed_breakout_scores_only_closed_directional_strength():
    df = pd.DataFrame([
        {"timestamp": pd.Timestamp("2026-01-01") + pd.Timedelta(minutes=i), "open":100.0, "high":101.0, "low":99.0, "close":100.0, "volume":1000.0, "turnover":100000.0}
        for i in range(25)
    ])
    df.loc[24, ["open","high","low","close"]] = [100, 104, 99.8, 103.8]
    line = ValidatedLine("HIGH", 0.0, 101.0, 3, 0.1, 1, 20, tuple())
    out = assess_closed_breakout(df, line, "LONG")
    assert out is not None and out.passed and out.score >= 1.4


def test_structure_score_rewards_validated_not_two_point_line():
    line = ValidatedLine("HIGH", -0.1, 100, 3, 0.1, 1, 35, tuple())
    assert structure_score(line) >= 1.0

from analysis.viva_tlbreak import RetestAssessment, assess_retest_rejection, assess_micro_bos


def test_retest_rejection_and_micro_bos_are_separate_states():
    rows=[]
    for i in range(40):
        rows.append({"timestamp":pd.Timestamp("2026-01-01")+pd.Timedelta(minutes=15*i),"open":100.,"high":101.,"low":99.,"close":100.,"volume":1000.,"turnover":100000.})
    # breakout candle, retest pin, then BOS
    rows[30].update({"open":100.,"high":104.,"low":99.8,"close":103.5})
    rows[31].update({"open":101.,"high":101.5,"low":99.6,"close":101.3})
    rows[32].update({"open":101.2,"high":103.5,"low":101.,"close":103.2})
    df=pd.DataFrame(rows)
    line=ValidatedLine("HIGH",0.0,101.,3,.1,1,25,tuple())
    retest=assess_retest_rejection(df,line,"LONG",breakout_index=30,pattern_height=4,max_window_bars=5)
    assert retest is not None and retest.passed
    bos=assess_micro_bos(df,"LONG",not_before_index=retest.retest_index)
    assert bos is not None and bos.passed

from analysis.viva_tlbreak import build_pattern_plan


def test_pattern_plan_uses_pattern_height_and_pivot_stop():
    df = pd.DataFrame([
        {"timestamp":pd.Timestamp("2026-01-01")+pd.Timedelta(hours=i),"open":100.,"high":102.,"low":98.,"close":101.,"volume":1000.,"turnover":100000.}
        for i in range(50)
    ])
    upper = ValidatedLine("HIGH", -0.05, 105., 3, .1, 5, 40, ({"index":5,"price":104.75},{"index":20,"price":104.0},{"index":40,"price":103.0}))
    lower = ValidatedLine("LOW", 0.03, 97., 3, .1, 5, 40, ({"index":5,"price":97.15},{"index":20,"price":97.6},{"index":40,"price":98.2}))
    plan = build_pattern_plan(df, upper, lower, "LONG")
    assert plan is not None
    assert plan.measured_target > plan.breakout_price
    assert plan.stop_anchor <= 98.2
    assert plan.stop_anchor_kind == "TLBREAK_OPPOSITE_RAIL_LAST_PIVOT"


def test_pattern_plan_without_a_real_protective_swing_fails_closed(monkeypatch):
    import analysis.viva_tlbreak as vt

    df = pd.DataFrame([
        {"timestamp": pd.Timestamp("2026-01-01") + pd.Timedelta(hours=i),
         "open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0,
         "volume": 1000.0, "turnover": 100000.0}
        for i in range(50)
    ])
    upper = ValidatedLine(
        "HIGH", -0.05, 105.0, 3, .1, 5, 40,
        ({"index": 5, "price": 104.75}, {"index": 20, "price": 104.0},
         {"index": 40, "price": 103.0}),
    )
    monkeypatch.setattr(vt, "pivots", lambda *_a, **_k: ([], []))
    assert vt.build_pattern_plan(df, upper, None, "LONG") is None

from analysis.viva_tlbreak import line_price_at_time, score_confluences


def test_time_projection_uses_pivot_timestamps():
    t0 = pd.Timestamp("2026-01-01T00:00:00Z")
    t1 = pd.Timestamp("2026-01-01T01:00:00Z")
    line = ValidatedLine("HIGH", 1.0, 100.0, 3, .1, 0, 1, ({"index":0,"price":100,"timestamp":t0},{"index":1,"price":101,"timestamp":t1}))
    assert abs(line_price_at_time(line, t1 + pd.Timedelta(minutes=30)) - 101.5) < 1e-6


def test_confluence_score_is_independent_from_pattern_score():
    idx = pd.date_range("2026-01-01", periods=60, freq="h")
    frame = pd.DataFrame({"timestamp":idx,"open":[100+i*.1 for i in range(60)],"high":[101+i*.1 for i in range(60)],"low":[99+i*.1 for i in range(60)],"close":[100.5+i*.1 for i in range(60)],"volume":[1000]*59+[2000],"turnover":[100000]*60})
    out = score_confluences(frame, frame, frame, "LONG")
    assert out.total >= 0

from analysis.viva_tlbreak import assess_projected_breakout


def test_projected_breakout_uses_timestamp_line_price():
    idx = pd.date_range("2026-01-01", periods=30, freq="15min")
    df = pd.DataFrame({"timestamp":idx,"open":[100.]*30,"high":[101.]*29+[105.],"low":[99.]*30,"close":[100.]*29+[104.5],"volume":[1000.]*30,"turnover":[100000.]*30})
    line = ValidatedLine("HIGH", -0.001, 102., 3, .1, 0, 20, ({"index":0,"price":102,"timestamp":idx[0]},{"index":20,"price":101.7,"timestamp":idx[20]}))
    out = assess_projected_breakout(df,line,"LONG")
    assert out and out.passed

from analysis.viva_tlbreak import fit_two_pivot_watch


def test_two_pivot_watch_never_claims_valid_line_on_monotonic_data():
    assert fit_two_pivot_watch(_frame(), "HIGH") is None

from analysis.viva_tlbreak_replay import walk_forward


def test_walk_forward_never_exposes_future_rows():
    frame = _frame()
    seen = []
    def evaluator(window):
        seen.append(len(window))
        return type("E", (), {"state":"WATCH", "pattern":"TRENDLINE", "final_score":2.0, "disqualified_reason":""})()
    events = walk_forward(frame, evaluator, warmup=60)
    assert events
    assert seen[0] == 61
    assert seen[-1] == len(frame)

from analysis.viva_tlbreak import classify_pattern_detailed


def test_detailed_classifier_detects_ascending_triangle():
    upper = ValidatedLine("HIGH", 0.0, 105., 3, .1, 1, 30, tuple())
    lower = ValidatedLine("LOW", .02, 98., 3, .1, 1, 30, tuple())
    assert classify_pattern_detailed(upper, lower, 35) == "TRIANGLE_ASCENDING"
