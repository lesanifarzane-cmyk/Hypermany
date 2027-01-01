# bot/commands.py - Public Telegram Bot UX: menus, instant analysis, membership.
# رابط کاربری عمومی ربات: منوها، تحلیل فوری، عضویت و معرفی‌نامه
from __future__ import annotations

import json
import html
import os
import threading
import time
from datetime import datetime, timedelta, timezone

import requests

from config import get_settings
from bot import membership as mem

SETTINGS = get_settings()
TOKEN = os.environ.get("TELEGRAM_TOKEN")
CHAT_ID_ADMIN = os.environ.get("CHAT_ID", "")
CHAT_ID_EXECUTION = os.environ.get("CHAT_ID_APPROACHING", "")
CHANNEL_NAME = SETTINGS.channel_name
_TG_SESSION = requests.Session()  # reuse TLS sockets for sends + long polling
_COMMAND_LISTENER_THREAD = None
_COMMAND_LISTENER_LOCK = threading.Lock()

def _e(value) -> str:
    return html.escape(str(value), quote=False)

CRYPTO_SYMBOLS = [
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
    "DOGEUSDT", "ADAUSDT", "AVAXUSDT", "LINKUSDT", "LTCUSDT",
    "TRXUSDT", "ATOMUSDT", "NEARUSDT", "APTUSDT", "ARBUSDT",
    "OPUSDT", "SUIUSDT", "INJUSDT", "DOTUSDT", "FILUSDT",
]
FOREX_SYMBOLS = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF"]
CMDTY_SYMBOLS = ["XAUUSD", "XAGUSD", "BRN", "WTI"]
CMDTY_NAMES = {"XAUUSD": "طلا", "XAGUSD": "نقره", "BRN": "نفت برنت", "WTI": "نفت وست تگزاس"}
STOCK_SYMBOLS = ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META",
                 "TSLA", "NFLX", "AMD", "COIN", "JPM", "DIS"]

# short-lived per-chat map: chat_id -> {token: SignalCandidate-ish dict index}
_setup_tokens: dict[str, dict[str, int]] = {}
_result_tokens: dict[str, dict[str, dict]] = {}


def _remember_tokens(store: dict, chat_id, value) -> None:
    """Bounded per-chat token maps (owner 2026-12-26 Railway audit): chats
    accumulate forever otherwise; keep the newest 512 entries."""
    store[str(chat_id)] = value
    while len(store) > 512:
        store.pop(next(iter(store)), None)


# ─── ابزارهای API ───

def api_call(method, params=None, files=None):
    if not TOKEN:
        return None
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    try:
        if files:
            r = _TG_SESSION.post(url, data=params, files=files, timeout=60)
        else:
            r = _TG_SESSION.post(url, json=params, timeout=10)
        if r.ok:
            return r.json()
    except Exception as e:
        print(f"API error {method}: {e}")
    return None


def send_message(text, chat_id, reply_markup=None):
    params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
              "disable_web_page_preview": True}
    if reply_markup:
        params["reply_markup"] = json.dumps(reply_markup)
    return api_call("sendMessage", params)


def send_photo(chat_id, photo_bytes, caption="", reply_markup=None):
    params = {"chat_id": chat_id, "caption": caption[:1000], "parse_mode": "HTML"}
    if reply_markup:
        params["reply_markup"] = json.dumps(reply_markup)
    files = {"photo": ("chart.png", photo_bytes, "image/png")}
    return api_call("sendPhoto", params, files)


def answer_callback(callback_query_id, text=""):
    return api_call("answerCallbackQuery", {
        "callback_query_id": callback_query_id,
        "text": text,
        "show_alert": bool(text),
    })


def edit_message(chat_id, message_id, text, reply_markup=None):
    params = {"chat_id": chat_id, "message_id": message_id, "text": text,
              "parse_mode": "HTML", "disable_web_page_preview": True}
    if reply_markup:
        params["reply_markup"] = json.dumps(reply_markup)
    return api_call("editMessageText", params)


def _is_admin(user_id) -> bool:
    return mem.is_admin_chat(int(user_id)) or (CHAT_ID_ADMIN and str(user_id) == CHAT_ID_ADMIN)


def _uname(user: dict) -> str:
    return (user or {}).get("username", "") or ""


# ─── کیبوردها ───

def reply_menu_keyboard(user_id=None):
    """Persistent VivaMon-style lower Telegram menu (no scanner logic copied)."""
    rows = [
        [{"text": "🔎 تحلیل فوری"}, {"text": "📡 ستاپ‌های فعال"}],
        [{"text": "🕘 موارد اخیر"}, {"text": "📊 نتایج ستاپ‌ها"}],
        [{"text": "🩺 وضعیت سامانه"}, {"text": "📚 مسیر یادگیری"}],
        # Owner 2026-12-26: current-project lanes (VSM/VSMS) made explicit.
        [{"text": "📜 قوانین ستاپ‌ها"}, {"text": "📈 عملکرد لاین‌ها"}],
        [{"text": "⚡ VSM فیوچرز"}, {"text": "💎 VSMS اسپات"}],
        [{"text": "🚪 ورود به کانال"}, {"text": "💎 حساب و دسترسی"}],
        [{"text": "🛡 اصول ایمنی"}, {"text": "🪪 شناسه من"}],
        [{"text": "🔄 بروزرسانی ربات"}],
    ]
    if user_id is not None and _is_admin(user_id):
        rows.append([{"text": "🧪 گزارش آزمون"}, {"text": "🧾 حسابرسی نتایج"}], [{"text": "🧹 پاکسازی هشدارها"}])
    return {"keyboard": rows, "resize_keyboard": True, "is_persistent": True}


def _eco_label(kv_get=None) -> str:
    try:
        from smart_money.eco import is_eco_enabled
        if is_eco_enabled(kv_get):
            return "☀️ خروج از Eco → عادی"
        return "🌙 حالت Eco (۳m→۱h)"
    except Exception:
        return "🌙 حالت Eco"

def main_menu_keyboard(user_id=None):
    rows = [
        [
            {"text": "⚡ تحلیل فوری", "callback_data": "ia_menu"},
            {"text": "🔔 ستاپ‌های فعال", "callback_data": "setups"},
        ],
        [
            {"text": "📊 ژورنال و نتایج", "callback_data": "strategies"},
            {"text": "📚 آموزش اصطلاحات", "callback_data": "education"},
        ],
        [
            {"text": "🖥 وضعیت ربات", "callback_data": "status"},
            {"text": "❓ راهنما", "callback_data": "help"},
        ],
        [
            {"text": "📜 قوانین ستاپ‌ها", "callback_data": "laws"},
            {"text": "📈 عملکرد لاین‌ها", "callback_data": "lanes_perf"},
        ],
        [
            {"text": "⚡ VSM فیوچرز", "callback_data": "vsm_menu"},
            {"text": "💎 VSMS اسپات", "callback_data": "vsms_menu"},
        ],
    ]
    if user_id is not None and _is_admin(user_id):
        # Main menu: only current strategies — Eco + VIP/Exclusive live controls
        try:
            from database.bot_kv import get_json as _kv_get
            eco_lbl = _eco_label(_kv_get)
        except Exception:
            eco_lbl = "🌙 حالت Eco"
        rows.append([
            {"text": eco_lbl, "callback_data": "eco_toggle"},
            {"text": "📦 تنظیمات قدیمی", "callback_data": "old_setup"},
        ])
        rows.append([
            {"text": "💎 لیست VIP", "callback_data": "vip_list"},
            {"text": "➕ افزودن VIP", "callback_data": "vip_add"},
            {"text": "➖ حذف VIP", "callback_data": "vip_remove"},
        ])
        rows.append([
            {"text": "🔷 لیست Exclusive", "callback_data": "exclusive_list"},
            {"text": "➕ افزودن Exclusive", "callback_data": "exclusive_add"},
            {"text": "➖ حذف Exclusive", "callback_data": "exclusive_remove"},
        ])
    return {"inline_keyboard": rows}


def _pending_key(uid: int) -> str:
    return f"tg_pending:{int(uid)}"

def _set_pending(uid: int, value: str | None):
    try:
        from database.bot_kv import get_json, set_json, delete_keys
        if value is None:
            delete_keys([_pending_key(uid)])
        else:
            set_json(_pending_key(uid), {"state": value, "ts": int(time.time())})
    except Exception:
        pass

def _get_pending(uid: int):
    try:
        from database.bot_kv import get_json
        d = get_json(_pending_key(uid), None)
        return (d or {}).get("state") if isinstance(d, dict) else None
    except Exception:
        return None

def _vip_bases_display():
    try:
        from smart_money.owner_laws import load_vip_bases
        from database.bot_kv import get_json
        bases = load_vip_bases(get_json)
        return sorted(bases)
    except Exception:
        return []

def _exclusive_bases_display():
    try:
        from smart_money.ourbit_innovation import _innovation_allowed_bases, _INNOV_ALLOW
        from database.bot_kv import get_json
        return sorted(_innovation_allowed_bases(get_json))
    except Exception:
        return []

def _format_list(title: str, items: list[str], max_show: int = 60) -> str:
    if not items:
        return f"{title}\n━━━━━━━━━━━━━━━━━━\n(خالی)"
    shown = items[:max_show]
    extra = len(items) - len(shown)
    lines = [title, "━━━━━━━━━━━━━━━━━━", f"تعداد: <b>{len(items)}</b>", ""]
    lines.append(", ".join(f"<code>{_e(s)}</code>" for s in shown))
    if extra > 0:
        lines.append(f"\n… و {extra} مورد دیگر")
    return "\n".join(lines)

# ── Eco handlers ──
def handle_eco_status(chat_id, message_id=None, user_id=None):
    try:
        from smart_money.eco import eco_status_text, is_eco_enabled
        from database.bot_kv import get_json
        txt = eco_status_text(get_json) + "\n\n"
        if is_eco_enabled(get_json):
            txt += "✅ Eco فعال: اسکن‌های ۳دقیقه‌ای اسپات/فیوچرز → ۱ساعته. هزینه Railway ~۸۰٪ کمتر (kline/deals ۲۰× کمتر).\nOurbit Exclusive همیشه روشن و جدا است."
        else:
            txt += "✅ حالت عادی: همه اسکن‌ها با سرعت کامل."
        kb = {"inline_keyboard": [
            [{"text": "تغییر وضعیت", "callback_data": "eco_toggle"}],
            [{"text": "◀️ بازگشت", "callback_data": "main_menu"}]
        ]}
        if message_id:
            edit_message(chat_id, message_id, txt, kb)
        else:
            send_message(txt, chat_id, kb)
    except Exception as e:
        send_message(f"❌ خطا: {e}", chat_id)

def handle_eco_toggle(chat_id, message_id=None, user_id=None):
    try:
        from smart_money.eco import is_eco_enabled, set_eco_mode
        from database.bot_kv import get_json, set_json
        cur = is_eco_enabled(get_json)
        ok = set_eco_mode(not cur, set_json, updated_by=int(user_id or 0))
        txt = ("🌙 Eco روشن شد — اسکن ۳m خاموش → ۱h (صرفه‌جویی فعال)" if not cur else "☀️ Eco خاموش شد — بازگشت به ۳m عادی") + ("\n✅ ذخیره شد." if ok else "\n❌ خطا در ذخیره")
        # show status after
        handle_eco_status(chat_id, message_id, user_id)
        send_message(txt, chat_id, main_menu_keyboard(user_id))
    except Exception as e:
        send_message(f"❌ Eco toggle خطا: {e}", chat_id)

def handle_old_setup(chat_id, message_id=None):
    kb = {"inline_keyboard": [
        [{"text": "⚙️ مدیریت ستاپ‌ها", "callback_data": "setup_manage"},
         {"text": "🧪 بک‌تست", "callback_data": "backtest_menu"}],
        [{"text": "🧹 پاکسازی هشدارها", "callback_data": "purge_alerts"},
         {"text": "🌙 قانون امتیاز ۱۰", "callback_data": "score10_manage"}],
        [{"text": "🧾 حسابرسی نتایج", "callback_data": "protected_audit"},
         {"text": "🧬 حسابرسی منبع بازار", "callback_data": "market_audit"}],
        [{"text": "◀️ بازگشت", "callback_data": "main_menu"}],
    ]}
    txt = "📦 <b>تنظیمات قدیمی</b>\n━━━━━━━━━━━━━━━━━━\nهمه کلیدهای قبلی اینجا جمع شدند — منوی اصلی فقط ستاپ‌های فعال را نشان می‌دهد."
    if message_id:
        edit_message(chat_id, message_id, txt, kb)
    else:
        send_message(txt, chat_id, kb)

# ── VIP / Exclusive lists ──
def handle_vip_list(chat_id, message_id=None):
    items = _vip_bases_display()
    txt = _format_list("💎 <b>لیست VIP — نمادهای تحت نظر</b>", items)
    kb = {"inline_keyboard": [
        [{"text": "➕ افزودن", "callback_data": "vip_add"}, {"text": "➖ حذف", "callback_data": "vip_remove"}],
        [{"text": "◀️ بازگشت", "callback_data": "main_menu"}]
    ]}
    if message_id:
        edit_message(chat_id, message_id, txt, kb)
    else:
        send_message(txt, chat_id, kb)

