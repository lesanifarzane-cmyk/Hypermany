"""Owner 2026-12-26 (bot lanes + spot results):

- VSM / VSMS menu keys in the Telegram bot: open positions (linked to the
  position's own channel card) + live stats since today 04:30 Tehran,
  computed ON DEMAND from the local KV/outcome log (no background load).
- Position duration on hit/final cards.
- Spot TP/SL monitoring: results go ONLY to the bot-DM publisher (never
  the spot channel); closes record leg-weighted $ PnL in the outcome log.
- Spot confirmation cards carry the money-management block ($100/position).
"""
import pytest


# ── duration ───────────────────────────────────────────────────────────

def test_duration_fa():
    from smart_money.card_text import duration_fa
    assert duration_fa(30_000) == "کمتر از یک دقیقه"
    assert duration_fa(45 * 60_000) == "45 دقیقه"
    assert duration_fa(90 * 60_000) == "1 ساعت و 30 دقیقه"
    assert duration_fa(26 * 3_600_000) == "1 روز و 2 ساعت"
    assert duration_fa(-5) == "کمتر از یک دقیقه"


# ── cohort stats ───────────────────────────────────────────────────────

def _rows():
    return [
        {"lane": "scorer", "event": "OPEN", "code": "A", "ts_ms": 1},
        {"lane": "scorer", "event": "CLOSE", "code": "A",
         "reason": "CLOSED_TP3", "pnl_pct": 20.0, "ts_ms": 2,
         "extra": {"pnl_usd": 220.0}},
        {"lane": "ignite_vsm", "event": "OPEN", "code": "B", "ts_ms": 3},
        {"lane": "ignite_vsm", "event": "CLOSE", "code": "B",
         "reason": "CLOSED_SL", "pnl_pct": -2.5, "ts_ms": 4},
        {"lane": "spot_hunter", "event": "OPEN", "code": "S1", "ts_ms": 5},
        {"lane": "spot_hunter", "event": "CLOSE", "code": "S1",
         "reason": "CLOSED_TP3", "pnl_pct": 20.0, "ts_ms": 6,
         "extra": {"pnl_usd": 11.0}},
        {"lane": "spot_hunter", "event": "OPEN", "code": "S2", "ts_ms": 7},
    ]


def test_cohort_stats_vsm_and_vsms():
    from smart_money.outcome_log import VSMS_LANES, VSM_LANES, cohort_stats
    v = cohort_stats(_rows(), lanes=VSM_LANES, margin=100.0, leverage=20)
    assert v["total"] == 2 and v["closed"] == 2 and v["open"] == 0
    assert v["wins"] == 1 and v["losses"] == 1 and v["winrate"] == 50.0
    # A: exact extra $220.  B: legacy fallback 100*20*(-2.5%)= -50.
    assert v["gross_profit"] == 220.0 and v["gross_loss"] == -50.0
    assert v["net"] == 170.0
    s = cohort_stats(_rows(), lanes=VSMS_LANES, margin=100.0, leverage=1)
    assert s["total"] == 2 and s["closed"] == 1 and s["open"] == 1
    assert s["net"] == 11.0 and s["winrate"] == 100.0


# ── bot menus + live stats/open handlers ───────────────────────────────

def test_bot_menus_have_vsm_vsms_keys():
    from bot import commands as C
    reply_texts = [b.get("text") for row in C.reply_menu_keyboard(1)["keyboard"]
                   for b in row]
    assert "⚡ VSM فیوچرز" in reply_texts
    assert "💎 VSMS اسپات" in reply_texts
    cbs = [b.get("callback_data")
           for row in C.main_menu_keyboard(1)["inline_keyboard"] for b in row]
    assert "vsm_menu" in cbs and "vsms_menu" in cbs
    sub = [b.get("callback_data")
           for row in C.lane_menu_keyboard("VSM")["inline_keyboard"]
           for b in row]
    assert sub == ["vsm_open", "vsm_stats", "main_menu"]


def test_bot_lane_stats_card(monkeypatch):
    from bot import commands as C
    sent = []
    monkeypatch.setattr(C, "send_message",
                        lambda text, chat_id, kb=None: sent.append((text, kb)))
    import smart_money.outcome_log as ol
    monkeypatch.setattr(ol, "load_outcomes", lambda **k: _rows())
    C._handle_lane_stats("42", "VSM")
    text = sent[-1][0]
    for frag in ("📂 کل پوزیشن‌ها:", "🔒 بسته‌شده:", "🔓 باز:", "🎯 وین‌ریت:",
                 "💰 مجموع سود:", "🔴 مجموع ضرر:", "🧮 خالص"):
        assert frag in text, frag
    assert "$220.00" in text and "$+170.00" in text


def test_bot_vsm_open_positions_linked(monkeypatch):
    from bot import commands as C
    import database.bot_kv as kv
    pos = {
        "code": "VIVA-HYMY-V1", "base": "MOVE", "symbol": "MOVEUSDT",
        "direction": "LONG", "entry": 0.0421, "status": "OPEN",
        "lane": "ignite_vsm",
        # Owner 2026-12-27: open lists follow the 2026-12-26 04:30
        # anchor -- seed inside the window.
        "opened_at_ms": C._stats_since_ms() + 3_600_000,
        "text_msg_id": 777, "root_id": 776, "chat_id": "-100999",
    }
    store = {"sm_flow:pos_index": ["VIVA-HYMY-V1"],
             "sm_flow:pos:VIVA-HYMY-V1": pos}
    monkeypatch.setattr(kv, "get_json",
                        lambda k, d=None: store.get(k, d))
    sent = []
    monkeypatch.setattr(C, "send_message",
                        lambda text, chat_id, kb=None: sent.append(text))
    C._handle_lane_open("42", "VSM")
    text = sent[-1]
    assert "MOVEUSDT" in text
    assert '<a href="https://t.me/c/999/777">' in text


