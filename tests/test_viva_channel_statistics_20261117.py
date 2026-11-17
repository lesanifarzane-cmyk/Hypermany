"""Channel geometry uses a 95% pivot-residual test, not visual slope guesses."""
import math
from types import SimpleNamespace
import pandas as pd
from analysis.pattern_law import _edge_slope_statistics, pair_metrics


def _line(slope, intercept, side):
    points = []
    for x in (0, 10, 20):
        price = math.exp(intercept + slope * x)
        points.append({"index": x, "price": price})
    return SimpleNamespace(
        side=side, slope=slope, first_index=0, last_index=20,
        points=tuple(points),
        price_at=lambda x, m=slope, b=intercept: math.exp(b + m * x),
    )


def test_parallel_edges_have_zero_slope_difference_uncertainty_score():
    df = pd.DataFrame({"timestamp": pd.date_range(
        "2026-01-01", periods=21, freq="4h", tz="UTC")})
    upper = _line(0.001, math.log(120), "HIGH")
    lower = _line(0.001, math.log(100), "LOW")
    m = pair_metrics(upper, lower, 20, df=df)
    assert m["common"] is True
    assert m["parallel_z"] == 0.0
    assert m["width_drift_z"] == 0.0
    assert m["statistical_geometry"] == "95PCT_PIVOT_RESIDUAL"


def test_materially_different_edge_slopes_fail_parallelism_test():
    df = pd.DataFrame({"timestamp": pd.date_range(
        "2026-01-01", periods=21, freq="4h", tz="UTC")})
    upper = _line(0.003, math.log(120), "HIGH")
    lower = _line(0.001, math.log(100), "LOW")
    m = pair_metrics(upper, lower, 20, df=df)
    assert math.isinf(m["parallel_z"])
    assert math.isinf(m["width_drift_z"])


def test_horizontal_line_slope_is_measured_against_its_residual_error():
    line = _line(0.0, math.log(100), "HIGH")
    stats = _edge_slope_statistics(line)
    assert stats is not None
    assert stats["horizontal_z"] == 0.0