def handle_exclusive_list(chat_id, message_id=None):
    items = _exclusive_bases_display()
    txt = _format_list("🔷 <b>لیست Exclusive (Ourbit Innovation)</b>", items)
    try:
        from database.bot_kv import get_json
        inn = get_json("sm_ourbit_innovation:state_v1", {}) or {}
        tracked = inn.get("tokens", {}) or {}
        if tracked:
            actives = [k for k,v in tracked.items() if (v or {}).get("status")=="ACTIVE"]
            txt += f"\n\n📡 <b>حالت زنده:</b> {len(actives)} فعال — " + ", ".join(f"<code>{_e(b)}</code>" for b in sorted(actives)[:20])
    except Exception:
        pass
    kb = {"inline_keyboard": [
        [{"text": "➕ افزودن", "callback_data": "exclusive_add"}, {"text": "➖ حذف", "callback_data": "exclusive_remove"}],
        [{"text": "◀️ بازگشت", "callback_data": "main_menu"}]
    ]}
    if message_id:
        edit_message(chat_id, message_id, txt, kb)
    else:
        send_message(txt, chat_id, kb)

def _parse_symbols_input(text: str) -> list[str]:
    # Accepts "YBU,COW,STRK" or "YBU COW" or multiline or "YBUSDT"/"YBUUSDT"
    raw = str(text or "").replace("،", ",").replace("\n", ",").replace(" ", ",").replace(";", ",")
    out = []
    seen=set()
    # Known alias: user wrote YBUSDT (6) but means YBU (Ourbit truncates one U)
    _ALIAS = {"YBUSDT": "YBU", "YB": "YBU"}
    for tok in raw.split(","):
        orig = tok.strip().upper().replace("/","").replace("_","").replace("-","")
        if not orig:
            continue
        # alias before stripping
        if orig in _ALIAS:
            t = _ALIAS[orig]
        else:
            t = orig
            if t.endswith("USDT") and len(t)>4:
                t = t[:-4]
                # Fix truncated YBUSDT -> YB => YBU
                if t == "YB" and orig == "YBUSDT":
                    t = "YBU"
            t = t.strip()
        if not t or t=="USDT" or not t.isalnum() or len(t)>16 or t in seen:
            continue
        seen.add(t)
        out.append(t)
    return out

def _apply_vip_add(symbols: list[str]) -> tuple[int,int]:
    from database.bot_kv import get_json, set_json
    from smart_money.owner_laws import normalize_vip_symbols, VIP_KV_KEY, load_vip_bases
    cur = set(load_vip_bases(get_json))
    added=0
    for s in symbols:
        if s not in cur:
            cur.add(s); added+=1
    set_json(VIP_KV_KEY, sorted(cur))
    return added, len(cur)

def _apply_vip_remove(symbols: list[str]) -> tuple[int,int]:
    from database.bot_kv import get_json, set_json
    from smart_money.owner_laws import load_vip_bases, VIP_KV_KEY, normalize_vip_symbols
    cur = set(load_vip_bases(get_json))
    removed=0
    for s in symbols:
        if s in cur:
            cur.remove(s); removed+=1
    set_json(VIP_KV_KEY, sorted(cur))
    return removed, len(cur)

def _apply_exclusive_add(symbols: list[str]) -> tuple[int,int]:
    from database.bot_kv import get_json, set_json
    from smart_money.ourbit_innovation import _KV_INNOV_CUSTOM_KEY, _innovation_allowed_bases
    cur_custom = get_json(_KV_INNOV_CUSTOM_KEY, []) or []
    cur_set = set()
    for x in cur_custom:
        bb = str(x or "").strip().upper().replace("/","").replace("_","").replace("-","")
        if bb.endswith("USDT") and len(bb)>4: bb=bb[:-4]
        if bb: cur_set.add(bb)
    added=0
    for s in symbols:
        if s not in cur_set:
            cur_set.add(s); added+=1
    set_json(_KV_INNOV_CUSTOM_KEY, sorted(cur_set))
    return added, len(_innovation_allowed_bases(get_json))

def _apply_exclusive_remove(symbols: list[str]) -> tuple[int,int]:
    from database.bot_kv import get_json, set_json
    from smart_money.ourbit_innovation import _KV_INNOV_BLOCKLIST_KEY, _KV_INNOV_CUSTOM_KEY, _innovation_allowed_bases
    # Prefer to move to blockllist if it's a core allowed one, otherwise remove from custom
    cur_custom = get_json(_KV_INNOV_CUSTOM_KEY, []) or []
    cur_set = set(str(x or "").strip().upper().replace("/","").replace("_","").replace("-","").replace("USDT","") if str(x or "").strip().upper().endswith("USDT") else str(x or "").strip().upper() for x in cur_custom)
    # Normalize correctly
    norm_custom=set()
    for x in cur_custom:
        bb=str(x or "").strip().upper().replace("/","").replace("_","").replace("-","")
        if bb.endswith("USDT") and len(bb)>4: bb=bb[:-4]
        if bb: norm_custom.add(bb)
    cur_set=norm_custom
    blk = get_json(_KV_INNOV_BLOCKLIST_KEY, []) or []
    blk_set=set()
    for x in blk:
        bb=str(x or "").strip().upper().replace("/","").replace("_","").replace("-","")
        if bb.endswith("USDT") and len(bb)>4: bb=bb[:-4]
        if bb: blk_set.add(bb)
    removed=0
    for s in symbols:
        ss=str(s or "").strip().upper()
        if ss.endswith("USDT") and len(ss)>4: ss=ss[:-4]
        if ss in cur_set:
            cur_set.remove(ss); removed+=1
        else:
            # block it
            if ss not in blk_set:
                blk_set.add(ss); removed+=1
    set_json(_KV_INNOV_CUSTOM_KEY, sorted(cur_set))
    set_json(_KV_INNOV_BLOCKLIST_KEY, sorted(blk_set))
    return removed, len(_innovation_allowed_bases(get_json))

def handle_vip_add_prompt(chat_id, uid):
    _set_pending(uid, "await_vip_add")
    send_message("✍️ لیست VIP — افزودن\n\nنام نمادها را بفرستید (با کاما یا خط جدید): مثلا\n<code>YBU,COW,STRK,MAGMA</code> یا <code>YBUSDT</code>\nیا فایل <code>.txt</code> با همین فرمت ارسال کنید.", chat_id)

def handle_vip_remove_prompt(chat_id, uid):
    items=_vip_bases_display()
    if not items:
        send_message("💎 VIP خالی است.", chat_id); return
    # Show tick-select keyboard (chunked)
    rows=[]
    for sym in items[:30]:
        rows.append([{"text": f"❌ {sym}", "callback_data": f"vip_rm_{sym}"}])
    rows.append([{"text": "◀️ بازگشت", "callback_data": "main_menu"}])
    send_message("➖ <b>حذف VIP</b> — روی نماد بزنید:", chat_id, {"inline_keyboard": rows})

def handle_exclusive_add_prompt(chat_id, uid):
    _set_pending(uid, "await_exclusive_add")
    send_message("✍️ Exclusive — افزودن\n\nنمادها را بفرستید: <code>YBU,COW,STRK,MAGMA,ALGO</code>\nیا فایل <code>.txt</code>", chat_id)

def handle_exclusive_remove_prompt(chat_id, uid):
    items=_exclusive_bases_display()
    rows=[]
    for sym in items[:30]:
        rows.append([{"text": f"❌ {sym}", "callback_data": f"exc_rm_{sym}"}])
    rows.append([{"text": "◀️ بازگشت", "callback_data": "main_menu"}])
    send_message("➖ <b>حذف Exclusive</b> — روی نماد بزنید:", chat_id, {"inline_keyboard": rows})


def _back_row(to="main_menu"):
    return [[{"text": "◀️ بازگشت", "callback_data": to}]]


def ia_classes_keyboard():
    return {"inline_keyboard": [
        [{"text": "🪙 کریپتو", "callback_data": "ia_crypto"},
         {"text": "💱 فارکس", "callback_data": "ia_forex"}],
        [{"text": "🥇 کامادیتی", "callback_data": "ia_cmdty"},
         {"text": "📈 استاکس", "callback_data": "ia_stocks"}],
        *_back_row(),
    ]}


def _symbol_grid(symbols, prefix, per_row=4, names=None):
    rows, row = [], []
    for s in symbols:
        label = names.get(s, s) if names else s.replace("USDT", "")
        row.append({"text": label, "callback_data": f"{prefix}{s}"})
        if len(row) == per_row:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([{"text": "◀️ بازگشت", "callback_data": "ia_menu"}])
    return {"inline_keyboard": rows}


def backtest_symbols_keyboard():
    return _symbol_grid(CRYPTO_SYMBOLS[:9], "bt_", per_row=3)


def mem_menu_keyboard():
    return {"inline_keyboard": [
        [{"text": "💚 عضویت رایگان (معرفی‌نامه صرافی)", "callback_data": "mem_free"}],
        [{"text": "💳 عضویت ویژه (پرداخت)", "callback_data": "mem_paid"}],
        [{"text": "🪪 وضعیت من", "callback_data": "mem_status"}],
        *_back_row(),
    ]}


def strategy_list_keyboard():
    return {"inline_keyboard": [
        [{"text": "💧 Sweep + MSS", "callback_data": "strat_LSR"},
         {"text": "📈 BOS First Pullback", "callback_data": "strat_BOS1"}],
        [{"text": "📐 Trendline Retest", "callback_data": "strat_TLR"},
         {"text": "🏦 Supply/Demand", "callback_data": "strat_SDR"}],
        [{"text": "🔄 Breaker / IFVG", "callback_data": "strat_IFVG"},
         {"text": "🧬 P1234", "callback_data": "strat_P1234"}],
        [{"text": "📏 Channel Break", "callback_data": "strat_TLBREAK"}],
        [{"text": "📊 همه نتایج Setupها", "callback_data": "strategies"},
         {"text": "◀️ بازگشت", "callback_data": "main_menu"}],
    ]}


# ─── منو و راهنما ───

def handle_start(chat_id, user=None):
    user = user or {}
    mem.register_user(int(user.get("id", chat_id)), _uname(user),
                      user.get("first_name", ""))
    text = (
        "🏁 <b>Viva Signal Bot</b>\n"
        f"📢 کانال: <b>{CHANNEL_NAME}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "🧠 موتور SMC v7 + ستاپ‌های اعتبارسنجی‌شده 📐\n"
        "⚡ تحلیل فوری نماد دلخواهت با چارت\n"
        "🔔 ستاپ‌های فعال با نقطه ورود/خروج دقیق\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"{mem.plan_status_fa(int(user.get('id', chat_id)), _uname(user))}\n"
        "از دکمه‌ها شروع کن 👇"
    )
    # Clear the old persistent reply keyboard once; navigation stays in Telegram's bottom Menu.
    api_call("sendMessage", {"chat_id": chat_id, "text": "🔄 منوی پایین بروزرسانی شد.", "reply_markup": json.dumps({"remove_keyboard": True})})
    send_message(text, chat_id, main_menu_keyboard(user.get("id")))


def handle_help(chat_id, user_id=None):
    text = (
        "❓ <b>راهنما</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "⚡ <b>تحلیل فوری</b> — نماد رو انتخاب کن، اسکن زنده + چارت می‌گیری.\n"
        "🔔 <b>ستاپ‌های فعال</b> — ۱۰ ستاپ آخر با دکمه‌ی جزئیات و چارت.\n"
        "💎 <b>عضویت</b> — رایگان با معرفی‌نامه صرافی یا ویژه.\n\n"
        "📊 <b>چرخه سیگنال کانال:</b>\n"
        "۱) 🔔 Setup شکل گرفت ۲) ⚡ نزدیک ورود ۳) ✅ تأیید ورود\n"
        "۴) 🥇 TP1: ۶۰٪ بستن + استاپ به ورود ۵) 📊 نتیجه نهایی\n\n"
        "📋 دستورات: /start /analysis /setups /membership /stats /status"
    )
    if user_id is not None and _is_admin(user_id):
        text += ("\n\n👑 <b>ادمین:</b> /backtest SYMBOL /approve UID "
                 "/activate UID MONTHS /users /signals /scorewindow [on|off]")
    send_message(text, chat_id, main_menu_keyboard(user_id))


# ─── وضعیت و آمار ───

def handle_status(chat_id, user_id=None):
    from database.db import get_dashboard_summary
    try:
        s = get_dashboard_summary()
        sig_line = f"📡 سیگنال‌های تأییدشده: <b>{s['total_signals']}</b>  🎯 WR: <b>{s['winrate']}%</b>"
        confirmed_open = int(s.get("pending", 0) or 0)
    except Exception:
        sig_line = "📡 اتصال دیتابیس در دسترس نیست"
    try:
        from database.candidate_store import get_active_candidates
        active = len(get_active_candidates())
    except Exception:
        active = "؟"
    if 'confirmed_open' not in locals():
        confirmed_open = 0
    text = (
        "🖥 <b>وضعیت ربات</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🟢 آنلاین  •  ⏱ {datetime.now(timezone.utc).strftime('%H:%M')} UTC\n"
        f"📦 نسخه: {SETTINGS.version}\n"
        f"🔔 ستاپ‌های فعال: <b>{active}</b>\n"
        f"{sig_line}\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "🧭 چیدمان اسکن (هم‌راستا با بستن کندل):\n"
        f"├ اسکن کامل: هر {SETTINGS.full_scan_minutes} دقیقه\n"
        f"└ مانیتور: هر {SETTINGS.monitor_minutes} دقیقه (دقیقه ۱ هر کندل)\n"
        "📊 MTF: 1D→4H→1H→15M | 1H→15M→5M\n"
        "🛡 Lifecycle: Entry Fill Gate • حداکثر ۳ پوزیشن مستقل / Symbol+Trigger • لینک یکتای -K######"
    )
    # Owner 2026-12-26: append the REAL smart-money lane state.
    try:
        text += "\n" + "\n".join(_smart_status_lines())
    except Exception:
        pass
    # Eco + VIP/Exclusive summary for admin
    if user_id is not None and _is_admin(user_id):
        try:
            from smart_money.eco import eco_status_text
            from database.bot_kv import get_json
            text += "\n━━━━━━━━━━━━━━━━━━\n" + eco_status_text(get_json)
            # Show current lists counts
            vip = _vip_bases_display()
            exc = _exclusive_bases_display()
            text += f"\n💎 VIP: {len(vip)} نماد • 🔷 Exclusive: {len(exc)} نماد"
            # live Innovation active count
            inn = get_json("sm_ourbit_innovation:state_v1", {}) or {}
            toks = inn.get("tokens", {}) or {}
            act = [k for k,v in toks.items() if (v or {}).get("status")=="ACTIVE"]
            if act:
                text += f"\n📡 Innovation زنده: {len(act)} — " + ", ".join(act[:10])
        except Exception:
            pass
    send_message(text, chat_id, main_menu_keyboard(user_id))


