from data import universe as U


def test_radar_nominated_symbol_bypasses_native_proof_gate():
    U.RADAR_NOMINATED_SYMBOLS.clear()
    try:
        assert U.universe_market_eligibility("AEROUSDT", {})[0] is False
        U.RADAR_NOMINATED_SYMBOLS.update({"AEROUSDT"})
        assert U.universe_market_eligibility("AEROUSDT", {}) == (
            True, "RADAR_WALLET_POSITION")
    finally:
        U.RADAR_NOMINATED_SYMBOLS.clear()


def test_only_nominated_set_is_bypassed():
    U.RADAR_NOMINATED_SYMBOLS.clear()
    try:
        U.RADAR_NOMINATED_SYMBOLS.update({"PAXGUSDT"})
        assert U.universe_market_eligibility("PAXGUSDT", {})[0] is True
        assert U.universe_market_eligibility("MORPHOUSDT", {})[0] is False
    finally:
        U.RADAR_NOMINATED_SYMBOLS.clear()