# ── spot monitoring + DM-only results ──────────────────────────────────

class _FakePub:
    def __init__(self, chat_id=""):
        self.chat_id = chat_id
        self.sent: list = []

    def send(self, text, reply_to_message_id=0):
        self.sent.append(text)
        return 500 + len(self.sent)


def _spot_worker(tmp_path, monkeypatch, prices):
    from smart_money.spot_hunter import SpotHunterConfig, SpotHunterWorker
    monkeypatch.setenv("HYPERMANY_OUTCOME_LOG", str(tmp_path / "outcomes.jsonl"))
    # Owner 2026-12-27: outcomes also mirror into the durable DB -- keep
    # this test's ledger isolated from the shared default sqlite file.
    monkeypatch.setenv("CANDIDATE_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CANDIDATE_DB_PATH", str(tmp_path / "cand.sqlite"))
    from smart_money import outcome_log as _ol
    _ol._OUTCOME_DB_STATE.update({"ready": False, "failed_at": 0.0})
    channel = _FakePub("-100999")
    dm = _FakePub("424242")
    w = SpotHunterWorker(
        cfg=SpotHunterConfig(),
        publisher=channel,
        next_code_fn=lambda: "VIVA-HYMY-S1",
        results_publisher=dm,
        price_fn=lambda sym: prices.get(sym, 0.0),
    )
    w._state["cooldowns"] = {"MOVE": {
        "ts": 1_700_000_000_000, "first_ts": 1_700_000_000_000, "score": 80,
        "code": "VIVA-HYMY-S1", "price": 100.0, "first_price": 100.0,
        "seq": 1, "msg_id": 321, "last_msg_id": 321,
        "entry": 100.0, "sl": 95.0, "tp1": 107.5, "tp2": 112.5, "tp3": 120.0,
        "status": "OPEN", "hits": [],
    }}
    return w, channel, dm


def test_spot_hits_and_final_go_to_dm_only(tmp_path, monkeypatch):
    prices = {"MOVEUSDT": 113.0}
    w, channel, dm = _spot_worker(tmp_path, monkeypatch, prices)
    now = 1_700_000_000_000 + 5 * 3_600_000
    assert w._check_positions(now, publish=True) == 2   # TP1 + TP2 receipts
    assert channel.sent == []                            # channel stays clean
    assert len(dm.sent) == 2
    assert "TP1 HIT" in dm.sent[0] and "$+4.50" in dm.sent[0]
    assert "مدت پوزیشن" in dm.sent[0] and "5 ساعت" in dm.sent[0]
    rec = w._state["cooldowns"]["MOVE"]
    assert [h[0] for h in rec["hits"]] == ["TP1", "TP2"]

    prices["MOVEUSDT"] = 121.0
    assert w._check_positions(now + 600_000, publish=True) == 1
    final = dm.sent[-1]
    assert "نتیجه نهایی پوزیشن (اسپات)" in final
    assert "$+11.00" in final and "برد" in final
    assert rec["status"] == "CLOSED" and rec["close_reason"] == "CLOSED_TP3"
    assert channel.sent == []

    from smart_money.outcome_log import VSMS_LANES, cohort_stats, load_outcomes
    st = cohort_stats(load_outcomes(), lanes=VSMS_LANES,
                      margin=100.0, leverage=1)
    # Owner 2026-12-27: a CLOSE inside the window counts even when its
    # OPEN predates the window/was not seeded here (orphan close).
    assert st["total"] == 1 and st["closed"] == 1 and st["open"] == 0
    assert st["net"] == 11.0
    rows = load_outcomes()
    closes = [r for r in rows if r.get("event") == "CLOSE"]
    assert closes and closes[-1]["extra"]["pnl_usd"] == 11.0


def test_spot_stop_loss_final_in_dm(tmp_path, monkeypatch):
    prices = {"MOVEUSDT": 94.0}
    w, channel, dm = _spot_worker(tmp_path, monkeypatch, prices)
    w._check_positions(1_700_001_000_000, publish=True)
    assert channel.sent == [] and len(dm.sent) == 1
    assert "باخت" in dm.sent[0]
    assert w._state["cooldowns"]["MOVE"]["close_reason"] == "CLOSED_SL"


def test_spot_confirm_card_has_money_block_100usd():
    from smart_money.spot_hunter import SpotHunterSignal, format_spot_hunter_card_fa
    sig = SpotHunterSignal(
        base="MOVE", symbol="MOVEUSDT", primary_venue="OURBIT",
        also_on_ourbit=True, also_on_binance=False, price=100.0,
        entry_low=99.0, entry_high=101.0, invalidation=95.0,
        targets=(107.5, 112.5, 120.0), vol_ratio=3.0, taker_buy_ratio=2.0,
        buy_share=0.65, buy_share_lift=0.1, bar_return_pct=2.0,
        dist_from_low_pct=5.0, prior_range_pct=8.0, upper_wick_ratio=0.2,
        persistent_bars=3, score=80, grade="A", detected_at_ms=1_700_000_000_000,
        vol_2h_usd=50_000.0, base_vol_2h_usd=500.0,
        taker_buy_2h_usd=35_000.0, base_taker_buy_2h_usd=350.0,
        public_code="VIVA-HYMY-STEST1")
    text = format_spot_hunter_card_fa(sig)
    assert "مدیریت سرمایه (اسپات)" in text
    assert "$100.00" in text        # every confirmed spot position: $100 entry
    # Calibration 2026-12-27: money block is single-entry (no $60/$40
    # two-zone split anymore); spot stays flat $100, no leverage.
    assert "تک‌نقطه‌ای" in text