def handle_stats(chat_id, user_id=None):
    from database.db import get_dashboard_summary, get_strategy_performance
    try:
        s = get_dashboard_summary()
        wr_e = "🏆" if s['winrate'] >= 60 else "⭐" if s['winrate'] >= 50 else "⚠️"
        lines = [
            "📊 <b>آمار کانال</b>",
            "━━━━━━━━━━━━━━━━━━",
            f"📈 کل سیگنال‌ها: <b>{s['total_signals']}</b>  (✅ {s['wins']} | ❌ {s['losses']} | ⏳ {s['pending']} | ⚪ No Trade {s.get('no_trade', 0)})",
            f"{wr_e} Win Rate: <b>{s['winrate']}%</b>",
            f"💰 میانگین PnL: <b>{s['avg_pnl']:+.2f}%</b>",
            f"🚀 بهترین: {s['best_pnl']:+.2f}%  •  🕳 بدترین: {s['worst_pnl']:+.2f}%",
            f"⭐ میانگین امتیاز: {s['avg_score']}",
        ]
        try:
            strats = get_strategy_performance()[:5]
            if strats:
                lines.append("━━━━━━━━━━━━━━━━━━\n🔮 <b>برترین ستاپ‌ها:</b>")
                for st in strats:
                    e = "🏆" if st['winrate'] >= 70 else "⭐" if st['winrate'] >= 55 else "⚠️"
                    lines.append(
                        f"{e} {st['strategy_fa']} — {st['total']} ترید | "
                        f"WR {st['winrate']:.0f}% | {st['avg_pnl']:+.2f}%"
                    )
        except Exception:
            pass
        lines.append("━━━━━━━━━━━━━━━━━━\n🧪 آمار زنده کانال است، نه بک‌تست.")
        send_message("\n".join(lines), chat_id, main_menu_keyboard(user_id))
    except Exception as e:
        send_message(f"❌ خطا در دریافت آمار: {e}", chat_id, main_menu_keyboard(user_id))


# ─── Smart Money lanes (current project: VSM / VSMS / Innovation) ───

def _smart_open_lines(limit: int = 10) -> list[str]:
    """Open smart-money positions from KV (real current-project state)."""
    lines: list[str] = []
    try:
        from database.bot_kv import get_json
    except Exception:
        return lines
    try:
        codes = get_json("sm_flow:pos_index", []) or []
        shown = 0
        for code in list(codes):
            if shown >= limit:
                break
            st = get_json(f"sm_flow:pos:{code}", {}) or {}
            if not isinstance(st, dict) or st.get("status") != "OPEN":
                continue
            shown += 1
            lane = str(st.get("lane") or "scorer")
            lane_fa = {"scorer": "VSM", "ignite_vsm": "VSM · Ignite",
                       "ignite_spot": "VSMS · Ignite",
                       "spot_hunter": "VSMS"}.get(lane, lane)
            dir_e = "🟢" if str(st.get("direction") or "") == "LONG" else "🔴"
            lines.append(
                f"{dir_e} <b>{_e(st.get('symbol') or '')}</b> · {_e(lane_fa)}"
                f" · ورود {_fmt(float(st.get('entry') or 0.0))}")
    except Exception:
        pass
    try:
        state = get_json("sm_spot_hunter:state_v1", {}) or {}
        cds = state.get("cooldowns") or {}
        if isinstance(cds, dict):
            items = sorted(
                cds.items(),
                key=lambda kv: -int((kv[1] or {}).get("ts") or 0))[:5]
            for base, c in items:
                c = c or {}
                lines.append(
                    f"⚪ اسپات <b>{_e(base)}</b> · اخیر · کد "
                    f"<code>{_e(c.get('code') or '')}</code>")
    except Exception:
        pass
    try:
        inn = get_json("sm_ourbit_innovation:state_v1", {}) or {}
        if isinstance(inn, dict):
            pos = (inn.get("open_positions") or inn.get("positions")
                   or inn.get("active"))
            n = len(pos) if isinstance(pos, (list, dict)) else 0
            if n:
                lines.append(f"🔒 اینوویشن اوربیت: <b>{n}</b> پوزیشن باز")
    except Exception:
        pass
    return lines


def _smart_status_lines() -> list[str]:
    """Compact smart-money block appended to the legacy status card."""
    out = ["━━━━━━━━━━━━━━━━━━", "⚡ <b>لاین‌های Smart Money</b>"]
    opens = _smart_open_lines(limit=5)
    if opens:
        out.append(f"پوزیشن‌های باز: <b>{len(opens)}</b>")
        out.extend(opens)
    else:
        out.append("پوزیشن باز فعالی ثبت نشده است.")
    try:
        from database.bot_kv import get_json
        state = get_json("sm_spot_hunter:state_v1", {}) or {}
        rejects = ((state.get("last_diag") or {}).get("rejects") or {})
        tops = []
        for k, v in (rejects.items() if isinstance(rejects, dict) else ()):
            try:
                tops.append((int(v), str(k)))
            except Exception:
                continue
        tops.sort(reverse=True)
        if tops:
            out.append("🧹 شایع‌ترین رد اسپات: " + "، ".join(
                f"{_e(k)} ×{n}" for n, k in tops[:3]))
    except Exception:
        pass
    return out


def handle_laws(chat_id, user_id=None):
    """Owner 2026-12-26: the current-project setup laws, in-bot summary.
    Full law book: LAWS_AND_REQUIREMENTS.md in the repo."""
    text = (
        "📜 <b>قوانین ستاپ‌های فعلی پروژه</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "<b>۱) VSM — فیوچرز (اسکورر + Ignite)</b>\n"
        "• تأیید فقط با <b>دادهٔ واقعی حجم معامله‌شده</b>: خالص خرید/فروش، "
        "CVD و دفتر سفارش (عمق) باید موجود و هم‌جهت باشند؛ دادهٔ خالی یعنی "
        "بدون سیگنال — البروکس به‌تنهایی تأیید نمی‌کند.\n"
        "• حجم تکمیل‌شدهٔ ۵دقیقه/۱دقیقه واقعی؛ عمق از صرافی معتبر "
        "(Binance/Bitget) چون اوربیت فیوچرز دفتر ندارد.\n"
        "• فقط <b>یک سیگنال فعال برای هر نماد</b>؛ فلیپ فقط بعد از بستن + تأیید تازه.\n"
        "• سقف تحویل: <b>۵ کارت در ساعت</b>.\n"
        "\n"
        "<b>۲) VSMS — اسپات</b>\n"
        "• کریپتوی خالص، نقدشوندگی روزانه ≥ $500K در اوربیت، عمر &gt; ۷ روز.\n"
        "• حجم تکمیل‌شده ≥ ۱.۵×؛ گیت‌های قدیمی ۲.۶×/واش/اسکور ۶۵ حذف شده‌اند.\n"
        "• وضعیت Assessment اوربیت دیگر مانع اسپات نیست.\n"
        "\n"
        "<b>۳) خروج سخت‌گیرانه (همهٔ لاین‌ها)</b>\n"
        "• خروج اضطراری/زونی فقط با هر سه شرط: قیمت در اکستریم مهم "
        "عرضه/تقاضا + تغییر ساختار تأییدشده + حداقل <b>۷۰٪ جریان مخالف واقعی</b> "
        "با عمق کافی.\n"
        "• یک کندل قرمز یا افت جزئی جریان، خروج نیست.\n"
        "\n"
        "<b>۴) Innovation اوربیت</b> — کارت‌های انحصاری ULTRA HIGH RISK دست‌نخورده‌اند.\n"
        "<b>لاین کیف‌پول</b> — فعلاً خاموش تا کالیبراسیون کامل.\n"
        "\n"
        "💰 مدیریت سرمایه: $1,000 · $100 · $60 زنده + $40 امن · لوریج 20×\n"
        "📄 نسخهٔ کامل قوانین در ریپو: <code>LAWS_AND_REQUIREMENTS.md</code>"
    )
    send_message(text, chat_id, main_menu_keyboard(user_id))


def handle_lanes_perf(chat_id, user_id=None):
    """Weekly per-lane outcome calibration (lane × direction)."""
    try:
        from smart_money.outcome_log import weekly_summary
        text = weekly_summary(days=7)
    except Exception:
        text = "📊 دادهٔ عملکرد لاین‌ها فعلاً در دسترس نیست."
    send_message(text, chat_id, main_menu_keyboard(user_id))



# ─── VSM / VSMS live lanes (owner 2026-12-26) ─────────────────────────
# On-demand only: every press reads the local KV / outcome log — no
# background jobs, no extra Railway consumption.

def lane_menu_keyboard(lane: str):
    p = str(lane or "VSM").lower()
    return {"inline_keyboard": [
        [{"text": "🔓 پوزیشن‌های باز", "callback_data": f"{p}_open"}],
        [{"text": "📊 آمار لحظه‌ای", "callback_data": f"{p}_stats"}],
        [{"text": "◀️ بازگشت", "callback_data": "main_menu"}],
    ]}


def handle_lane_menu(chat_id, lane, edit_mid=None):
    lane_u = str(lane or "VSM").upper()
    title = ("⚡ <b>VSM — فیوچرز</b>" if lane_u == "VSM"
             else "💎 <b>VSMS — اسپات</b>")
    text = (f"{title}\n\n"
            "🔓 پوزیشن‌های باز و فعال (با لینک به کانال خودش)\n"
            "📊 آمار لحظه‌ای از امروز ساعت ۰۴:۳۰ تهران\n\n"
            "کدوم بخش رو می‌خوای؟")
    kb = lane_menu_keyboard(lane_u)
    if edit_mid:
        edit_message(chat_id, edit_mid, text, kb)
    else:
        send_message(text, chat_id, kb)


def _stats_since_ms() -> int:
    """Owner 2026-12-27: stats window anchored at 2026-12-26 04:30
    Asia/Tehran -- the dawn the strict laws went live (setups before it
    were incomplete and must not pollute the numbers).  BOTH lanes
    (VSM futures + VSMS spot) read this same anchored window; the
    pairing/counting lives in ``cohort_stats``."""
    try:
        from zoneinfo import ZoneInfo
        anchor = datetime(2026, 12, 26, 4, 30,
                          tzinfo=ZoneInfo("Asia/Tehran"))
        return int(anchor.timestamp() * 1000)
    except Exception:
        return int(datetime(2026, 12, 26, 1, 0,
                            tzinfo=timezone.utc).timestamp() * 1000)

def _handle_lane_stats(chat_id, lane):
    from smart_money.outcome_log import (VSMS_LANES, VSM_LANES, cohort_stats,
                                         load_outcomes)
    lane_u = str(lane or "VSM").upper()
    rows = load_outcomes(since_ms=_stats_since_ms())
    if lane_u == "VSM":
        st = cohort_stats(rows, lanes=VSM_LANES, margin=100.0, leverage=20)
        icon = "⚡"
    else:
        st = cohort_stats(rows, lanes=VSMS_LANES, margin=100.0, leverage=1)
        icon = "💎"
    text = (
        f"{icon} <b>آمار لحظه‌ای {lane_u}</b>\n"
        "از ۲۶ دسامبر ۲۰۲۶ · ساعت ۰۴:۳۰ (تهران)\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"📂 کل پوزیشن‌ها: <b>{st['total']}</b>\n"
        f"🔒 بسته‌شده: <b>{st['closed']}</b>\n"
        f"🔓 باز: <b>{st['open']}</b>\n"
        f"🎯 وین‌ریت: <b>{st['winrate']:.1f}%</b> "
        f"({st['wins']} برد / {st['losses']} باخت)\n"
        f"💰 مجموع سود: <b>${st['gross_profit']:,.2f}</b>\n"
        f"🔴 مجموع ضرر: <b>${st['gross_loss']:,.2f}</b>\n"
        f"🧮 خالص سود/ضرر: <b>${st['net']:+,.2f}</b>"
    )
    p = lane_u.lower()
    kb = {"inline_keyboard": [
        [{"text": "🔄 بروزرسانی آمار", "callback_data": f"{p}_stats"}],
        [{"text": "◀️ بازگشت", "callback_data": f"{p}_menu"}],
    ]}
    send_message(text, chat_id, kb)


