"""R99q25 — one green/red Perpetual candle palette across all setups."""


def test_techclassic_market_colors_match_other_perpetual_setups(monkeypatch):
    import bot.messages_v7 as messages

    class FakeMpf:
        @staticmethod
        def make_marketcolors(**kwargs):
            return kwargs

    monkeypatch.setattr(messages, "_CANDLE_STYLE", "cryptocove")
    tc = messages._make_market_colors(FakeMpf, "TECHCLASSIC")
    other = messages._make_market_colors(FakeMpf, "TLBREAK")
    assert tc["up"] == other["up"] == "#089981"
    assert tc["down"] == other["down"] == "#F23645"
    assert tc["volume"]["up"] == "#9BD9C6"


def test_spot_candle_colors_are_teal_and_red():
    """The independent Spot reference renderer retains its approved palette."""
    from tools.render_spot_cryptocove import spot_candle_colors
    assert spot_candle_colors(True) == ("#26A69A", "#26A69A")
    assert spot_candle_colors(False) == ("#EF5350", "#EF5350")
