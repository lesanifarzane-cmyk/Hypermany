import io
import json
from decimal import Decimal
from types import SimpleNamespace

from smart_money.charts import chart_caption, render_position_chart
from smart_money.telegram import DetailsChartPublisher, OutboxWorker, TelegramDeliveryError


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _opener_factory(responses):
    calls = []

    def opener(request, timeout=0):
        calls.append(request)
        body = responses.pop(0)
        return _Resp(json.dumps(body).encode())
    return opener, calls


def _candles(n=48):
    base = 1_800_000_000
    return [{"t": base + i * 3600, "o": 1.0 + i * 0.01, "h": 1.02 + i * 0.01,
              "l": 0.98 + i * 0.01, "c": 1.01 + i * 0.01} for i in range(n)]


def test_render_position_chart_returns_png():
    png = render_position_chart(_candles(), symbol="O_USDT", direction="Open Long",
                                entry_price=Decimal("1.2"),
                                entry_time_ms=(1_800_000_000 + 30 * 3600) * 1000)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


def test_send_chart_posts_document_lossless_and_returns_message_id():
    # Owner rule 2026-12-19 (chart quality): sendDocument keeps the exact PNG
    # pixels; sendPhoto's JPEG-1280 conversion blurred labels and candles.
    opener, calls = _opener_factory([{"ok": True, "result": {"message_id": 77}}])
    pub = DetailsChartPublisher("tok", "-1001", opener=opener)
    mid = pub.send_chart(b"\x89PNGfake", "caption")
    assert mid == 77
    assert calls[0].full_url.endswith("/sendDocument")
    assert b'name="document"' in calls[0].data and b"\x89PNGfake" in calls[0].data


def test_verify_destination_requires_exact_title():
    opener, _ = _opener_factory([{"ok": True, "result": {"title": "Other"}}])
    try:
        DetailsChartPublisher("tok", "-1001", opener=opener).verify_destination()
    except TelegramDeliveryError as exc:
        assert "VIVASMC-Chanel" in str(exc)
    else:
        raise AssertionError("title mismatch must fail")


class _Recorder:
    def __init__(self, fail=False):
        self.fail = fail
        self.charts = []

    def send_chart(self, png, caption):
        if self.fail:
            raise TelegramDeliveryError("boom")
        self.charts.append((png, caption))
        return 1

    def send_text(self, text):
        self.charts.append((None, text))
        return 1


def _event():
    return SimpleNamespace(event_id="EV-1", asset="O", direction="Open Long",
                           entry_price=Decimal("1.2"), event_time_ms=1_800_000_000_000)


def test_every_position_gets_a_chart_and_caption_links_event_id():
    rec = _Recorder()
    worker = OutboxWorker.__new__(OutboxWorker)
    worker.details = rec
    worker.symbol_resolver = lambda coin: "O_USDT"
    worker.candle_fetcher = lambda symbol, end_ms: _candles()
    worker.chart_renderer = lambda c, **k: b"\x89PNG"
    worker.chart_failures = 0
    worker.chart_sent = 0
    worker._send_details(_event(), None)
    assert worker.chart_sent == 1 and worker.chart_failures == 0
    assert "EV-1" in rec.charts[0][1]


def test_chart_failure_is_counted_not_silent_or_fatal():
    rec = _Recorder(fail=True)
    worker = OutboxWorker.__new__(OutboxWorker)
    worker.details = rec
    worker.symbol_resolver = lambda coin: "O_USDT"
    worker.candle_fetcher = lambda symbol, end_ms: _candles()
    worker.chart_renderer = lambda c, **k: b"\x89PNG"
    worker.chart_failures = 0
    worker.chart_sent = 0
    worker._send_details(_event(), None)
    assert worker.chart_failures == 1 and worker.chart_sent == 0


def test_unlisted_symbol_sends_visible_notice():
    rec = _Recorder()
    worker = OutboxWorker.__new__(OutboxWorker)
    worker.details = rec
    worker.symbol_resolver = lambda coin: None
    worker.chart_failures = 0
    worker.chart_sent = 0
    worker._send_details(_event(), None)
    assert worker.chart_failures == 1
    assert "چارت در دسترس نیست" in rec.charts[0][1]


def test_caption_contains_event_id_symbol_direction():
    cap = chart_caption(_event(), symbol="O_USDT")
    assert "EV-1" in cap and "O_USDT" in cap and "Open Long" in cap


