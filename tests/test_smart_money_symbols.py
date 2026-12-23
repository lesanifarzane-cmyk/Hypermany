from smart_money.symbols import ourbit_symbol_for_hl_coin as m

CAT = {k: {} for k in [
    "BTC_USDT", "ETH_USDT", "SOL_USDT", "HYPE_USDT", "PAXG_USDT", "XAU_USDT",
    "SILVER_USDT", "BRENTOIL_USDT", "1000PEPE_USDT", "1000BONK_USDT",
    "SHIB_USDT", "NVDA_USDT", "TSLA_USDT", "AI_NOT_REAL", "AIN_USDT",
    "TRUMPSOL_USDT", "DOGE_USDT", "ZEC_USDT", "AAVE_USDT",
]}


def test_exact_crypto_match():
    assert m("BTC", CAT) == "BTC_USDT"
    assert m("HYPE", CAT) == "HYPE_USDT"
    assert m("PAXG", CAT) == "PAXG_USDT"


def test_no_loose_substring_matches():
    assert m("AI", CAT) is None          # not AIN_USDT
    assert m("TRUMP", CAT) is None       # not TRUMPSOL_USDT


def test_multiplier_prefix_only_when_listed():
    assert m("kPEPE", CAT) == "1000PEPE_USDT"
    assert m("kBONK", CAT) == "1000BONK_USDT"
    assert m("kSHIB", CAT) is None       # never SHIB_USDT (different scale)


def test_commodities_only_via_allowlist_and_listing():
    assert m("xyz:GOLD", CAT) == "XAU_USDT"
    assert m("xyz:SILVER", CAT) == "SILVER_USDT"
    assert m("xyz:BRENTOIL", CAT) == "BRENTOIL_USDT"
    assert m("xyz:CL", CAT) is None      # not allowlisted


def test_equities_and_indices_are_excluded():
    assert m("xyz:TSLA", CAT) is None
    assert m("xyz:NVDA", CAT) is None


def test_spot_pairs_and_unlisted_return_none():
    assert m("@107", CAT) is None
    assert m("PURR/USDC", CAT) is None
    assert m("NOTLISTED", CAT) is None
    assert m("", CAT) is None