def _lane_open_lines(lane: str, limit: int = 15) -> list[str]:
    from smart_money.card_text import duration_fa
    try:
        from smart_money.telegram import telegram_message_link
    except Exception:
        telegram_message_link = None

    def _link(chat, mid):
        if not telegram_message_link or not mid:
            return ""
        return telegram_message_link(str(chat or ""), int(mid))

    lines: list[str] = []
    try:
        from database.bot_kv import get_json
    except Exception:
        return lines
    now = int(time.time() * 1000)
    if str(lane).upper() == "VSM":
        chat_env = (os.getenv("FUTURES_FLOW_CHAT_ID", "").strip()
                    or os.getenv("CHAT_ID_TF_1D", "").strip())
        try:
            codes = get_json("sm_flow:pos_index", []) or []
        except Exception:
            codes = []
        for code in list(codes):
            try:
                st = get_json(f"sm_flow:pos:{code}", {}) or {}
            except Exception:
                continue
            if not isinstance(st, dict) or st.get("status") != "OPEN":
                continue
            if str(st.get("lane") or "scorer") not in ("scorer", "ignite_vsm"):
                continue
            dir_fa = "لانگ 🟢" if st.get("direction") == "LONG" else "شورت 🔴"
            opened = int(st.get("opened_at_ms") or 0)
            # Owner 2026-12-27: the open list follows the same
            # 2026-12-26 04:30 Tehran anchor as the stats -- older
            # (pre-law) positions must not appear here.
            if opened and opened < _stats_since_ms():
                continue
            age = duration_fa(now - opened) if opened else "—"
            link = _link(st.get("chat_id") or chat_env,
                         int(st.get("text_msg_id") or st.get("root_id") or 0))
            code_txt = (f'<a href="{link}"><code>{_e(code)}</code></a>' if link
                        else f"<code>{_e(code)}</code>")
            lines.append(
                f"• <b>{_e(st.get('symbol') or '')}</b> · {dir_fa} · "
                f"ورود <code>{_fmt(float(st.get('entry') or 0.0))}</code> · "
                f"⏱ {age}\n  {code_txt}")
            if len(lines) >= limit:
                break
    else:
        chat_env = (os.getenv("SPOT_HUNTER_CHAT_ID", "").strip()
                    or os.getenv("CHAT_ID_SPOT", "").strip())
        try:
            state = get_json("sm_spot_hunter:state_v1", {}) or {}
        except Exception:
            state = {}
        cds = (state.get("cooldowns") or {}) if isinstance(state, dict) else {}
        items = []
        if isinstance(cds, dict):
            items = sorted(cds.items(),
                           key=lambda kv: -int((kv[1] or {}).get("ts") or 0))
        for base, c in items:
            c = c or {}
            if str(c.get("status") or "") == "CLOSED":
                continue
            ts = int(c.get("ts") or 0)
            # Owner 2026-12-27: same 2026-12-26 04:30 Tehran anchor
            # as stats (replaces the old 72h recency guess).
            if ts and ts < _stats_since_ms():
                continue
            age = duration_fa(now - ts) if ts else "—"
            link = _link(c.get("chat_id") or chat_env,
                         int(c.get("msg_id") or c.get("last_msg_id") or 0))
            code = str(c.get("code") or "")
            code_txt = (f'<a href="{link}"><code>{_e(code)}</code></a>' if link
                        else f"<code>{_e(code)}</code>")
            lines.append(
                f"• <b>{_e(str(base) + 'USDT')}</b> · لانگ 🟢 · "
                f"ورود <code>{_fmt(float(c.get('entry') or c.get('price') or 0.0))}</code> · "
                f"⏱ {age}\n  {code_txt}")
            if len(lines) >= limit:
                break
    return lines


def _handle_lane_open(chat_id, lane):
    lane_u = str(lane or "VSM").upper()
    lines = _lane_open_lines(lane_u)
    title = ("⚡ <b>پوزیشن‌های باز VSM</b>" if lane_u == "VSM"
             else "💎 <b>پوزیشن‌های باز VSMS</b>")
    if lines:
        text = title + f" ({len(lines)})\n━━━━━━━━━━━━━━━━━━\n" + "\n".join(lines)
    else:
        text = title + "\n━━━━━━━━━━━━━━━━━━\nپوزیشن باز فعالی ثبت نشده است."
    p = lane_u.lower()
    kb = {"inline_keyboard": [
        [{"text": "🔄 بروزرسانی", "callback_data": f"{p}_open"}],
        [{"text": "◀️ بازگشت", "callback_data": f"{p}_menu"}],
    ]}
    send_message(text, chat_id, kb)


# ─── تحلیل فوری ───

def handle_ia_menu(chat_id, message_id=None):
    text = (
        "⚡ <b>تحلیل فوری</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "بازار رو انتخاب کن؛ اسکن زنده SMC انجام میشه و چارت + نقاط ورود/خروج می‌گیری.\n"
        f"💡 سهمیه رایگان: {mem.FREE_ANALYSIS_LIMIT} تحلیل"
    )
    if message_id:
        edit_message(chat_id, message_id, text, ia_classes_keyboard())
    else:
        send_message(text, chat_id, ia_classes_keyboard())


def handle_instant_analysis(chat_id, symbol, user):
    uid, uname = int(user.get("id", chat_id)), _uname(user)
    ok, reason = mem.can_use_analysis(uid, uname)
    if not ok:
        send_message(reason, chat_id, mem_menu_keyboard())
        return
    send_message(f"⏳ در حال اسکن زنده <b>{symbol}</b> …", chat_id)

    def _work():
        try:
            from analysis.quality_engine import scan_bundle
            from data.fetcher import get_market_bundle
            bundle = get_market_bundle(symbol)
            candidates = scan_bundle(bundle)
            ready = [c for c in candidates if c.execution_ready]
            pool = ready or candidates
            if not pool:
                tk = bundle.ticker or {}
                chg = tk.get("price24hPcnt")
                try:
                    chg_txt = f"{float(chg) * 100:+.2f}%" if chg is not None else "—"
                except Exception:
                    chg_txt = "—"
                mem.consume_analysis(uid, uname)
                send_message(
                    f"🪙 <b>{symbol}</b>\n━━━━━━━━━━━━━━━━━━\n"
                    "🔍 الان ستاپ تمیزی نداریم؛ بازار وسط ناحیه‌هاست. "
                    "وقتی قیمت به ناحیه معتبر برسه، آلارم کانال میاد.\n"
                    f"📈 تغییر ۲۴ساعته: {chg_txt}",
                    chat_id, main_menu_keyboard(uid))
                return
            best = max(pool, key=lambda c: c.score)
            mem.consume_analysis(uid, uname)
            _send_candidate_card(chat_id, best, bundle=bundle, title="⚡ تحلیل فوری")
            send_message(f"💡 {mem.plan_status_fa(uid, uname)}", chat_id,
                         main_menu_keyboard(uid))
        except Exception as e:
            send_message(f"❌ خطا در تحلیل {symbol}: {e}", chat_id,
                         ia_classes_keyboard())

    threading.Thread(target=_work, daemon=True).start()


def handle_unsupported_market(chat_id, symbol, label):
    send_message(
        f"{label} <b>{symbol}</b>\n━━━━━━━━━━━━━━━━━━\n"
        "🗓 دیتای لحظه‌ای این بازار هنوز به موتور اسکن وصل نیست؛ "
        "در نسخه بعدی فعال می‌شود. فعلاً «🪙 کریپتو» کامل در دسترسه.",
        chat_id, ia_classes_keyboard())


# ─── کارت ستاپ (مشترک) ───

def _fmt(p: float) -> str:
    if p >= 100:
        return f"{p:,.2f}"
    if p >= 1:
        return f"{p:,.3f}"
    return f"{p:.5f}".rstrip("0")


def _analysis_card_text(c, title: str) -> str:
    dir_e = "🟢 LONG" if c.direction == "LONG" else "🔴 SHORT"
    style_fa = "سوینگ 🌊" if c.style == "SWING" else "اسکالپ ⚡"
    entry, sl, tp1, tp2 = c.planned_entry, c.sl, c.tp1, c.tp2
    risk = abs(entry - sl)
    risk_pct = (risk / entry * 100) if entry else 0
    lines = [
        f"{title} — <b>{c.symbol}</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"🧭 جهت: <b>{dir_e}</b>  |  {style_fa}",
        f"🔮 ستاپ: {c.strategy_fa}  ⭐ {c.score}/10",
        "━━━━━━━━━━━━━━━━━━",
        f"📥 ناحیه ورود: {_fmt(c.entry_zone_bottom)} – {_fmt(c.entry_zone_top)}",
        f"🎯 ورود پیشنهادی: <b>{_fmt(entry)}</b>",
        f"🛑 استاپ: <code>{_fmt(sl)}</code> (ریسک {risk_pct:.2f}%)",
        f"🥇 تارگت اول: {_fmt(tp1)} (R {c.rr_tp1:.2f}) ← ۶۰٪ ببند، استاپ ببر به ورود",
        f"🥈 تارگت دوم: {_fmt(tp2)} (R {c.rr_tp2:.2f}) ← باقی پوزیشن",
    ]
    try:
        from bot.messages_v7 import _ai_note
        note = _ai_note(c)
        if note:
            lines.append("━━━━━━━━━━━━━━━━━━")
            lines.append(note)
    except Exception:
        pass
    lines.append("⚠️ مدیریت سرمایه با خودته؛ این یک هشدار آموزشیه، نه دستور قطعی.")
    return "\n".join(lines)


def _send_candidate_card(chat_id, c, bundle=None, title="🔔 ستاپ فعال"):
    df = None
    if bundle is not None:
        # Charts stay on the setup's native trigger timeframe.  MTF context is
        # prose only; even an admin drill-down may not move TLBREAK geometry.
        df = bundle.get(c.trigger_timeframe)
    else:
        try:
            from data.fetcher import get_klines
            tf = c.trigger_timeframe
            df = get_klines(c.symbol, tf, 200)
        except Exception:
            df = None
    caption = _analysis_card_text(c, title)
    back = {"inline_keyboard": [[{"text": "◀️ بازگشت", "callback_data": "setups"}]]}
    if df is not None and len(df) > 30:
        try:
            from bot.messages_v7 import generate_chart
            png = generate_chart(df, c, confirmed=False)
            if png:
                send_photo(chat_id, png, caption, back)
                return
        except Exception as e:
            print(f"chart error: {e}")
    send_message(caption, chat_id, back)


# ─── ستاپ‌های فعال ───

def handle_setups(chat_id, message_id=None):
    try:
        from database.candidate_store import get_active_candidates
        cands = get_active_candidates() or []
    except Exception as e:
        send_message(f"❌ خطا: {e}", chat_id, main_menu_keyboard())
        return
    cands = cands[-10:][::-1]
    if not cands:
        # Owner 2026-12-26: legacy candidates empty != nothing open --
        # the smart-money lanes (VSM/VSMS) keep their own position store.
        smart = _smart_open_lines()
        if smart:
            send_message(
                "🔔 <b>ستاپ‌های فعال</b>\n━━━━━━━━━━━━━━━━━━\n"
                "⚡ <b>پوزیشن‌های باز لاین‌ها</b>\n" + "\n".join(smart),
                chat_id, main_menu_keyboard())
            return
        send_message(
            "🔔 <b>ستاپ‌های فعال</b>\n━━━━━━━━━━━━━━━━━━\n"
            "الان ستاپ فعالی نداریم — موتور در حال اسکنه؛ اولین آلارم توی کانال میاد.",
            chat_id, main_menu_keyboard())
        return
    tokens = {}
    rows = []
    for i, c in enumerate(cands):
        # Candidate id is durable in SQLite and fits Telegram's 64-byte callback limit.
        tok = f"su_{c.signal_id}"
        tokens[tok] = c
        dir_e = "🟢" if c.direction == "LONG" else "🔴"
        rows.append([{"text": f"{dir_e} {c.symbol.replace('USDT','')} · {c.setup_code} · ⭐{c.score} · {c.style[:1]}",
                      "callback_data": tok}])
    rows.append([{"text": "◀️ بازگشت", "callback_data": "main_menu"}])
    _remember_tokens(_setup_tokens, chat_id, tokens)
    text = ("🔔 <b>ستاپ‌های فعال</b> (۱۰ مورد آخر)\n━━━━━━━━━━━━━━━━━━\n"
            "روی هر کدوم بزن تا کارت کامل + چارت زنده رو ببینی 👇")
    _smart = _smart_open_lines()
    if _smart:
        text += ("\n━━━━━━━━━━━━━━━━━━\n⚡ <b>پوزیشن‌های باز لاین‌ها</b>\n"
                 + "\n".join(_smart))
    if message_id:
        edit_message(chat_id, message_id, text, {"inline_keyboard": rows})
    else:
        send_message(text, chat_id, {"inline_keyboard": rows})


def handle_setup_detail(chat_id, token):
    c = _setup_tokens.get(str(chat_id), {}).get(token)
    if c is None and str(token).startswith("su_"):
        try:
            from database.candidate_store import get_active_candidates
            wanted = str(token)[3:]
            c = next((x for x in get_active_candidates() if x.signal_id == wanted), None)
        except Exception:
            c = None
    if c is None:
        send_message("⏳ این ستاپ دیگر فعال نیست یا منقضی شده؛ دوباره «🔔 ستاپ‌های فعال» رو باز کن.",
                     chat_id, main_menu_keyboard())
        return
    send_message(f"⏳ آماده‌سازی چارت <b>{c.symbol}</b> …", chat_id)

    def _work():
        _send_candidate_card(chat_id, c, title="🔔 ستاپ فعال")

    threading.Thread(target=_work, daemon=True).start()


# ─── عضویت ───

def handle_membership(chat_id, user, message_id=None):
    uid, uname = int(user.get("id", chat_id)), _uname(user)
    text = (
        "💎 <b>عضویت ویوا مون لب</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"🪪 وضعیت فعلی: {mem.plan_status_fa(uid, uname)}\n\n"
        "💚 <b>رایگان:</b> واریز حداقل ۵۰$ از لینک معرفی‌نامه ما در یکی از صرافی‌ها "
        "و ارسال UID → لینک یک‌بارمصرف کانال سیگنال.\n"
        "💳 <b>ویژه:</b> ۱۵$ ماهانه • ۳۰$ سه‌ماهه • ۵۰$ شش‌ماهه.\n"
        "🧪 فروش رسمی پس از اتمام دوره تست چندماهه فعال می‌شود؛ الان پیش‌ثبت‌نامه."
    )
    if message_id:
        edit_message(chat_id, message_id, text, mem_menu_keyboard())
    else:
        send_message(text, chat_id, mem_menu_keyboard())


