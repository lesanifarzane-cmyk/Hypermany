import unittest
from analysis.pattern_selection_v2 import (
    ENGINE_PROFILES, build_render_plan, deduplicate_lines,
    projection_segments, rank_candidates, choose_window
)


def line(side, slope, intercept, touches, score=0):
    return {"side": side, "slope": slope, "intercept": intercept,
            "touch_count": touches, "points": [{"index": x, "price": slope*x+intercept}
                                               for x in range(10, 10+touches*10, 10)],
            "score": score, "x0": 10, "x1": 99}


class SelectionTests(unittest.TestCase):
    def test_profiles_are_independent(self):
        self.assertNotEqual(ENGINE_PROFILES["SPOT"].min_window,
                            ENGINE_PROFILES["TLBREAK"].min_window)
        self.assertNotEqual(ENGINE_PROFILES["PINVAL"].max_live_distance_atr,
                            ENGINE_PROFILES["ALBROX"].max_live_distance_atr)

    def test_no_valid_geometry_means_no_plan(self):
        self.assertIsNone(build_render_plan([], setup_code="SPOT", live_index=199,
                                            live_price=100, atr=2, available_bars=300))

    def test_two_edge_pattern_requires_two_lines(self):
        c = {"type":"TRIANGLE_SYMMETRICAL","shape":"converging",
             "lines":[line("HIGH", -0.1, 120, 4)]}
        self.assertEqual(rank_candidates([c], setup_code="SPOT", live_index=99,
                                         live_price=110, atr=2), [])

    def test_candidate_near_live_beats_far_candidate(self):
        near = {"type":"TRENDLINE","shape":"single","score":40,
                "lines":[line("HIGH", 0.0, 100, 4)]}
        far = {"type":"TRENDLINE","shape":"single","score":99,
               "lines":[line("HIGH", 0.0, 115, 4)]}
        ranked = rank_candidates([far, near], setup_code="SPOT", live_index=99,
                                 live_price=100.1, atr=1)
        self.assertIs(ranked[0]["candidate"], near)

    def test_duplicate_lines_collapse(self):
        lines = [line("HIGH", 0.01, 100, 4, score=5),
                 line("UPPER", 0.011, 100.02, 3, score=2),
                 line("LOW", 0.01, 100, 4, score=4)]
        kept = deduplicate_lines(lines, live_index=99, atr=1)
        self.assertEqual(len(kept), 2)

    def test_spot_window_expands_with_pattern_span(self):
        c = {"x0": 20, "x1": 199, "lines":[line("HIGH", 0, 100, 5)]}
        w = choose_window(c, available_bars=350, live_index=199, setup_code="SPOT")
        self.assertGreaterEqual(w["bars"], 160)
        self.assertFalse(w["anchor_clipped"])

    def test_projection_is_dashed_immediately_after_live(self):
        seg = projection_segments(5, 100, 6)
        self.assertEqual(seg["solid"], (5.0, 100.0))
        self.assertGreater(seg["dashed"][0], 100.0)
        self.assertEqual(seg["dashed"][1], 106.0)


if __name__ == "__main__":
    unittest.main()
