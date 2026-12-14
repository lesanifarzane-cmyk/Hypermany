from smart_money.publish_rules import (NEW, REPLY, SUPPRESS, PublishBook,
                                       REPEAT_MIN_MS)

H = 3600 * 1000


def _d(book, *, t=0, price=100.0, d="LONG", w="w1", sid="s1", tf="1h",
       sym="BTC"):
    return book.decide(symbol=sym, timeframe=tf, direction=d, price=price,
                       now_ms=t, wallet=w, new_signal_id=sid)


def test_thirty_wallets_one_signal_rest_replies():
    b = PublishBook()
    actions = [_d(b, w=f"w{i}", sid=f"s{i}")[0] for i in range(30)]
    assert actions[0] == NEW
    assert actions[1:] == [REPLY] * 29
    assert b.last("BTC", "1h").signal_id == "s0"


def test_same_wallet_twice_is_suppressed():
    b = PublishBook()
    _d(b, w="w1")
    assert _d(b, w="w1")[0] == SUPPRESS


def test_same_direction_repeat_needs_3h_and_3pct():
    b = PublishBook()
    _d(b, t=0, price=100.0, w="w1", sid="s1")
    # 3h passed but only 1% move -> no new signal, just a reply
    assert _d(b, t=REPEAT_MIN_MS, price=101.0, w="w2")[0] == REPLY
    # 5% move but only 1h passed -> still no new signal
    assert _d(b, t=H, price=105.0, w="w3")[0] == REPLY
    # 3h passed and 5% move -> new signal
    assert _d(b, t=4 * H, price=105.0, w="w4", sid="s2")[0] == NEW


def test_opposite_direction_needs_3pct_move_and_is_once():
    b = PublishBook()
    _d(b, t=0, price=100.0, d="LONG", w="w1", sid="s1")
    assert _d(b, t=H, price=101.0, d="SHORT", w="w2")[0] == SUPPRESS
    assert _d(b, t=2 * H, price=104.0, d="SHORT", w="w3", sid="s2")[0] == NEW
    # After the opposite signal, the same-side price move must hold again.
    assert _d(b, t=3 * H, price=104.5, d="LONG", w="w4")[0] == SUPPRESS


def test_timeframes_are_independent():
    b = PublishBook()
    assert _d(b, tf="1h", sid="a")[0] == NEW
    assert _d(b, tf="4h", sid="b")[0] == NEW


def test_symbols_are_independent():
    b = PublishBook()
    assert _d(b, sym="BTC", sid="a")[0] == NEW
    assert _d(b, sym="ETH", sid="b")[0] == NEW