def handle_mem_free(chat_id, user):
    uid = int(user.get("id", chat_id))
    rows = [[{"text": f"🏦 {name}", "url": url}] for name, url in mem.REF_LINKS.items()]
    rows.append([{"text": "✍️ ثبت UID", "callback_data": "mem_uid"}])
    rows.append([{"text": "◀️ بازگشت", "callback_data": "mem_menu"}])
    send_message(
        "💚 <b>عضویت رایگان با معرفی‌نامه</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "۱️⃣ در یکی از صرافی‌های زیر با لینک ما ثبت‌نام کن\n"
        "۲️⃣ حداقل ۵۰$ واریز کن\n"
        "۳️⃣ دکمه «✍️ ثبت UID» رو بزن و UID اکانتت رو بفرست\n"
        "۴️⃣ بعد از تأیید، لینک یک‌بارمصرف کانال برات میاد 🔗",
        chat_id, {"inline_keyboard": rows})


def handle_mem_paid(chat_id, user=None):
    wallet = mem.WALLET_ADDRESS or "(به‌زودی اعلام می‌شود)"
    rows = [
        [{"text": "۱ ماهه ۱۵$", "callback_data": "mem_plan_1m"},
         {"text": "۳ ماهه ۳۰$", "callback_data": "mem_plan_3m"},
         {"text": "۶ ماهه ۵۰$", "callback_data": "mem_plan_6m"}],
        [{"text": "✍️ ثبت TXID پرداخت", "callback_data": "mem_tx"}],
        [{"text": "◀️ بازگشت", "callback_data": "mem_menu"}],
    ]
    send_message(
        "💳 <b>عضویت ویژه</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "📅 ۱ ماهه: <b>15$</b>  •  ۳ ماهه: <b>30$</b>  •  ۶ ماهه: <b>50$</b>\n\n"
        f"🏦 آدرس ولت (USDT):\n<code>{wallet}</code>\n"
        "۱️⃣ مبلغ پلن رو واریز کن\n"
        "۲️⃣ «✍️ ثبت TXID» رو بزن و کد تراکنش رو بفرست\n"
        "۳️⃣ بعد از تأیید ادمین، دسترسی فعال می‌شه ✅\n\n"
        "🧪 فروش رسمی پس از اتمام دوره تست آغاز می‌شود؛ ثبت TXID الان = پیش‌رزرو.",
        chat_id, {"inline_keyboard": rows})
    if mem.WALLET_QR_PATH and os.path.exists(mem.WALLET_QR_PATH):
        try:
            with open(mem.WALLET_QR_PATH, "rb") as f:
                send_photo(chat_id, f.read(), "📷 QR ولت")
        except Exception:
            pass


def _handle_pending_text(message) -> bool:
    """Returns True if the text was consumed as UID/TX or VIP/Exclusive pending."""
    user = message.get("from", {})
    chat_id = str(message.get("chat", {}).get("id", ""))
    uid, uname = int(user.get("id", 0) or 0), _uname(user)
    # Check new tg_pending first, then legacy mem pending
    pending_state = _get_pending(uid) or mem.get_pending(uid)
    text = message.get("text", "").strip()
    if not pending_state or not text:
        # also check if document caption carries symbols (handled separately)
        pass
    else:
        # Consume whichever store had it
        _set_pending(uid, None)
        try: mem.set_pending(uid, None)
        except Exception: pass
        if pending_state == "await_uid":
            mem.mark_uid(uid, text)
            send_message(
                "✅ UID ثبت شد!\nکارشناس ما واریز ۵۰$ رو بررسی می‌کنه و "
                "لینک یک‌بارمصرف کانال برات ارسال می‌شه 🔗\n(معمولاً کمتر از ۲۴ ساعت)",
                chat_id, main_menu_keyboard(uid))
            if CHAT_ID_ADMIN:
                send_message(
                    f"🆕 درخواست معرفی‌نامه\n👤 @{uname or '—'} (<code>{uid}</code>)\n"
                    f"🆔 UID: <code>{text}</code>",
                    CHAT_ID_ADMIN,
                    {"inline_keyboard": [[
                        {"text": "✅ تأیید و ارسال لینک", "callback_data": f"appr_{uid}"},
                        {"text": "❌ رد", "callback_data": f"rej_{uid}"}]]})
            return True
        elif pending_state == "await_tx":
            mem.mark_tx(uid, text)
            send_message(
                "✅ TXID ثبت شد!\nپرداختت بررسی می‌شه و عضویت ویژه فعال می‌شه 💎\n"
                "🧪 این ثبت در دوره تست = پیش‌رزرو محسوب میشه.",
                chat_id, main_menu_keyboard(uid))
            if CHAT_ID_ADMIN:
                send_message(
                    f"💰 درخواست عضویت ویژه\n👤 @{uname or '—'} (<code>{uid}</code>)\n"
                    f"🧾 TXID: <code>{text}</code>\n"
                    f"فعال‌سازی: /activate {uid} MONTHS (1/3/6)",
                    CHAT_ID_ADMIN)
            return True
        elif pending_state == "await_vip_add":
            syms = _parse_symbols_input(text)
            if not syms:
                send_message("❌ فرمت نامعتبر — مثال: <code>YBU,COW,STRK</code>", chat_id)
                return True
            added, total = _apply_vip_add(syms)
            send_message(f"✅ VIP افزوده شد: <b>{added}</b> مورد — مجموع <b>{total}</b> نماد\n<code>{_e(', '.join(syms))}</code>", chat_id, main_menu_keyboard(uid))
            return True
        elif pending_state == "await_exclusive_add":
            syms = _parse_symbols_input(text)
            if not syms:
                send_message("❌ فرمت نامعتبر — مثال: <code>YBU,COW,STRK,MAGMA,ALGO</code>", chat_id)
                return True
            added, total = _apply_exclusive_add(syms)
            send_message(f"✅ Exclusive افزوده شد: <b>{added}</b> مورد — مجموع <b>{total}</b> نماد\n<code>{_e(', '.join(syms))}</code>", chat_id, main_menu_keyboard(uid))
            return True
    # Also allow direct commands without pending: "/vip_add YBU,COW" etc handled in handle_message below
    return False

def _handle_document(message) -> bool:
    """Handle .txt file uploads for VIP/Exclusive bulk add."""
    user = message.get("from", {})
    chat_id = str(message.get("chat", {}).get("id", ""))
    uid = int(user.get("id", 0) or 0)
    if not _is_admin(uid):
        return False
    doc = message.get("document") or message.get("photo")
    if not doc:
        return False
    # Try to get pending state to know target list
    pending = _get_pending(uid)
    if pending not in {"await_vip_add", "await_exclusive_add"}:
        return False
    file_id = doc.get("file_id") if isinstance(doc, dict) else None
    if not file_id or not TOKEN:
        return False
    try:
        # Get file path
        r = _TG_SESSION.get(f"https://api.telegram.org/bot{TOKEN}/getFile", params={"file_id": file_id}, timeout=15)
        if not r.ok:
            send_message("❌ دریافت فایل ناموفق", chat_id)
            return True
        file_path = r.json().get("result", {}).get("file_path", "")
        if not file_path:
            send_message("❌ مسیر فایل نامشخص", chat_id)
            return True
        dl = _TG_SESSION.get(f"https://api.telegram.org/file/bot{TOKEN}/{file_path}", timeout=15)
        text = dl.text if dl.ok else ""
        syms = _parse_symbols_input(text)
        if not syms:
            send_message("❌ فایل خالی یا فرمت نامعتبر", chat_id)
            return True
        _set_pending(uid, None)
        if pending == "await_vip_add":
            added, total = _apply_vip_add(syms)
            send_message(f"✅ VIP از فایل افزوده شد: <b>{added}</b> — مجموع <b>{total}</b>\n<code>{_e(', '.join(syms[:20]))}</code>", chat_id, main_menu_keyboard(uid))
        else:
            added, total = _apply_exclusive_add(syms)
            send_message(f"✅ Exclusive از فایل افزوده شد: <b>{added}</b> — مجموع <b>{total}</b>\n<code>{_e(', '.join(syms[:20]))}</code>", chat_id, main_menu_keyboard(uid))
        return True
    except Exception as e:
        send_message(f"❌ خطای فایل: {e}", chat_id)
        return True
    return False


# ─── بک‌تست و جزئیات استراتژی (ادمین) ───

def handle_backtest(chat_id, symbol, style="BOTH"):
    from analysis.backtest import run_full_backtest, generate_backtest_report
    style = style.upper() if style else "BOTH"
    if style not in {"SWING", "SCALP", "BOTH"}:
        style = "BOTH"
    try:
        send_message(
            f"🧪 <b>در حال بک‌تست {symbol} • {style}...</b>\n"
            "Bias تاریخی، تأیید کندل بسته، Fee و Slippage بررسی می‌شوند.",
            chat_id)
        results = run_full_backtest(symbol, days=14, style=style)
        send_message(generate_backtest_report(results), chat_id,
                     main_menu_keyboard(chat_id))
    except Exception as e:
        send_message(f"❌ خطا: {e}", chat_id, main_menu_keyboard(chat_id))


def handle_strategies(chat_id):
    """Professional results hub: per-setup stats plus drill-down buttons."""
    from database.db import get_strategy_performance
    try:
        strategies = get_strategy_performance()
        if not strategies:
            send_message("📊 هنوز سیگنال Confirmed ثبت نشده.", chat_id, main_menu_keyboard())
            return
        lines = ["📊 <b>ژورنال عملکرد ستاپ‌ها</b>", "━━━━━━━━━━━━━━━━━━"]
        rows, row = [], []
        for s in strategies:
            emoji = "🏆" if s['winrate'] >= 70 else "⭐" if s['winrate'] >= 55 else "⚠️" if s['winrate'] >= 40 else "❌"
            code = str(s.get('source') or s.get('setup_code') or '')
            lines.append(
                f"{emoji} <b>{s['strategy_fa']}</b> • <code>{_e(code)}</code>\n"
                f"├ 📈 {s['total']} Confirmed (✅{s['wins']} ❌{s['losses']})\n"
                f"├ 🎯 WR {s['winrate']:.1f}%  •  Avg {s['avg_pnl']:+.2f}%\n"
                f"└ ⭐ کیفیت میانگین {s['avg_score']}")
            if code:
                row.append({"text": f"📌 {code}", "callback_data": f"res_{code}"})
                if len(row) == 3:
                    rows.append(row); row=[]
        if row: rows.append(row)
        rows.append([{"text": "📋 آخرین Confirmها", "callback_data": "recent_results"}, {"text": "◀️ منو", "callback_data": "main_menu"}])
        # Owner 2026-12-26: append the current lanes' weekly calibration.
        try:
            from smart_money.outcome_log import weekly_summary
            lines.append(weekly_summary(days=7))
        except Exception:
            pass
        send_message("\n━━━━━━━━━━━━━━━━━━\n".join(lines), chat_id, {"inline_keyboard": rows})
    except Exception as e:
        send_message(f"❌ خطا در ژورنال نتایج: {e}", chat_id, main_menu_keyboard())


def handle_setup_results(chat_id, setup_code):
    from database.db import get_recent_signals
    code = str(setup_code).upper()
    # Filter before LIMIT in SQL. Filtering a global 80-row page made a
    # low-volume setup look empty whenever busier families filled that page.
    signals = get_recent_signals(80, source=code)
    if not signals:
        send_message(f"📌 هنوز نتیجه‌ای برای <b>{_e(code)}</b> ثبت نشده.", chat_id, main_menu_keyboard())
        return
    lines = [f"📌 <b>ژورنال { _e(code) }</b>", "━━━━━━━━━━━━━━━━━━"]
    rows, token_map = [], {}
    for i, item in enumerate(signals[:12]):
        result = {"WIN":"✅", "LOSS":"❌", "PENDING":"⏳"}.get(item.get("result"), "⏳")
        lines.append(f"{result} <code>{_e(item.get('public_code') or item.get('signal_id'))}</code> • {_e(item.get('symbol'))} • {float(item.get('pnl_pct') or 0):+.2f}%")
        # Public code is short enough for Telegram callback_data and survives
        # restart; in-memory tokens were the source of dead journal buttons.
        code_token = str(item.get("public_code") or "")
        token = f"jr_{code_token}" if code_token else f"jr{i}"
        token_map[token] = item
        rows.append([{"text": f"{result} {item.get('symbol')} • جزئیات و چارت", "callback_data": token}])
    _remember_tokens(_result_tokens, chat_id, token_map)
    rows += [[{"text":"◀️ ژورنال ستاپ‌ها","callback_data":"strategies"}], [{"text":"🏠 منو","callback_data":"main_menu"}]]
    send_message("\n".join(lines), chat_id, {"inline_keyboard": rows})


def handle_recent_signals(chat_id):
    from database.db import get_recent_signals
    try:
        signals = get_recent_signals(10)
        if not signals:
            send_message("📋 هنوز سیگنالی ثبت نشده.", chat_id, main_menu_keyboard())
            return
        lines = ["📋 <b>آخرین سیگنال‌ها</b>", "━━━━━━━━━━━━━━━━━━"]
        for s in signals:
            dir_emoji = "🟢" if s['direction'] == "LONG" else "🔴"
            res = {"WIN": "✅", "LOSS": "❌", "PENDING": "⏳"}.get(s['result'], "⏳")
            lines.append(
                f"{res} <code>{s.get('public_code') or s['signal_id']}</code>\n"
                f"🪙 {s['symbol']} | {s.get('trigger_timeframe') or s.get('trade_style','')} | {s['direction']} {dir_emoji} | 🔮 {s['strategy_fa']}\n"
                f"🎯 {s['entry']:.4f} | 🛑 {s['sl']:.4f} | {s['pnl_pct']:+.2f}%")
        send_message("\n".join(lines), chat_id, main_menu_keyboard())
    except Exception as e:
        send_message(f"❌ خطا: {e}", chat_id)


