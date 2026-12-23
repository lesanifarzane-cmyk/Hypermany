from smart_money import runtime


def test_publication_gate_registry_read_cadence_is_not_per_5_seconds():
    # Each gate evaluation re-reads the full wallet registry (~1.2 MB payload).
    # A sub-minute cadence multiplies Supabase transfer; keep it at >= 2 minutes.
    assert runtime._PUBLICATION_GATE_INTERVAL_SECONDS >= 120.0
