"""Owner 2026-12-26 (MOVE card audit):

1. LEVERAGE MATH — the $100 position is MARGIN at 20× (notional $2,000;
   first leg $60 -> $1,200).  ``position_money`` once only *displayed* the
   leverage, understating every $ figure 20× (the MOVE card showed $11 of
   TP profit where the leveraged math is $220).  The original ALBROX
   win-rate cards always computed ``margin × leverage × pnl%``.
2. WIN-RATE CHANNEL — TP-hit/final result cards publish to the results
   channel in the ORIGINAL ALBROX format (messages_v7 send_tp1_event /
   final card), and the fired TP numbers on the main-channel confirmation
   card are edited into links to those exact result messages
   (tf_channel_mark_hit pattern).  No results publisher -> legacy dominoes.
"""
from smart_money import position_money as pm


# ── 1. leverage math (the MOVE reconstruction) ─────────────────────────

def test_move_leverage_math_220_not_11():
    # Entry 100, risk 5% (stop 95), R-targets 1.5/2.5/4.0 -> +7.5/+12.5/+20%.
    targets = [107.5, 112.5, 120.0]
    plan = pm.exit_plan("LONG", 100.0, targets, leverage=20)
    pnls = [round(r["pnl_usd"], 2) for r in plan]
    assert pnls == [90.0, 50.0, 80.0]          # $1,200×7.5% / $400×12.5% / $400×20%
    assert round(plan[-1]["cum_usd"], 2) == 220.0
    # % are returns ON MARGIN: TP1 leg $60 margin -> $90 = +150%.
    assert round(plan[0]["pnl_pct"], 2) == 150.0
    assert round(plan[-1]["cum_pct"], 2) == 220.0


def test_without_leverage_keeps_legacy_notional_math():
    targets = [107.5, 112.5, 120.0]
    plan = pm.exit_plan("LONG", 100.0, targets)  # spot semantics: $100 notional
    assert [round(r["pnl_usd"], 2) for r in plan] == [4.5, 2.5, 4.0]
    assert round(plan[-1]["cum_usd"], 2) == 11.0


def test_money_block_shows_notional_and_leveraged_pnl():
    lines = pm.money_block_lines(
        entry=100.0, stop=95.0, targets=[107.5, 112.5, 120.0],
        direction="LONG", leverage=20)
    text = "\n".join(lines)
    assert "$1,200" in text          # $60 margin at 20×
    assert "+$90.00" in text         # TP1 leg profit on the leveraged notional
    assert "<b>جمع:</b> +$220.00" in text
    plain = "\n".join(pm.money_block_lines(
        entry=100.0, stop=95.0, targets=[107.5, 112.5, 120.0],
        direction="LONG"))           # no leverage (spot) unchanged
    assert "+$4.50" in plain and "$1,200" not in plain


def test_close_lines_leverage_total():
    lines = pm.close_money_lines(
        "LONG", 100.0, tp1_px=107.5, tp2_px=112.5, tp3_px=120.0,
        exit_px=120.0, reason="CLOSED_TP3", leverage=20)
    text = "\n".join(lines)
    assert "+$220.00" in text and "220.00%" in text


# ── 2. win-rate routing ────────────────────────────────────────────────

class _FakePub:
    def __init__(self, chat_id):
        self.chat_id = chat_id
        self.sent: list = []
        self.edits: list = []
        self._n = 100

    def send(self, text, reply_to_message_id=0):
        self._n += 1
        self.sent.append((text, reply_to_message_id))
        return self._n

    def edit_text(self, mid, text):
        self.edits.append((mid, text))
        return True


def _worker(results=True):
    from smart_money.flow_engine import FlowEngineConfig, FlowEngineWorker
    store: dict = {}
    main = _FakePub("-100111")
    res = _FakePub("-100222") if results else None
    worker = FlowEngineWorker(
        cfg=FlowEngineConfig(),
        publisher=main,
        next_code_fn=lambda: "VIVA-HYMY-VTEST001",
        kv_get=lambda k, d=None: store.get(k, d),
        kv_set=lambda k, v: store.__setitem__(k, v),
        results_publisher=res,
        results_chat_id="-100222" if results else "",
    )
    return worker, main, res, store