def handle_strategy_detail(chat_id, strategy):
    descriptions = {
        "LSR": ("💧 Liquidity Sweep + MSS", "جمع‌آوری نقدینگی، Displacement، تغییر ساختار و اولین Retest به OB/FVG تازه."),
        "BOS1": ("📈 BOS First Pullback", "شکست ساختار با Close و Displacement؛ فقط اولین پولبک به ناحیه مبدأ."),
        "TLR": ("📐 Trendline Break + Retest", "خط ساخته‌شده از حداقل سه Pivot، شکست معتبر و اولین پولبک."),
        "SDR": ("🏦 Supply/Demand Break", "شکست ناحیه چندواکنشی و اولین Retest به Flip Zone."),
        "IFVG": ("🔄 Breaker / IFVG", "Inverse FVG بعد از شکست ساختار."),
        "P1234": ("🧬 الگوی 1-2-3-4", "برگشت از نقطه 4 در جهت ساختار؛ مطالعه‌شده روی SOL با فیلتر ADX."),
        "TLBREAK": ("📏 Channel/Trendline Break", "شکست کانال/ترندلاین داینامیک با ورود روی بیس داخل کندل شکست، هدف اولین ناحیه مقابل."),
    }
    name, desc = descriptions.get(strategy, (strategy, ""))
    send_message(f"{name}\n━━━━━━━━━━━━━━━━━━\n{desc}", chat_id,
                 strategy_list_keyboard())


def handle_result_detail(chat_id, token):
    item = _result_tokens.get(str(chat_id), {}).get(token)
    if not item and str(token).startswith("jr_"):
        # Journal detail keeps working after Railway restart / callback-memory loss.
        try:
            from database.db import get_signal_by_public_code
            item = get_signal_by_public_code(str(token)[3:])
        except Exception:
            item = None
    if not item:
        send_message("⚠️ این ژورنال پیدا نشد؛ دوباره از نتایج بازش کن.", chat_id, main_menu_keyboard())
        return
    from analysis.models import SignalCandidate
    from bot.messages_v7 import generate_chart
    from data.fetcher import get_klines
    entry, sl = float(item.get("entry") or 0), float(item.get("sl") or 0)
    c = SignalCandidate(signal_id=str(item.get("signal_id")), symbol=str(item.get("symbol")), style=str(item.get("trade_style") or "DAYTRADE"), setup_code=str(item.get("source") or "SETUP"), setup_name=str(item.get("source") or "SETUP"), strategy_fa=str(item.get("strategy_fa") or "SETUP"), direction=str(item.get("direction") or "LONG"), score=int(item.get("score") or 0), status="CONFIRMED", entry_zone_bottom=entry, entry_zone_top=entry, planned_entry=entry, sl=sl, tp1=float(item.get("tp1") or entry), tp2=float(item.get("tp2") or entry), rr_tp1=0, rr_tp2=0, bias="BULLISH" if item.get("direction")=="LONG" else "BEARISH", trigger_timeframe=str(item.get("trigger_timeframe") or "15m"), metadata={"public_code":item.get("public_code") or item.get("signal_id")})
    try:
        frame=get_klines(c.symbol, c.trigger_timeframe, 180, closed_only=False, use_cache=False)
        chart=generate_chart(frame,c,confirmed=True) if frame is not None else None
    except Exception: chart=None
    result={"WIN":"✅ WIN","LOSS":"❌ LOSS","PENDING":"⏳ OPEN"}.get(item.get("result"),"⏳")
    caption=f"📊 <b>جزئیات ژورنال</b> • {_e(c.setup_code)}\n🪙 {_e(c.symbol)} • {_e(c.direction)} • {result}\n🎯 Entry {_e(entry)} | SL {_e(sl)}\n🏁 TP1 {_e(item.get('tp1'))} | TP2 {_e(item.get('tp2'))}\n📈 PnL {float(item.get('pnl_pct') or 0):+.2f}%\n🆔 <code>{_e(item.get('public_code') or item.get('signal_id'))}</code>"
    def _msg_url(mid):
        raw = str(CHAT_ID_EXECUTION or "")
        return f"https://t.me/c/{raw[4:]}/{int(mid)}" if raw.startswith("-100") and mid else ""
    rows = []
    # Resolve by immutable position id + event key.  Same-symbol positions are
    # allowed, so a symbol/timeframe lookup is intentionally forbidden here.
    try:
        from database.repository_v7 import get_telegram_event_message_id
        confirmed_mid = get_telegram_event_message_id(str(item.get("signal_id") or ""), "CONFIRMED") or item.get("pro_message_id")
        tp_mid = get_telegram_event_message_id(str(item.get("signal_id") or ""), "TP1") or item.get("first_tp_message_id")
    except Exception:
        confirmed_mid, tp_mid = item.get("pro_message_id"), item.get("first_tp_message_id")
    confirmed_url = _msg_url(confirmed_mid)
    tp_url = _msg_url(tp_mid)
    if confirmed_url: rows.append([{"text":"📌 چارت Confirmed اصلی", "url":confirmed_url}])
    if tp_url: rows.append([{"text":"🏁 چارت تاریخی TP1", "url":tp_url}])
    markup = {"inline_keyboard": rows} if rows else None
    if chart: send_photo(chat_id, chart, caption, markup)
    else: send_message(caption,chat_id, markup)


def handle_education(chat_id):
    text = (
        "📚 <b>آموزش اصطلاحات چارت</b>\n━━━━━━━━━━━━━━━━━━\n"
        "• <b>BOS / MSS</b>: شکست ساختار یا تغییر رفتار ساختاری.\n"
        "• <b>FVG</b>: ناکارآمدی بین کندل‌ها؛ ناحیه‌ای که ممکن است قیمت به آن برگردد.\n"
        "• <b>Supply / Demand</b>: زون عرضه یا تقاضا که واکنش معتبر قبلی دارد.\n"
        "• <b>Liquidity Sweep</b>: جمع‌کردن سقف/کف و برگشت قیمت.\n"
        "• <b>Retest</b>: بازگشت قیمت برای تست سطح شکسته‌شده.\n"
        "• <b>Displacement</b>: حرکت جهت‌دار با بدنه معتبر نسبت به ATR.\n"
        "• <b>ATR</b>: واحد نوسان واقعی همان نماد و همان تایم‌فریم.\n"
        "• <b>R:R</b>: نسبت سود بالقوه به فاصله ابطال.\n"
        "• <b>Invalidation</b>: سطحی که عبور معتبر از آن، سناریو را باطل می‌کند."
    )
    send_message(text, chat_id, main_menu_keyboard())


# ─── پردازش Callback ───

def handle_market_source_audit(chat_id):
    from database.db import get_market_source_performance
    try:
        rows = get_market_source_performance()
        lines = ["🧬 <b>حسابرسی منبع بازار</b>", "فقط Win/Loss در WR و Avg PnL حساب می‌شود.", "━━━━━━━━━━━━━━━━━━"]
        if not rows:
            lines.append("هنوز رکورد منتشرشده‌ای وجود ندارد.")
        for row in rows:
            lines.append(
                f"<b>{_e(row['bucket'])}</b>\n"
                f"├ کل {row['total']} • ✅{row['wins']} ❌{row['losses']} • ⚪ No Trade {row['no_trade']}\n"
                f"└ WR {row['winrate']:.1f}% • Avg {row['avg_pnl']:+.2f}%"
            )
        send_message("\n━━━━━━━━━━━━━━━━━━\n".join(lines), chat_id, main_menu_keyboard(chat_id))
    except Exception as exc:
        send_message(f"❌ خطا در حسابرسی بازار: {exc}", chat_id, main_menu_keyboard(chat_id))


def handle_protected_exit_audit(chat_id):
    from database.repository_v7 import protected_exit_audit
    try:
        report = protected_exit_audit(80)
        lines = ["🧾 <b>حسابرسی TP / Trailing / Stop</b>", "━━━━━━━━━━━━━━━━━━", f"LOSS ثبت‌شده: <b>{report['total_losses']}</b>", f"مشکوک به سود محافظت‌شده: <b>{report['protected_candidates']}</b>", "━━━━━━━━━━━━━━━━━━"]
        for item in report["records"]:
            if not item["suspicious"]:
                continue
            flags = []
            if item["tp1_hit"]: flags.append("TP1")
            if item["sl_moved_to_be"]: flags.append("BE")
            if item["price_protected"]: flags.append("Stop≥Entry")
            lines.append(f"⚠️ <b>{_e(item['symbol'])}</b> • {_e(item['setup'])} • {','.join(flags)}\n├ Entry {item['entry']:g} • Stop {item['stop']:g}\n├ ثبت‌شده: {item['pnl_pct']:+.2f}% / ${item['pnl_usd']:+.2f}\n└ <code>{_e(item['signal_id'])}</code>")
        if report["protected_candidates"] == 0:
            lines.append("✅ مورد مشکوک در رکوردهای LOSS فعلی پیدا نشد.")
        send_message("\n".join(lines), chat_id, main_menu_keyboard(chat_id))
    except Exception as exc:
        send_message(f"❌ خطا در حسابرسی: {exc}", chat_id, main_menu_keyboard(chat_id))


def handle_score10_window(chat_id, message_id=None):
    """Admin view of the exact Tehran score-10 publication law."""
    from analysis.publication_policy import (
        score10_window_active, score10_window_settings,
    )
    from bot.railway_control import setup_toggle_available

    cfg = score10_window_settings()
    active = score10_window_active()
    enabled = bool(cfg["enabled"])
    state = "فعال" if enabled else "خاموش"
    live = "اکنون داخل بازهٔ محدود" if active else "اکنون خارج از بازهٔ محدود"
    local = cfg["local_now"].strftime("%Y-%m-%d %H:%M")
    control = ("آماده" if setup_toggle_available()
               else "پیکربندی Railway در دسترس نیست")
    text = (
        "🌙 <b>کنترل قانون امتیاز ۱۰</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"وضعیت تنظیم: <b>{state}</b>\n"
        f"وضعیت لحظه‌ای: <b>{live}</b>\n"
        f"ساعت محلی: <b>{_e(local)} • {_e(cfg['timezone'])}</b>\n"
        f"بازه: <b>{int(cfg['start_hour']):02d}:00 شامل</b> تا "
        f"<b>{int(cfg['end_hour']):02d}:00 غیرشامل</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "• در این بازه فقط امتیاز ۱۰ می‌تواند ستاپ/هشدار/تأیید یا Spot جدید منتشر کند.\n"
        "• امتیاز ۸ یا ۹ خصوصی می‌ماند و صرفاً با رسیدن ساعت ۱۲ آزاد نمی‌شود؛ "
        "فقط ارتقای واقعی به ۱۰ مجازش می‌کند.\n"
        "• TP، استاپ، تریل و نتیجهٔ پوزیشنِ قبلاً منتشرشده در تمام ساعات عبور می‌کند.\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"کنترل Railway: <b>{control}</b>\n"
        "دکمهٔ فعال‌سازی هر چهار مقدار canonical را اتمیک روی "
        "Asia/Tehran، 22 و 12 می‌گذارد؛ Railway سپس سرویس را restart می‌کند."
    )
    keyboard = {"inline_keyboard": [
        [{"text": "🟢 فعال: تهران ۲۲←۱۲", "callback_data": "score10_on"},
         {"text": "🔴 خاموش", "callback_data": "score10_off"}],
        [{"text": "◀️ مدیریت ستاپ‌ها", "callback_data": "setup_manage"}],
        [{"text": "🏠 منوی اصلی", "callback_data": "main_menu"}],
    ]}
    if message_id:
        edit_message(chat_id, message_id, text, keyboard)
    else:
        send_message(text, chat_id, keyboard)


def handle_score10_toggle(chat_id, enabled: bool, message_id=None):
    """Admin mutation through Railway; no local/env illusion before restart."""
    from bot.railway_control import set_env_values, setup_toggle_available

    if not setup_toggle_available():
        send_message("❌ کنترل Railway در ربات پیکربندی نشده؛ هیچ تغییری انجام نشد.",
                     chat_id)
        return False
    values = {"VIVA_SCORE10_WINDOW_ENABLED": "true" if enabled else "false"}
    if enabled:
        values.update({
            "VIVA_SCORE10_WINDOW_TZ": "Asia/Tehran",
            "VIVA_SCORE10_WINDOW_START_HOUR": "22",
            "VIVA_SCORE10_WINDOW_END_HOUR": "12",
        })
    ok = set_env_values(values)
    if ok:
        send_message(
            "✅ قانون امتیاز ۱۰ در Railway ذخیره شد؛ سرویس با مقدار جدید restart می‌شود.",
            chat_id)
    else:
        send_message("❌ تغییر Railway انجام نشد؛ وضعیت قبلی حفظ شد.", chat_id)
    return bool(ok)