def test_verify_destination_accepts_emoji_prefixed_title():
    opener, _ = _opener_factory([{"ok": True, "result": {"title": "📢 VIVASMC-Chanel"}}])
    chat = DetailsChartPublisher("tok", "-1001", opener=opener).verify_destination()
    assert chat["title"] == "📢 VIVASMC-Chanel"


def test_verify_destination_allows_renamed_channel_when_not_enforcing_title():
    opener, _ = _opener_factory([
        {"ok": True, "result": {"id": -1001, "title": "📈 VIVA-HYPE-PERP", "username": "vivahype"}},
    ])
    pub = DetailsChartPublisher("tok", "-1001", opener=opener)
    chat = pub.verify_destination(enforce_title=False)
    assert chat["title"] == "📈 VIVA-HYPE-PERP"
    assert pub.chat_username == "vivahype"

    bad_opener, _ = _opener_factory([{"ok": True, "result": {"id": -100999, "title": "VIVASMC-Chanel"}}])
    try:
        DetailsChartPublisher("tok", "-1001", opener=bad_opener).verify_destination(enforce_title=False)
    except TelegramDeliveryError as exc:
        assert "identity mismatch" in str(exc)
    else:
        raise AssertionError("chat_id mismatch must still fail")


def test_telegram_message_link_and_reply_markup_support():
    import json
    from smart_money.telegram import DedicatedTelegramPublisher, telegram_message_link

    assert telegram_message_link("-1001234567890", 42) == "https://t.me/c/1234567890/42"
    assert telegram_message_link("-1001", 42, username="@MyChan") == "https://t.me/MyChan/42"
    assert telegram_message_link("-1001", 0) == ""
    assert telegram_message_link("12345", 42) == ""

    markup = {"inline_keyboard": [[{"text": "Link", "url": "https://t.me/c/1/2"}]]}
    opener, calls = _opener_factory([
        {"ok": True, "result": {"message_id": 77}},
        {"ok": True, "result": {"message_id": 77}},
    ])
    pub = DedicatedTelegramPublisher("tok", "-1001", opener=opener)
    mid = pub.send("hi", reply_markup=markup)
    assert mid == 77
    assert pub.edit_reply_markup(77, markup) is True
    sent_body = json.loads(calls[0].data.decode("utf-8"))
    assert sent_body["reply_markup"] == markup
    assert calls[1].full_url.endswith("/editMessageReplyMarkup")

    d_opener, d_calls = _opener_factory([{"ok": True, "result": {"message_id": 88}}])
    details = DetailsChartPublisher("tok", "-1002", opener=d_opener)
    cmid = details.send_chart(b"\x89PNG", "cap", reply_to_message_id=12, reply_markup=markup)
    assert cmid == 88
    raw = d_calls[0].data
    assert b"reply_parameters" in raw and b'"message_id": 12' in raw
    assert b"allow_sending_without_reply" in raw
    assert b"reply_markup" in raw


def test_details_send_text_uses_html_parse_mode_and_sanitizes_angle_brackets():
    from smart_money.telegram import sanitize_telegram_html, strip_telegram_html

    sample = "💎 الماس (>75%): <b>BTCUSDT</b> &amp; <code>A < B</code> & ok"
    sanitized = sanitize_telegram_html(sample)
    assert "<b>BTCUSDT</b>" in sanitized
    assert "(&gt;75%)" in sanitized
    assert "&amp;" in sanitized
    assert "<code>A &lt; B</code>" in sanitized
    assert "&amp; ok" in sanitized
    assert strip_telegram_html("<b>Hi</b> &amp; &gt;75%") == "Hi & >75%"

    opener, calls = _opener_factory([{"ok": True, "result": {"message_id": 91}}])
    details = DetailsChartPublisher("tok", "-1002", opener=opener)
    mid = details.send_text("📊 <b>2H REPORT</b>\n💎 الماس (>75%)")
    assert mid == 91
    raw = calls[0].data
    assert b'name="parse_mode"\r\n\r\nHTML' in raw
    assert b'name="disable_web_page_preview"\r\n\r\ntrue' in raw
    assert b"(&gt;75%)" in raw

    from smart_money.telegram import SimpleChannelPublisher
    s_opener, s_calls = _opener_factory([{"ok": True, "result": {"message_id": 92}}])
    simple = SimpleChannelPublisher("tok", "-1003", label="activity-reports", opener=s_opener)
    assert simple.send_text("<b>2H</b> (>75%)") == 92
    assert b"(&gt;75%)" in s_calls[0].data