def _seed(store, lane="scorer"):
    confirm = (
        "• <b>اهداف:</b> <b><code>107.5</code></b> / "
        "<b><code>112.5</code></b> / <b><code>120</code></b>\n"
        "• <b>TP1</b> <code>107.5</code> · ۶۰٪\n"
        "⚡ <b>VIVA-MON-1D</b>")
    state = {
        "code": "VIVA-HYMY-VTEST001", "base": "MOVE", "symbol": "MOVEUSDT",
        "direction": "LONG", "entry": 100.0, "sl": 95.0, "initial_sl": 95.0,
        "tp1": 107.5, "tp2": 112.5, "tp3": 120.0,
        "leverage": 20, "position_usd": 100.0,
        "text_msg_id": 555, "root_id": 554, "last_msg_id": 555,
        "confirm_text": confirm, "results_last_mid": 0,
        "hits": [], "opened_at_ms": 1_700_000_000_000, "status": "OPEN",
        "lane": lane,
    }
    store["sm_flow:pos_index"] = ["VIVA-HYMY-VTEST001"]
    store["sm_flow:pos:VIVA-HYMY-VTEST001"] = state
    return state


def test_tp1_hit_goes_to_winrate_and_links_main_card():
    worker, main, res, store = _worker()
    _seed(store)
    sent = worker._check_open_signals({"MOVE": 108.0}, 1_700_000_600_000)
    assert sent >= 1
    # Result card landed in the WIN-RATE channel, original format, with
    # leveraged calculations ($60 margin × 20 = $1,200 → +$90 at TP1).
    assert len(res.sent) == 1
    card = res.sent[0][0]
    assert "TP1 HIT" in card and "سود پله" in card and "$+90.00" in card
    assert "VIVAMON-Labs-Pro" in card
    # Nothing hit-related was posted to the crowded main channel...
    assert main.sent == []
    # ...instead the confirmation card was EDITED: TP1 number now links to
    # the exact win-rate receipt.
    assert len(main.edits) == 1
    mid, edited = main.edits[0]
    assert mid == 555
    assert '<a href="https://t.me/c/222/101"><code>107.5</code></a>' in edited
    assert "🔗 آخرین نتیجه:" in edited
    # Persisted state carries the linked text (next marks build on it).
    st = store["sm_flow:pos:VIVA-HYMY-VTEST001"]
    assert "https://t.me/c/222/101" in st["confirm_text"]


def test_full_tp_run_final_card_in_winrate():
    worker, main, res, store = _worker()
    _seed(store)
    worker._check_open_signals({"MOVE": 121.0}, 1_700_000_600_000)
    texts = [t for t, _ in res.sent]
    assert any("TP1 HIT" in t for t in texts)
    assert any("TP2 HIT" in t for t in texts)
    final = [t for t in texts if "نتیجه نهایی پوزیشن" in t]
    assert len(final) == 1
    assert "برد" in final[0] and "$+220.00" in final[0]
    # Main card ends with final-result links.
    assert main.edits, "main confirmation card must be edited"
    last_edited = main.edits[-1][1]
    assert "🔗 نتیجه نهایی:" in last_edited
    assert "https://t.me/c/222/" in last_edited
    # Position closed + removed from the open index.
    assert store["sm_flow:pos_index"] == []


def test_no_results_publisher_keeps_legacy_domino():
    worker, main, res, store = _worker(results=False)
    _seed(store)
    worker._check_open_signals({"MOVE": 108.0}, 1_700_000_600_000)
    assert res is None
    assert len(main.sent) == 1          # legacy main-channel hit card
    assert main.edits == []             # nothing to link to


def test_ignite_lane_setup_label_in_winrate_card():
    worker, _main, _res, _store = _worker()
    state = _seed({}, lane="ignite_vsm")
    card = worker._winrate_hit_card_fa(
        state, "TP1", 108.0, 1_700_000_600_000)
    assert "Ignite VSM" in card and "$+90.00" in card


# ── 3. pure link helpers ───────────────────────────────────────────────

def test_apply_tp_link_idempotent_and_empty_url_noop():
    from smart_money.flow_engine import _apply_tp_link
    text = "• <b><code>107.5</code></b> و <code>107.5</code>"
    once = _apply_tp_link(text, 107.5, "https://t.me/c/222/9")
    # Owner 2026-12-28 link audit: only the FIRST occurrence is wrapped
    # (the same formatted number elsewhere on the card is not the TP).
    assert once.count('<a href="https://t.me/c/222/9">') == 1
    twice = _apply_tp_link(once, 107.5, "https://t.me/c/222/9")
    assert twice == once
    assert _apply_tp_link(text, 107.5, "") == text
    assert _apply_tp_link(text, 0.0, "https://t.me/c/222/9") == text