def handle_setup_management(chat_id, message_id=None):
    # Viva 09-19: the management panel covers ALL FIVE setups — stats per
    # setup from the journal, switches only where an env gate exists
    # (TLBREAK & TECHCLASSIC); the core cycle setups stay always-on.
    from database.repository_v7 import setup_performance
    def _on(env):
        return os.getenv(env, "true").lower() in {"1", "true", "yes", "on"}
    rows_def = [
        ("VIVA-TLBREAK", "TLBREAK", "VIVA_TLBREAK_ENABLED", "setup_vtl_on", "setup_vtl_off"),
        ("ALBROX", "ALBROX", None, None, None),
        ("TECHCLASSIC", "TECHCLASSIC", "TECHCLASSIC_ENABLED", "setup_tc_on", "setup_tc_off"),
        ("PINWALL", "PINVAL", None, None, None),
        ("PINWALL-Q", "PINWALLQ", None, None, None),
    ]
    lines = ["⚙️ <b>مدیریت ستاپ‌ها</b>", "━━━━━━━━━━━━━━━━━━"]
    for label, code, env, _on_cb, _off_cb in rows_def:
        if env:
            enabled = _on(env)
            dot, state = ("🟢", "فعال") if enabled else ("🔴", "خاموش")
        else:
            dot, state = ("🟢", "فعال · چرخهٔ اصلی")
        perf = setup_performance(code)
        lines.append(f"📐 <b>{label}</b>: {dot} <b>{state}</b>")
        lines.append(
            f"📊 {perf['total']} مورد • ✅{perf['wins']} ❌{perf['losses']} • WR {perf['winrate']:.1f}%"
            f" | 💰 {perf['pnl_pct']:+.2f}% / ${perf['pnl_usd']:+.2f}")
        if perf["wins"] or perf["losses"]:
            lines.append(
                f"├ میانگین برد {perf['avg_win']:+.2f}% • میانگین باخت {perf['avg_loss']:+.2f}%")
    lines.append("━━━━━━━━━━━━━━━━━━")
    lines.append("سوئیچ فقط برای ستاپ‌های دارای گیت env؛ بقیه همیشه در چرخهٔ اسکن فعال‌اند. تغییر در Railway ذخیره و سرویس restart می‌شود.")
    keyboard = {"inline_keyboard": [
        [{"text": "🟢 روشن کن TLBREAK", "callback_data": "setup_vtl_on"},
         {"text": "🔴 خاموش کن TLBREAK", "callback_data": "setup_vtl_off"}],
        [{"text": "🟢 روشن کن TECHCLASSIC", "callback_data": "setup_tc_on"},
         {"text": "🔴 خاموش کن TECHCLASSIC", "callback_data": "setup_tc_off"}],
        [{"text": "📊 TLBREAK", "callback_data": "res_TLBREAK"},
         {"text": "📊 ALBROX", "callback_data": "res_ALBROX"}],
        [{"text": "📊 TECHCLASSIC", "callback_data": "res_TECHCLASSIC"},
         {"text": "📊 PINWALL", "callback_data": "res_PINVAL"}],
        [{"text": "📊 PINWALL-Q", "callback_data": "res_PINWALLQ"}],
        [{"text": "🌙 قانون امتیاز ۱۰ (تهران)", "callback_data": "score10_manage"}],
        [{"text": "◀️ بازگشت", "callback_data": "main_menu"}],
    ]}
    if message_id: edit_message(chat_id, message_id, "\n".join(lines), keyboard)
    else: send_message("\n".join(lines), chat_id, keyboard)


def handle_setup_toggle(chat_id, message_id, enabled, env_key="VIVA_TLBREAK_ENABLED"):
    from bot.railway_control import set_env_flag, setup_toggle_available
    if not setup_toggle_available():
        send_message("❌ کنترل Railway در ربات هنوز پیکربندی نشده.",chat_id)
        return
    ok=set_env_flag(env_key,enabled)
    if ok:
        send_message("✅ تنظیم ذخیره شد؛ Railway سرویس را با وضعیت جدید restart می‌کند.",chat_id)
    else:
        send_message("❌ تغییر تنظیم Railway انجام نشد.",chat_id)
    handle_setup_management(chat_id,message_id)


def handle_sm_direction_flip(trade_id, callback_id):
    """«تغییر جهت» button on the smart-money entry card (admin only). Records
    a flip REQUEST; the sm-runtime applies it in place on its next cycle
    (mirrors the ladder's SL/TP around the weighted entry) — silent in-channel.
    """
    try:
        from smart_money.store import SqlRadarStore
        store = SqlRadarStore()
        tid = str(trade_id or "").strip()
        trade = store.get_aggregate_trade(tid) if tid else None
        if not trade:
            answer_callback(callback_id, "معامله پیدا نشد ❌")
            return
        status = str(trade.get("status") or "").upper()
        if status not in {"OPEN", "EXITED_WAITING_COHORT_FLAT"}:
            answer_callback(callback_id, "این معامله بسته شده ⛔")
            return
        cur = str(trade.get("direction") or "").upper()
        new_dir = "SHORT" if cur == "LONG" else "LONG"
        ladder = dict(trade.get("ladder") or {})
        ladder["flip_requested_ts_ms"] = int(time.time() * 1000)
        ladder["flip_requested_direction"] = new_dir
        real_id = str(trade.get("trade_id") or tid)
        ok = store.update_aggregate_trade(real_id, ladder=ladder)
        label = "شورت" if new_dir == "SHORT" else "لانگ"
        if ok:
            answer_callback(
                callback_id,
                f"✅ جهت معامله به {label} تغییر می‌کند (بی‌صدا اعمال می‌شود)")
        else:
            answer_callback(callback_id, "خطا در ثبت درخواست ❌")
    except Exception:
        answer_callback(callback_id, "خطا در ثبت درخواست ❌")


def handle_callback(callback_query):
    data = callback_query.get("data", "")
    chat_id = str(callback_query["message"]["chat"]["id"])
    message_id = callback_query["message"]["message_id"]
    callback_id = callback_query["id"]
    user = callback_query.get("from", {})
    uid = int(user.get("id", 0) or 0)
    uname = _uname(user)

    answer_callback(callback_id)

    if data.startswith("sm_flip:"):
        if _is_admin(uid):
            handle_sm_direction_flip(data[8:], callback_id)
        else:
            answer_callback(callback_id, "فقط ادمین 🔒")
    elif data == "main_menu":
        edit_message(chat_id, message_id,
                     "🏠 <b>منوی اصلی</b> — یکی رو انتخاب کن:",
                     main_menu_keyboard(uid))
    elif data == "vsm_menu":
        handle_lane_menu(chat_id, "VSM", edit_mid=message_id)
    elif data == "vsms_menu":
        handle_lane_menu(chat_id, "VSMS", edit_mid=message_id)
    elif data == "vsm_open":
        _handle_lane_open(chat_id, "VSM")
    elif data == "vsms_open":
        _handle_lane_open(chat_id, "VSMS")
    elif data == "vsm_stats":
        _handle_lane_stats(chat_id, "VSM")
    elif data == "vsms_stats":
        _handle_lane_stats(chat_id, "VSMS")
    elif data == "stats":
        handle_stats(chat_id, uid)
    elif data == "strategies":
        handle_strategies(chat_id)
    elif data == "setup_manage":
        if _is_admin(uid): handle_setup_management(chat_id, message_id)
        else: answer_callback(callback_id, "فقط ادمین")
    elif data == "score10_manage":
        if _is_admin(uid): handle_score10_window(chat_id, message_id)
        else: answer_callback(callback_id, "فقط ادمین")
    elif data == "score10_on":
        if _is_admin(uid): handle_score10_toggle(chat_id, True, message_id)
        else: answer_callback(callback_id, "فقط ادمین")
    elif data == "score10_off":
        if _is_admin(uid): handle_score10_toggle(chat_id, False, message_id)
        else: answer_callback(callback_id, "فقط ادمین")
    elif data == "setup_vtl_on":
        if _is_admin(uid): handle_setup_toggle(chat_id, message_id, True)
        else: answer_callback(callback_id, "فقط ادمین")
    elif data == "setup_vtl_off":
        if _is_admin(uid): handle_setup_toggle(chat_id, message_id, False)
        else: answer_callback(callback_id, "فقط ادمین")
    elif data == "setup_tc_on":
        if _is_admin(uid): handle_setup_toggle(chat_id, message_id, True, "TECHCLASSIC_ENABLED")
        else: answer_callback(callback_id, "فقط ادمین")
    elif data == "setup_tc_off":
        if _is_admin(uid): handle_setup_toggle(chat_id, message_id, False, "TECHCLASSIC_ENABLED")
        else: answer_callback(callback_id, "فقط ادمین")
    elif data == "eco_toggle":
        if _is_admin(uid): handle_eco_toggle(chat_id, message_id, uid)
        else: answer_callback(callback_id, "فقط ادمین")
    elif data == "old_setup":
        if _is_admin(uid): handle_old_setup(chat_id, message_id)
        else: answer_callback(callback_id, "فقط ادمین")
    elif data == "vip_list":
        if _is_admin(uid): handle_vip_list(chat_id, message_id)
        else: answer_callback(callback_id, "فقط ادمین")
    elif data == "vip_add":
        if _is_admin(uid): handle_vip_add_prompt(chat_id, uid)
        else: answer_callback(callback_id, "فقط ادمین")
    elif data == "vip_remove":
        if _is_admin(uid): handle_vip_remove_prompt(chat_id, uid)
        else: answer_callback(callback_id, "فقط ادمین")
    elif data == "exclusive_list":
        if _is_admin(uid): handle_exclusive_list(chat_id, message_id)
        else: answer_callback(callback_id, "فقط ادمین")
    elif data == "exclusive_add":
        if _is_admin(uid): handle_exclusive_add_prompt(chat_id, uid)
        else: answer_callback(callback_id, "فقط ادمین")
    elif data == "exclusive_remove":
        if _is_admin(uid): handle_exclusive_remove_prompt(chat_id, uid)
        else: answer_callback(callback_id, "فقط ادمین")
    elif data.startswith("vip_rm_"):
        if _is_admin(uid):
            sym = data[7:]
            _apply_vip_remove([sym])
            send_message(f"✅ VIP حذف شد: <code>{_e(sym)}</code>", chat_id, main_menu_keyboard(uid))
        else: answer_callback(callback_id, "فقط ادمین")
    elif data.startswith("exc_rm_"):
        if _is_admin(uid):
            sym = data[7:]
            _apply_exclusive_remove([sym])
            send_message(f"✅ Exclusive حذف شد: <code>{_e(sym)}</code>", chat_id, main_menu_keyboard(uid))
        else: answer_callback(callback_id, "فقط ادمین")
    elif data == "education":
        handle_education(chat_id)
    elif data == "laws":
        handle_laws(chat_id, uid)
    elif data == "lanes_perf":
        handle_lanes_perf(chat_id, uid)
    elif data == "recent_results":
        handle_recent_signals(chat_id)
    elif data.startswith("res_"):
        handle_setup_results(chat_id, data[4:])
    elif data.startswith("jr"):
        handle_result_detail(chat_id, data)
    elif data == "signals":
        if _is_admin(uid):
            handle_recent_signals(chat_id)
        else:
            answer_callback(callback_id, "این بخش فقط برای ادمینه 🔒")
    elif data == "status":
        handle_status(chat_id, uid)
    elif data == "protected_audit":
        if _is_admin(uid): handle_protected_exit_audit(chat_id)
        else: answer_callback(callback_id, "این بخش فقط برای ادمینه 🔒")
    elif data == "market_audit":
        if _is_admin(uid): handle_market_source_audit(chat_id)
        else: answer_callback(callback_id, "این بخش فقط برای ادمینه 🔒")
    elif data == "purge_alerts":
        if _is_admin(uid):
            from bot.messages_v7 import purge_resolved_alert_posts
            count = purge_resolved_alert_posts()
            send_message(f"🧹 {count} پیام حل‌شده از کانال هشدار پاک شد.", chat_id, main_menu_keyboard(uid))
        else:
            answer_callback(callback_id, "این بخش فقط برای ادمینه 🔒")
    elif data == "help":
        handle_help(chat_id, uid)
    # تحلیل فوری
    elif data == "ia_menu":
        handle_ia_menu(chat_id, message_id)
    elif data == "ia_crypto":
        edit_message(chat_id, message_id,
                     "🪙 <b>کریپتو</b> — نماد رو انتخاب کن:",
                     _symbol_grid(CRYPTO_SYMBOLS, "an_"))
    elif data == "ia_forex":
        edit_message(chat_id, message_id,
                     "💱 <b>فارکس</b> — جفت‌ارز رو انتخاب کن:",
                     _symbol_grid(FOREX_SYMBOLS, "fx_", per_row=3))
    elif data == "ia_cmdty":
        edit_message(chat_id, message_id,
                     "🥇 <b>کامادیتی</b> — دارایی رو انتخاب کن:",
                     _symbol_grid(CMDTY_SYMBOLS, "cm_", per_row=2, names=CMDTY_NAMES))
    elif data == "ia_stocks":
        edit_message(chat_id, message_id,
                     "📈 <b>استاکس</b> — سهم رو انتخاب کن:",
                     _symbol_grid(STOCK_SYMBOLS, "st_", per_row=4))
    elif data.startswith("an_"):
        handle_instant_analysis(chat_id, data[3:], user)
    elif data.startswith(("fx_", "cm_", "st_")):
        label = {"fx_": "💱", "cm_": "🥇", "st_": "📈"}[data[:3]]
        handle_unsupported_market(chat_id, data[3:], label)
    # ستاپ‌های فعال
    elif data == "setups":
        handle_setups(chat_id, message_id)
    elif data.startswith("su_"):
        answer_callback(callback_id)
        handle_setup_detail(chat_id, data)
    # عضویت
    elif data == "mem_menu":
        handle_membership(chat_id, user, message_id)
    elif data == "mem_free":
        handle_mem_free(chat_id, user)
    elif data == "mem_paid" or data.startswith("mem_plan_"):
        handle_mem_paid(chat_id, user)
    elif data == "mem_uid":
        mem.set_pending(uid, "await_uid")
        send_message("✍️ UID اکانت صرافیت رو همینجا بفرست (فقط عدد/کد):", chat_id)
    elif data == "mem_tx":
        mem.set_pending(uid, "await_tx")
        send_message("✍️ TXID تراکنش رو همینجا بفرست:", chat_id)
    elif data == "mem_status":
        answer_callback(callback_id, mem.plan_status_fa(uid, uname))
    # تأیید ادمین برای معرفی‌نامه
    elif data.startswith("appr_") and _is_admin(uid):
        target = int(data[5:])
        mem.approve_referral(target)
        invite = mem.CHANNEL_INVITE_URL or "(لینک کانال در ENV تنظیم نشده)"
        send_message(
            f"🎉 تبریک! عضویتت تأیید شد 💚\n🔗 لینک یک‌بارمصرف کانال:\n{invite}",
            str(target))
        edit_message(chat_id, message_id, "✅ تأیید شد و لینک ارسال گردید.")
    elif data.startswith("rej_") and _is_admin(uid):
        send_message("❌ متأسفانه درخواستت تأیید نشد؛ با پشتیبانی در تماس باش.",
                     data[4:])
        edit_message(chat_id, message_id, "❌ رد شد.")
    # فقط ادمین
    elif data in {"backtest_menu", "refresh"} or data.startswith(("bt_", "strat_")):
        if not _is_admin(uid):
            answer_callback(callback_id, "این بخش فقط برای ادمینه 🔒")
            return
        if data == "backtest_menu":
            edit_message(chat_id, message_id, "🧪 نماد را انتخاب کن:",
                         backtest_symbols_keyboard())
        elif data == "refresh":
            edit_message(chat_id, message_id, "🔄 بروزرسانی شد!",
                         main_menu_keyboard(uid))
        elif data.startswith("bt_"):
            handle_backtest(chat_id, data[3:])
        else:
            handle_strategy_detail(chat_id, data[6:])


