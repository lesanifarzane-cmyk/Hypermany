from analysis.spot_engine import spot_chain_bind_geometry


def _healthy_chain():
    return {
        "geometry_id": "geometry-a",
        "code": "VIVA-SPOT-Y123456",
        "nodes": {
            "initial": {"photo": 101, "text": 102},
            "touch": {"photo": 103, "text": 104},
        },
        "initial": 102,
        "touch": 104,
        "charts": 2,
        "pending": {},
    }


def test_touch_geometry_drift_preserves_existing_predecessor_and_identity():
    bound, rotated = spot_chain_bind_geometry(
        _healthy_chain(), "geometry-b", "TOUCH")

    assert rotated is False
    assert bound["geometry_id"] == "geometry-a"
    assert bound["code"] == "VIVA-SPOT-Y123456"
    assert bound["initial"] == 102
    assert bound["incoming_geometry_id"] == "geometry-b"
    assert bound["geometry_rebind_stage"] == "TOUCH"


def test_break_and_confirmation_geometry_drift_preserve_domino_chain():
    for stage in ("BREAK_UP", "BREAK_CLOSE", "CONFIRM"):
        bound, rotated = spot_chain_bind_geometry(
            _healthy_chain(), "geometry-b", stage)
        assert rotated is False
        assert bound["geometry_id"] == "geometry-a"
        assert bound["code"] == "VIVA-SPOT-Y123456"
        assert bound["nodes"]["touch"]["text"] == 104


def test_fresh_initial_geometry_can_rotate_completed_or_stale_chain():
    for stage in ("NEAR", "NEAR_BREAK", "INITIAL", "S1"):
        bound, rotated = spot_chain_bind_geometry(
            _healthy_chain(), "geometry-b", stage)
        assert rotated is True
        assert bound == {"geometry_id": "geometry-b"}


def test_same_geometry_never_rotates_at_any_stage():
    for stage in ("INITIAL", "TOUCH", "BREAK_UP", "CONFIRM"):
        bound, rotated = spot_chain_bind_geometry(
            _healthy_chain(), "geometry-a", stage)
        assert rotated is False
        assert bound["geometry_id"] == "geometry-a"
        assert bound["initial"] == 102
