"""R99q25 — setup-scoped black/white candles and line hierarchy helpers."""


def test_techclassic_market_colors_are_black_white_and_scoped(monkeypatch):
    import bot.messages_v7 as messages
        class FakeMpf:
            @staticmethod
            def make_marketcolors(**kwargs):
                return kwargs
        tc = messages._make_market_colors(FakeMpf, "TECHCLASSIC")
        other = messages._make_market_colors(FakeMpf, "TLBREAK")
        assert tc["up"] == other["up"] == "#089981"
        assert tc["down"] == other["down"] == "#F23645"


def test_spot_candle_colors_are_teal_and_red():
    """R99q30 (his 10-20: «اصلا رنگ لیبل‌ها هم تغییر کرده»): the reference set
    shows a TEAL up-bar and a RED down-bar. The monochrome white/black pair was
    the drift, not the design."""
    from tools.render_spot_cryptocove import spot_candle_colors
    assert spot_candle_colors(True) == ("#26A69A", "#26A69A")
    assert spot_candle_colors(False) == ("#EF5350", "#EF5350")