# ─── پردازش پیام متنی ───

def handle_message(message):
    text = (message.get("text") or "").strip() if isinstance(message.get("text"), str) else ""
    chat_id = str(message.get("chat", {}).get("id", ""))
    user = message.get("from", {})
    uid = int(user.get("id", 0) or 0)

    # Document/file upload (before text quick handlers)
    if message.get("document"):
        if _handle_document(message):
            return

    if not text.startswith("/"):
        from bot.messages_v7 import purge_resolved_alert_posts
        quick = {
            "🔎 تحلیل فوری": lambda: handle_ia_menu(chat_id),
            "📡 ستاپ‌های فعال": lambda: handle_setups(chat_id),
            "🕘 موارد اخیر": lambda: handle_recent_signals(chat_id),
            "📊 نتایج ستاپ‌ها": lambda: handle_strategies(chat_id),
            "📜 قوانین ستاپ‌ها": lambda: handle_laws(chat_id, uid),
            "📈 عملکرد لاین‌ها": lambda: handle_lanes_perf(chat_id, uid),
            "⚡ VSM فیوچرز": lambda: handle_lane_menu(chat_id, "VSM"),
            "💎 VSMS اسپات": lambda: handle_lane_menu(chat_id, "VSMS"),
            "🩺 وضعیت سامانه": lambda: handle_status(chat_id, uid),
            "📚 مسیر یادگیری": lambda: handle_education(chat_id),
            "💎 حساب و دسترسی": lambda: handle_membership(chat_id, user),
            "🚪 ورود به کانال": lambda: send_message(mem.CHANNEL_INVITE_URL or "لینک کانال تنظیم نشده.", chat_id),
            "🛡 اصول ایمنی": lambda: handle_help(chat_id, uid),
            "🪪 شناسه من": lambda: send_message(f"🪪 شناسه Telegram شما: <code>{uid}</code>", chat_id),
            "🔄 بروزرسانی ربات": lambda: handle_start(chat_id, user),
            "🧪 گزارش آزمون": lambda: handle_backtest(chat_id, "BTCUSDT") if _is_admin(uid) else None,
            "🧾 حسابرسی نتایج": lambda: handle_protected_exit_audit(chat_id) if _is_admin(uid) else None,
            "🧬 حسابرسی منبع بازار": lambda: handle_market_source_audit(chat_id) if _is_admin(uid) else None,
            "🧹 پاکسازی هشدارها": lambda: send_message(f"🧹 {purge_resolved_alert_posts()} پیام پاک شد.", chat_id) if _is_admin(uid) else None,
        }
        if text in quick:
            quick[text]()
            return
        if _handle_pending_text(message):
            return
        return

    cmd = text.split()[0].lower().split("@")[0]
    args = text.split()[1:] if len(text.split()) > 1 else []

    if cmd == "/start":
        handle_start(chat_id, user)
    elif cmd == "/help":
        handle_help(chat_id, uid)
    elif cmd == "/analysis":
        handle_ia_menu(chat_id)
    elif cmd == "/setups":
        handle_setups(chat_id)
    elif cmd in {"/membership", "/sub", "/subscribe"}:
        handle_membership(chat_id, user)
    elif cmd in {"/stats", "/results"}:
        handle_strategies(chat_id)
    elif cmd == "/recent":
        handle_recent_signals(chat_id)
    elif cmd == "/guide":
        handle_education(chat_id)
    elif cmd == "/laws":
        handle_laws(chat_id, uid)
    elif cmd == "/perf":
        handle_lanes_perf(chat_id, uid)
    elif cmd == "/join":
        send_message(mem.CHANNEL_INVITE_URL or "لینک کانال تنظیم نشده.", chat_id)
    elif cmd == "/account":
        handle_membership(chat_id, user)
    elif cmd in {"/id", "/refresh"}:
        if cmd == "/refresh":
            handle_start(chat_id, user)
        else:
            send_message(f"🪪 شناسه Telegram شما: <code>{uid}</code>", chat_id)
    elif cmd == "/status":
        handle_status(chat_id, uid)
    elif cmd == "/scorewindow" and _is_admin(uid):
        action = str(args[0] if args else "status").strip().lower()
        if action in {"on", "enable", "1"}:
            handle_score10_toggle(chat_id, True)
        elif action in {"off", "disable", "0"}:
            handle_score10_toggle(chat_id, False)
        else:
            handle_score10_window(chat_id)
    elif cmd == "/audit" and _is_admin(uid):
        handle_protected_exit_audit(chat_id)
    elif cmd == "/market_audit" and _is_admin(uid):
        handle_market_source_audit(chat_id)
    elif cmd == "/backtest" and _is_admin(uid):
        symbol = args[0].upper() if args else "BTCUSDT"
        if not symbol.endswith("USDT"):
            symbol += "USDT"
        style = args[1].upper() if len(args) > 1 else "BOTH"
        handle_backtest(chat_id, symbol, style)
    elif cmd == "/signals" and _is_admin(uid):
        handle_recent_signals(chat_id)
    elif cmd == "/approve" and _is_admin(uid) and args:
        target = int(args[0])
        mem.approve_referral(target)
        invite = mem.CHANNEL_INVITE_URL or "(لینک تنظیم نشده)"
        send_message(f"🎉 عضویتت تأیید شد 💚\n🔗 لینک کانال:\n{invite}", str(target))
        send_message(f"✅ کاربر {target} تأیید شد.", chat_id)
    elif cmd == "/activate" and _is_admin(uid) and len(args) >= 2:
        target, months = int(args[0]), int(args[1])
        mem.activate_plan(target, months)
        send_message(f"💎 عضویت ویژه‌ت ({months} ماهه) فعال شد!", str(target))
        send_message(f"✅ پلن {months} ماهه برای {target} فعال شد.", chat_id)
    elif cmd == "/eco" and _is_admin(uid):
        if args and args[0].lower() in {"on","1","enable"}:
            from smart_money.eco import set_eco_mode
            from database.bot_kv import set_json
            set_eco_mode(True, set_json, updated_by=uid)
            send_message("🌙 Eco روشن شد (۳m→۱h)", chat_id)
        elif args and args[0].lower() in {"off","0","disable"}:
            from smart_money.eco import set_eco_mode
            from database.bot_kv import set_json
            set_eco_mode(False, set_json, updated_by=uid)
            send_message("☀️ Eco خاموش شد", chat_id)
        else:
            handle_eco_status(chat_id, None, uid)
    elif cmd == "/vip_list" and _is_admin(uid):
        handle_vip_list(chat_id)
    elif cmd == "/vip_add" and _is_admin(uid):
        if args:
            syms = _parse_symbols_input(" ".join(args))
            added, total = _apply_vip_add(syms)
            send_message(f"✅ VIP افزوده شد: {added} → مجموع {total}", chat_id)
        else:
            handle_vip_add_prompt(chat_id, uid)
    elif cmd == "/vip_remove" and _is_admin(uid) and args:
        syms = _parse_symbols_input(" ".join(args))
        removed, total = _apply_vip_remove(syms)
        send_message(f"✅ VIP حذف شد: {removed} → مجموع {total}", chat_id)
    elif cmd == "/exclusive_list" and _is_admin(uid):
        handle_exclusive_list(chat_id)
    elif cmd == "/exclusive_add" and _is_admin(uid):
        if args:
            syms = _parse_symbols_input(" ".join(args))
            added, total = _apply_exclusive_add(syms)
            send_message(f"✅ Exclusive افزوده شد: {added} → مجموع {total}", chat_id)
        else:
            handle_exclusive_add_prompt(chat_id, uid)
    elif cmd == "/exclusive_remove" and _is_admin(uid) and args:
        syms = _parse_symbols_input(" ".join(args))
        removed, total = _apply_exclusive_remove(syms)
        send_message(f"✅ Exclusive حذف/بلاک شد: {removed} → مجموع {total}", chat_id)
    elif cmd == "/users" and _is_admin(uid):
        send_message(f"👥 کاربران ثبت‌شده: <b>{mem.count_users()}</b>", chat_id)


def register_bot_menu():
    """Telegram bottom-left Menu command catalog; avoids a permanent keyboard."""
    commands = [
        {"command": "start", "description": "منوی اصلی"},
        {"command": "analysis", "description": "تحلیل فوری دارایی"},
        {"command": "setups", "description": "ستاپ‌ها و پوزیشن‌های باز"},
        {"command": "recent", "description": "موارد اخیر"},
        {"command": "results", "description": "ژورنال و نتایج لاین‌ها"},
        {"command": "status", "description": "وضعیت سامانه و لاین‌ها"},
        {"command": "laws", "description": "قوانین ستاپ‌های VSM و اسپات"},
        {"command": "perf", "description": "عملکرد هفتگی لاین‌ها"},
        {"command": "guide", "description": "مسیر یادگیری و اصطلاحات"},
        {"command": "join", "description": "ورود به کانال"},
        {"command": "account", "description": "حساب و دسترسی"},
        {"command": "id", "description": "شناسه Telegram من"},
        {"command": "refresh", "description": "بروزرسانی منو"},
    ]
    api_call("setMyCommands", {"commands": commands})
    api_call("setChatMenuButton", {"menu_button": {"type": "commands"}})


# ─── Listener ───

def get_updates(offset=None):
    if not TOKEN:
        return []
    url = f"https://api.telegram.org/bot{TOKEN}/getUpdates"
    # Proper long polling: the old 5s timeout plus a 1s sleep generated about
    # 14,400 empty HTTPS requests/day.  A 25s server wait preserves near-live
    # commands while cutting idle Telegram/Railway network churn by ~75%.
    params = {"timeout": 25, "allowed_updates": ["message", "callback_query"]}
    if offset:
        params["offset"] = offset
    try:
        r = _TG_SESSION.get(url, params=params, timeout=35)
        if r.ok:
            return r.json().get("result", [])
    except Exception as e:
        print(f"Get updates error: {e}")
    # None (not []) marks a TRANSPORT failure so the listener can back
    # off instead of spinning; a clean long-poll timeout returns [].
    return None


def command_listener():
    print("🤖 Telegram bot started - listening for commands")
    try:
        mem.ensure_schema()
    except Exception as e:
        print(f"membership schema init: {e}")
    offset = None
    _backoff = 0.2
    while True:
        try:
            updates = get_updates(offset)
            if updates is None:
                time.sleep(_backoff)
                _backoff = min(max(_backoff * 2.0, 1.0), 60.0)
                continue
            for update in updates:
                offset = update["update_id"] + 1
                if "callback_query" in update:
                    handle_callback(update["callback_query"])
                elif "message" in update:
                    handle_message(update["message"])
            _backoff = 0.2  # healthy again: reset the error backoff
            time.sleep(0.2)
        except Exception as e:
            # Owner 2026-12-26 Railway audit: exponential backoff (cap 60s)
            # so an unreachable Telegram API cannot spin this loop forever.
            print(f"Listener error: {e}")
            time.sleep(_backoff)
            _backoff = min(max(_backoff * 2.0, 1.0), 60.0)


def start_command_listener():
    """Start exactly one Telegram long-poll worker per process.

    The supervised scanner can retry startup.  Without this guard, every retry
    created another getUpdates consumer that survived the failed scanner call.
    """
    global _COMMAND_LISTENER_THREAD
    with _COMMAND_LISTENER_LOCK:
        if _COMMAND_LISTENER_THREAD is not None and _COMMAND_LISTENER_THREAD.is_alive():
            return _COMMAND_LISTENER_THREAD
        register_bot_menu()
        _COMMAND_LISTENER_THREAD = threading.Thread(
            target=command_listener,
            name="viva-telegram-command-listener",
            daemon=True,
        )
        _COMMAND_LISTENER_THREAD.start()
        return _COMMAND_LISTENER_THREAD
