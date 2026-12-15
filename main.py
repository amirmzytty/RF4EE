#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DARK Airdrop - Telegram bot + Mini App backend (single file)
Stack : Python 3.11+ | aiogram 3 | aiohttp | SQLite (stdlib)
Deploy: Render Web Service  ->  Build: pip install -r requirements.txt
                              ->  Start: python main.py
"""

import asyncio
import hashlib
import hmac
import html
import io
import json
import logging
import os
import random
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl

from aiohttp import ClientSession, ClientTimeout, web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("dark-airdrop")

# =============================== CONFIG ===============================
# بهتر است این مقادیر را در Render -> Environment تنظیم کنید.
BOT_TOKEN = os.getenv("BOT_TOKEN", "9036476594:AAFI4JhlrjWXy3N5UADWb201ZCRvT0ZEojE").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "8248647747"))
SELF_URL = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")  # Render sets this automatically
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip().rstrip("/") or SELF_URL
# روی Render برای ماندگاری دیتا از Persistent Disk استفاده کنید، مثلا: /var/data/dark_airdrop.db
DB_PATH = os.getenv("DB_PATH", "dark_airdrop.db")
PORT = int(os.getenv("PORT", "10000"))

CYCLE_SECONDS = 24 * 3600          # هر چرخه ماینر = 24 ساعت
BACKUP_INTERVAL = 12 * 3600        # بکاپ خودکار هر 12 ساعت
PING_INTERVAL = 5 * 60             # سیگنال زنده نگه داشتن سرویس روی Render هر 5 دقیقه
DAILY_REWARDS = [5, 8, 15, 20, 30, 40, 50]
DEFAULT_SETTINGS = {
    "ref_reward_dark": "50",
    "ref_reward_gh": "1",
    "min_withdraw": "1000",
    "maintenance": "0",
}
TABLES = ["users", "settings", "channels", "tasks", "task_done", "withdrawals", "activity", "gift_codes", "gift_redeems"]
WALLET_TASK_GH = 10  # پاداش تسک ثبت ولت (GH)
# اهداف زیرمجموعه‌گیری: (تعداد زیرمجموعه تأییدشده، پاداش GH)
REF_MILESTONES = [(3, 5), (5, 10), (10, 20), (20, 30), (50, 100), (500, 1000)]

# ---------- باکس‌های شانسی ----------
# هر باکس ۵۰ آیتم دارد. (مقدار GH, تعداد) ؛ مقدار 0 یعنی پوچ
BOXES = {
    "free": {
        "name": "Free Box",
        "cost": 0,  # رایگان، هر ۲۴ ساعت
        "items": [(0, 45), (200, 1), (500, 1), (300, 1), (800, 1), (1000, 1)],
    },
    "silver": {
        "name": "Silver Box",
        "cost": 100,  # DARK
        "items": [(0, 30), (50, 20)],
    },
    "gold": {
        "name": "Gold Box",
        "cost": 500,  # DARK
        "items": [(0, 20), (100, 10), (60, 10), (150, 5), (200, 3), (500, 2)],
    },
}
BOX_POOLS = {}
for _key, _box in BOXES.items():
    _pool = []
    for _value, _count in _box["items"]:
        _pool += [_value] * _count
    assert len(_pool) == 50, f"{_key} box must have 50 items"
    BOX_POOLS[_key] = _pool
BOX_FREE_COOLDOWN = 24 * 3600
REEL_LEN = 40   # تعداد کارت‌های انیمیشن
REEL_WIN = 32   # موقعیت برنده روی نوار انیمیشن
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BOT_USERNAME = ""

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
storage = MemoryStorage()
dp = Dispatcher(storage=storage)
router = Router()
admin_router = Router()
admin_router.message.filter(F.from_user.id == ADMIN_ID)
admin_router.callback_query.filter(F.from_user.id == ADMIN_ID)


# =============================== TEXTS ===============================
TXT = {
    "choose_lang": {
        "en": "🌐 <b>Choose your language</b>",
        "fa": "🌐 <b>زبان ربات را انتخاب کنید</b>",
    },
    "join_title": {
        "en": "📢 <b>Step 1 · Join required channels</b>\n\nJoin every channel below, then tap <b>I joined – Check</b>.",
        "fa": "📢 <b>مرحله ۱ · عضویت در کانال‌ها</b>\n\nدر همه کانال‌های زیر عضو شوید، سپس دکمه «عضو شدم – بررسی کن» را بزنید.",
    },
    "check_btn": {"en": "✅ I joined – Check", "fa": "✅ عضو شدم – بررسی کن"},
    "not_joined": {
        "en": "❌ You have not joined all channels yet.\nMissing: {missing}",
        "fa": "❌ هنوز در همه کانال‌ها عضو نشده‌اید.\nکانال‌های باقی‌مانده: {missing}",
    },
    "joined_ok": {"en": "✅ Membership confirmed!", "fa": "✅ عضویت شما تأیید شد!"},
    "captcha": {
        "en": "🧩 <b>Step 2 · Human verification</b>\n\nSolve this quick puzzle to continue:\n\n<b>{q}</b>",
        "fa": "🧩 <b>مرحله ۲ · تأیید هویت</b>\n\nبرای ادامه این معمای کوتاه را حل کنید:\n\n<b>{q}</b>",
    },
    "captcha_wrong": {
        "en": "❌ Wrong answer! A new puzzle was generated.",
        "fa": "❌ پاسخ اشتباه بود! معمای جدیدی ساخته شد.",
    },
    "verified": {
        "en": "🎉 <b>Verification complete!</b>\n\n",
        "fa": "🎉 <b>تأیید هویت کامل شد!</b>\n\n",
    },
    "menu": {
        "en": "💎 <b>DARK Airdrop</b>\n\n⛏ Mine DARK tokens 24/7\n👥 Invite friends & earn rewards\n✅ Complete tasks & daily check-in\n💰 Withdraw your DARK balance\n\n<i>Tap the button below to launch the mini app.</i>",
        "fa": "💎 <b>ایردراپ دارک</b>\n\n⛏ ماینینگ توکن دارک\n👥 دعوت دوستان و کسب پاداش\n✅ انجام تسک‌ها و حضور روزانه\n💰 برداشت موجودی توکن دارک\n\n<i>برای ورود به مینی اپ دکمه زیر را بزنید.</i>",
    },
    "open_app": {"en": "✨ Open Mini App", "fa": "✨ ورود به مینی اپ"},
    "change_lang": {"en": "🌐 Language / زبان", "fa": "🌐 Language / زبان"},
    "maintenance": {
        "en": "🛠 The bot is under maintenance. Please try again later.",
        "fa": "🛠 ربات در حال به‌روزرسانی است. لطفاً بعداً تلاش کنید.",
    },
    "banned": {
        "en": "🚫 Your account has been banned.",
        "fa": "🚫 حساب شما مسدود شده است.",
    },
    "lang_set": {"en": "✅ Language set to English.", "fa": "✅ زبان به فارسی تغییر کرد."},
    "ref_bonus": {
        "en": "🎉 <b>New verified referral!</b>\nA friend joined and started the miner.\n\n+{dark} DARK & +{gh} GH added to your account.",
        "fa": "🎉 <b>زیرمجموعه جدید تأیید شد!</b>\nیکی از دوستان شما وارد شد و ماینر را روشن کرد.\n\n+{dark} توکن دارک و +{gh} GH به حساب شما اضافه شد.",
    },
    "wd_received": {
        "en": "📤 Withdrawal request <b>#{id}</b> received.\nAmount: <b>{amount} DARK</b>\n\nYour request will be paid soon.",
        "fa": "📤 درخواست برداشت <b>#{id}</b> ثبت شد.\nمقدار: <b>{amount} توکن دارک</b>\n\nبه‌زودی واریز می‌شود.",
    },
    "wd_done": {
        "en": "✅ Your withdrawal request has been paid and completed.\n\nAmount: {amount} DARK",
        "fa": "✅ درخواست برداشت شما واریز و انجام شد.\n\nمقدار: {amount} توکن دارک",
    },
    "wd_rejected": {
        "en": "❌ Your withdrawal request was rejected. {amount} DARK was refunded to your balance.",
        "fa": "❌ درخواست برداشت شما رد شد. {amount} توکن دارک به موجودی شما بازگشت.",
    },
    "tank_full": {
        "en": "🔔 <b>Your miner tank is full!</b>\n\n{amount} DARK is ready to claim. Open the mini app, claim your tank and restart the miner.",
        "fa": "🔔 <b>مخزن ماینر شما پر شد!</b>\n\n{amount} توکن دارک آماده برداشت است. وارد مینی‌اپ شوید، مخزن را خالی کنید و ماینر را دوباره روشن کنید.",
    },
    "bal_notice": {
        "en": "ℹ️ Your DARK balance was updated by admin: {change}",
        "fa": "ℹ️ موجودی توکن دارک شما توسط ادمین بروزرسانی شد: {change}",
    },
}


def tr(lang, key, **kw):
    entry = TXT[key]
    text = entry.get(lang) or entry["en"]
    return text.format(**kw) if kw else text


def esc(value):
    return html.escape(str(value if value is not None else ""))


def fmt_num(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return str(x)
    s = f"{x:,.4f}".rstrip("0").rstrip(".")
    return s or "0"


def fmt_time(ts):
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError, OSError):
        return "-"


# =============================== DATABASE ===============================
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT DEFAULT '',
    first_name TEXT DEFAULT '',
    lang TEXT DEFAULT 'en',
    lang_chosen INTEGER DEFAULT 0,
    balance REAL DEFAULT 0,
    gh INTEGER DEFAULT 1,
    miner_on INTEGER DEFAULT 0,
    cycle_start REAL DEFAULT 0,
    tank REAL DEFAULT 0,
    tank_updated REAL DEFAULT 0,
    wallet TEXT DEFAULT '',
    referred_by INTEGER DEFAULT 0,
    referral_credited INTEGER DEFAULT 0,
    total_ref_earned REAL DEFAULT 0,
    verified INTEGER DEFAULT 0,
    captcha_answer INTEGER,
    daily_day INTEGER DEFAULT 0,
    last_daily TEXT DEFAULT '',
    banned INTEGER DEFAULT 0,
    created_at REAL DEFAULT 0,
    full_notified INTEGER DEFAULT 0,
    last_free_box REAL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS gift_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT UNIQUE,
    reward_type TEXT,
    amount REAL DEFAULT 0,
    capacity INTEGER DEFAULT 1,
    used INTEGER DEFAULT 0,
    active INTEGER DEFAULT 1,
    created_at REAL
);
CREATE TABLE IF NOT EXISTS gift_redeems (
    gift_id INTEGER,
    user_id INTEGER,
    created_at REAL,
    PRIMARY KEY (gift_id, user_id)
);
CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    kind TEXT,
    amount REAL DEFAULT 0,
    note TEXT DEFAULT '',
    created_at REAL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat TEXT UNIQUE,
    title TEXT DEFAULT '',
    link TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT,
    chat TEXT,
    link TEXT DEFAULT '',
    reward REAL DEFAULT 0,
    active INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS task_done (
    user_id INTEGER,
    task_id INTEGER,
    PRIMARY KEY (user_id, task_id)
);
CREATE TABLE IF NOT EXISTS withdrawals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    amount REAL,
    wallet TEXT,
    status TEXT DEFAULT 'pending',
    created_at REAL,
    done_at REAL DEFAULT 0
);
"""

db = None


def migrate():
    """Adds columns/tables introduced after the first release (safe on existing DBs)."""
    cols = [r["name"] for r in db.execute("PRAGMA table_info(users)").fetchall()]
    if "full_notified" not in cols:
        db.execute("ALTER TABLE users ADD COLUMN full_notified INTEGER DEFAULT 0")
    if "last_free_box" not in cols:
        db.execute("ALTER TABLE users ADD COLUMN last_free_box REAL DEFAULT 0")


def init_db():
    global db
    folder = os.path.dirname(os.path.abspath(DB_PATH))
    os.makedirs(folder, exist_ok=True)
    db = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    migrate()
    for k, v in DEFAULT_SETTINGS.items():
        db.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (k, v))


def q(sql, args=()):
    return db.execute(sql, args).fetchall()


def q1(sql, args=()):
    return db.execute(sql, args).fetchone()


def ex(sql, args=()):
    return db.execute(sql, args)


def scalar(sql, args=()):
    row = q1(sql, args)
    return row[0] if row and row[0] is not None else 0


def setting(key):
    row = q1("SELECT value FROM settings WHERE key=?", (key,))
    return row["value"] if row else DEFAULT_SETTINGS.get(key, "0")


def setting_float(key):
    try:
        return float(setting(key))
    except ValueError:
        return 0.0


def set_setting(key, value):
    ex(
        "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )


def get_user(uid):
    return q1("SELECT * FROM users WHERE id=?", (uid,))


def create_user(uid, username, first_name, referred_by):
    ex(
        "INSERT OR IGNORE INTO users (id, username, first_name, referred_by, created_at) VALUES (?, ?, ?, ?, ?)",
        (uid, username or "", first_name or "", referred_by, time.time()),
    )


def get_channels():
    return q("SELECT * FROM channels ORDER BY id")


# =============================== BUSINESS LOGIC ===============================
def log_activity(uid, kind, amount=0, note=""):
    ex(
        "INSERT INTO activity (user_id, kind, amount, note, created_at) VALUES (?, ?, ?, ?, ?)",
        (uid, kind, float(amount or 0), str(note or ""), time.time()),
    )


def set_wallet(uid, addr):
    """Wallet can be registered only once and must be unique across all users."""
    u = get_user(uid)
    if u["wallet"]:
        raise MiniError("wallet_locked")
    if not re.fullmatch(r"[A-Za-z0-9:_.\-]{8,128}", addr):
        raise MiniError("invalid_wallet")
    if q1("SELECT 1 FROM users WHERE lower(wallet)=lower(?) AND id!=?", (addr, uid)):
        raise MiniError("wallet_taken")
    ex("UPDATE users SET wallet=? WHERE id=?", (addr, uid))
    log_activity(uid, "wallet", 0, addr[:6] + "…" + addr[-4:])


def claim_wallet_task(uid):
    u = sync_miner(uid)
    if not u["wallet"]:
        raise MiniError("wallet_required")
    if q1("SELECT 1 FROM task_done WHERE user_id=? AND task_id=0", (uid,)):
        raise MiniError("already_done")
    ex("INSERT INTO task_done(user_id, task_id) VALUES(?, 0)", (uid,))
    ex("UPDATE users SET gh=gh+? WHERE id=?", (WALLET_TASK_GH, uid))
    log_activity(uid, "task", WALLET_TASK_GH, "wallet")
    return WALLET_TASK_GH


async def miner_watch_loop():
    """Notifies users once when their miner tank is full (cycle finished)."""
    await asyncio.sleep(20)
    while True:
        try:
            rows = q(
                "SELECT id, lang FROM users WHERE full_notified=0 AND cycle_start>0 AND cycle_start + ? <= ?",
                (CYCLE_SECONDS, time.time()),
            )
            for r in rows:
                u = sync_miner(r["id"])
                ex("UPDATE users SET full_notified=1 WHERE id=?", (r["id"],))
                if u["tank"] > 1e-9:
                    await safe_send(r["id"], tr(r["lang"], "tank_full", amount=fmt_num(u["tank"])))
        except Exception:  # noqa: BLE001
            log.exception("miner watch failed")
        await asyncio.sleep(60)

class MiniError(Exception):
    def __init__(self, code, status=400, **extra):
        super().__init__(code)
        self.code = code
        self.status = status
        self.extra = extra


def normalize_chat(chat):
    chat = str(chat).strip()
    return int(chat) if re.fullmatch(r"-?\d+", chat) else chat


def valid_chat(chat):
    return (chat.startswith("@") and len(chat) > 4) or bool(re.fullmatch(r"-?\d{6,}", chat))


async def safe_send(chat_id, text, **kw):
    try:
        await bot.send_message(chat_id, text, **kw)
    except TelegramAPIError as e:
        log.warning("send to %s failed: %s", chat_id, e)


def status_value(member):
    s = getattr(member, "status", "")
    return getattr(s, "value", s)


async def membership(chat, uid):
    """Returns 'member', 'not_member' or 'error' (when Telegram refuses the check)."""
    try:
        m = await bot.get_chat_member(normalize_chat(chat), uid)
    except TelegramAPIError as e:
        log.error("MEMBERSHIP CHECK FAILED | chat=%s | user=%s | error=%s", chat, uid, e)
        return "error"
    st = status_value(m)
    if st in ("member", "administrator", "creator"):
        return "member"
    if st == "restricted" and getattr(m, "is_member", False):
        return "member"
    return "not_member"


async def is_member(chat, uid):
    return (await membership(chat, uid)) == "member"


async def prepare_chat(chat):
    """
    Registers a channel from its ID only.
    Returns (ok, title, join_link, error). The bot must be admin with invite permission.
    """
    try:
        cid = normalize_chat(chat)
        me = await bot.get_me()
        m = await bot.get_chat_member(cid, me.id)
        if status_value(m) not in ("administrator", "creator"):
            return False, "", "", "bot_not_admin"
        info = await bot.get_chat(cid)
        title = info.title or str(chat)
        if isinstance(cid, str):  # @username channel -> public link
            link = f"https://t.me/{cid[1:]}"
        else:  # numeric id -> create a permanent invite link automatically
            inv = await bot.create_chat_invite_link(cid, name="DARK Token")
            link = inv.invite_link
        return True, title, link, ""
    except TelegramAPIError as e:
        return False, "", "", str(e)


def channel_error_text(err):
    if err == "bot_not_admin":
        return "❌ ربات در این کانال ادمین نیست. ابتدا ربات را ادمین کنید (با دسترسی «دعوت کاربران از طریق لینک»)."
    return (
        "❌ ثبت کانال انجام نشد. خطای تلگرام:\n"
        f"<code>{esc(err)}</code>\n\n"
        "مطمئن شوید ربات ادمین است و دسترسی «Invite users via link» دارد."
    )


def sync_miner(uid):
    """Lazily accrue tank tokens and stop miner after its 24h cycle."""
    u = get_user(uid)
    if not u or not u["miner_on"]:
        return u
    now = time.time()
    end = u["cycle_start"] + CYCLE_SECONDS
    upto = min(now, end)
    tank = u["tank"]
    if upto > u["tank_updated"]:
        tank += u["gh"] * (upto - u["tank_updated"]) / CYCLE_SECONDS  # 1 GH = 1 DARK / 24h
    still_on = 0 if now >= end else 1
    ex("UPDATE users SET tank=?, tank_updated=?, miner_on=? WHERE id=?", (tank, upto, still_on, uid))
    return get_user(uid)


def start_miner(uid):
    u = sync_miner(uid)
    if not u["wallet"]:
        raise MiniError("wallet_required")
    if u["miner_on"]:
        raise MiniError("already_on")
    if u["tank"] > 1e-9:
        raise MiniError("claim_first")
    now = time.time()
    ex(
        "UPDATE users SET miner_on=1, cycle_start=?, tank_updated=?, tank=0, full_notified=0 WHERE id=?",
        (now, now, uid),
    )
    log_activity(uid, "miner_start", 0, "")


def claim_miner(uid):
    u = sync_miner(uid)
    amount = round(u["tank"], 6)
    if amount <= 0:
        raise MiniError("nothing_to_claim")
    ex("UPDATE users SET balance=balance+?, tank=0 WHERE id=?", (amount, uid))
    return amount


def miner_payload(u):
    end = u["cycle_start"] + CYCLE_SECONDS if u["cycle_start"] else 0
    return {
        "on": bool(u["miner_on"]),
        "tank": round(u["tank"], 8),
        "gh": u["gh"],
        "cycle_start": u["cycle_start"],
        "cycle_end": end,
        "server_now": time.time(),
        "can_start": (not u["miner_on"]) and u["tank"] <= 1e-9,
    }


def utc_today():
    return datetime.now(timezone.utc).date()


def daily_state(u):
    today = utc_today()
    last = u["last_daily"] or ""
    cur = u["daily_day"] or 0
    yesterday = (today - timedelta(days=1)).isoformat()
    if last not in (today.isoformat(), yesterday):
        cur = 0  # streak broken
    if cur >= 7:
        cur = 0
    return cur, last == today.isoformat()


def daily_payload(u):
    cur, claimed = daily_state(u)
    return {
        "streak": cur,
        "claimed_today": claimed,
        "rewards": DAILY_REWARDS,
        "next_reward": DAILY_REWARDS[cur % 7],
    }


def claim_daily(uid):
    u = get_user(uid)
    cur, claimed = daily_state(u)
    if claimed:
        raise MiniError("daily_claimed")
    day = cur + 1
    reward = DAILY_REWARDS[cur]
    new_cur = 0 if day >= 7 else day  # after day 7 -> reset to day 1
    ex(
        "UPDATE users SET balance=balance+?, daily_day=?, last_daily=? WHERE id=?",
        (reward, new_cur, utc_today().isoformat(), uid),
    )
    return reward


def create_withdrawal(uid, amount):
    u = get_user(uid)
    if not u["wallet"]:
        raise MiniError("no_wallet")
    min_w = setting_float("min_withdraw")
    if amount < min_w:
        raise MiniError("min_withdraw", min=min_w)
    if amount > u["balance"] + 1e-9:
        raise MiniError("insufficient")
    ex("UPDATE users SET balance=balance-? WHERE id=?", (amount, uid))
    cur = ex(
        "INSERT INTO withdrawals (user_id, amount, wallet, status, created_at) VALUES (?, ?, ?, 'pending', ?)",
        (uid, amount, u["wallet"], time.time()),
    )
    return cur.lastrowid


async def credit_referral(uid):
    """Called when a verified user starts the miner for the first time."""
    u = get_user(uid)
    if not u or not u["referred_by"] or u["referral_credited"] or not u["verified"]:
        return
    ref = get_user(u["referred_by"])
    if not ref:
        ex("UPDATE users SET referral_credited=1 WHERE id=?", (uid,))
        return
    sync_miner(ref["id"])  # settle referrer's tank before GH changes
    dark = setting_float("ref_reward_dark")
    gh = int(setting_float("ref_reward_gh"))
    ex(
        "UPDATE users SET balance=balance+?, gh=gh+?, total_ref_earned=total_ref_earned+? WHERE id=?",
        (dark, gh, dark, ref["id"]),
    )
    ex("UPDATE users SET referral_credited=1 WHERE id=?", (uid,))
    log_activity(ref["id"], "referral", dark, f"+{gh} GH")
    await safe_send(ref["id"], tr(ref["lang"], "ref_bonus", dark=fmt_num(dark), gh=gh))


def milestone_task_id(idx):
    return -(idx + 1)  # ids -1..-6 (channel tasks use positive ids, wallet task uses 0)


def claim_milestone(uid, task_id):
    idx = -task_id - 1
    if idx < 0 or idx >= len(REF_MILESTONES):
        raise MiniError("bad_request")
    need, reward = REF_MILESTONES[idx]
    if q1("SELECT 1 FROM task_done WHERE user_id=? AND task_id=?", (uid, task_id)):
        raise MiniError("already_done")
    credited = scalar("SELECT COUNT(*) FROM users WHERE referred_by=? AND referral_credited=1", (uid,))
    if credited < need:
        raise MiniError("milestone_locked")
    sync_miner(uid)  # settle the tank before GH changes
    ex("INSERT INTO task_done(user_id, task_id) VALUES(?, ?)", (uid, task_id))
    ex("UPDATE users SET gh=gh+? WHERE id=?", (reward, uid))
    log_activity(uid, "milestone", reward, f"{need} referrals")
    return reward


def redeem_gift(uid, raw_code):
    code = str(raw_code or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{3,32}", code):
        raise MiniError("gift_invalid")
    g = q1("SELECT * FROM gift_codes WHERE code=?", (code,))
    if not g:
        raise MiniError("gift_invalid")
    if not g["active"] or g["used"] >= g["capacity"]:
        raise MiniError("gift_expired")
    if q1("SELECT 1 FROM gift_redeems WHERE gift_id=? AND user_id=?", (g["id"], uid)):
        raise MiniError("gift_used")
    amount = g["amount"]
    if g["reward_type"] == "GH":
        sync_miner(uid)
        ex("UPDATE users SET gh=gh+? WHERE id=?", (int(amount), uid))
    else:
        ex("UPDATE users SET balance=balance+? WHERE id=?", (amount, uid))
    ex("INSERT INTO gift_redeems(gift_id, user_id, created_at) VALUES(?, ?, ?)", (g["id"], uid, time.time()))
    used = g["used"] + 1
    active = 0 if used >= g["capacity"] else g["active"]  # capacity full -> code expires
    ex("UPDATE gift_codes SET used=?, active=? WHERE id=?", (used, active, g["id"]))
    log_activity(uid, "gift", amount, f"{code} ({g['reward_type']})")
    return g["reward_type"], amount


def box_public_payload(u):
    last = u["last_free_box"] or 0
    return {
        "free_next_at": (last + BOX_FREE_COOLDOWN) if last else 0,
        "list": [
            {
                "type": k,
                "name": b["name"],
                "cost": b["cost"],
                "total": len(BOX_POOLS[k]),
                "items": [{"value": v, "count": c} for v, c in b["items"]],
            }
            for k, b in BOXES.items()
        ],
    }


def open_box(uid, box_type):
    box = BOXES.get(box_type)
    if not box:
        raise MiniError("bad_request")
    u = sync_miner(uid)
    now = time.time()
    if box_type == "free":
        nxt = (u["last_free_box"] or 0) + BOX_FREE_COOLDOWN
        if now < nxt:
            raise MiniError("box_cooldown", wait=int(nxt - now))
    else:
        if u["balance"] + 1e-9 < box["cost"]:
            raise MiniError("insufficient")
        ex("UPDATE users SET balance=balance-? WHERE id=?", (box["cost"], uid))

    pool = BOX_POOLS[box_type]
    win = pool[secrets.randbelow(len(pool))]  # نتیجه کاملاً تصادفی و امن
    reel = [secrets.choice(pool) for _ in range(REEL_LEN)]  # فقط برای انیمیشن
    reel[REEL_WIN] = win

    if box_type == "free":
        ex("UPDATE users SET last_free_box=? WHERE id=?", (now, uid))
    if win > 0:
        sync_miner(uid)  # تسویه مخزن قبل از تغییر GH
        ex("UPDATE users SET gh=gh+? WHERE id=?", (win, uid))
    log_activity(uid, "box", win, box["name"])

    u = get_user(uid)
    return {
        "win": win,
        "reel": reel,
        "reel_win": REEL_WIN,
        "balance": round(u["balance"], 8),
        "gh": u["gh"],
    }


def me_payload(uid):
    u = sync_miner(uid)
    refs = q1(
        "SELECT COUNT(*) AS inv, SUM(CASE WHEN referral_credited=1 THEN 1 ELSE 0 END) AS cred "
        "FROM users WHERE referred_by=?",
        (uid,),
    )
    return {
        "user": {
            "id": uid,
            "first_name": u["first_name"],
            "lang": u["lang"],
            "balance": round(u["balance"], 8),
            "gh": u["gh"],
            "wallet": u["wallet"],
        },
        "miner": miner_payload(u),
        "daily": daily_payload(u),
        "referral": {
            "link": f"https://t.me/{BOT_USERNAME}?start=ref_{uid}",
            "invited": refs["inv"] or 0,
            "credited": refs["cred"] or 0,
            "earned": round(u["total_ref_earned"], 8),
            "ref_dark": setting_float("ref_reward_dark"),
            "ref_gh": int(setting_float("ref_reward_gh")),
        },
        "withdraw": {"min": setting_float("min_withdraw")},
        "boxes": box_public_payload(u),
    }


def make_captcha(lang):
    """Custom math puzzles (not the usual a+b). Returns (question, answer, options)."""
    kind = random.randint(0, 2)
    if kind == 0:
        a, b = random.randint(2, 12), random.randint(2, 12)
        ans = 2 * a + b
        if lang == "fa":
            q_text = f"طبق تعریف  x ◆ y = 2x + y\nحاصل  {a} ◆ {b}  چند می‌شود؟"
        else:
            q_text = f"Given  x ◆ y = 2x + y\nWhat is  {a} ◆ {b} ?"
    elif kind == 1:
        a = random.randint(4, 12)
        b = random.randint(1, a * a - 1)
        ans = a * a - b
        q_text = f"{a}² − {b} = ?"
    else:
        a, b, c = random.randint(2, 9), random.randint(2, 9), random.randint(1, 20)
        ans = a * b + c
        q_text = f"{a} × {b} + {c} = ?"
    wrong = set()
    while len(wrong) < 3:
        cand = ans + random.choice([-9, -7, -5, -4, -3, -2, -1, 1, 2, 3, 4, 5, 6, 7, 9])
        if cand >= 0 and cand != ans:
            wrong.add(cand)
    options = list(wrong) + [ans]
    random.shuffle(options)
    return q_text, ans, options


# =============================== TELEGRAM KEYBOARDS ===============================
def ikb(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def lang_kb():
    return ikb([[
        InlineKeyboardButton(text="🇬🇧 English", callback_data="lang:en"),
        InlineKeyboardButton(text="🇮🇷 فارسی", callback_data="lang:fa"),
    ]])


def join_kb(lang, channels):
    rows = []
    for c in channels:
        if c["link"]:
            rows.append([InlineKeyboardButton(text=f"📢 {c['title'] or c['chat']}", url=c["link"])])
    rows.append([InlineKeyboardButton(text=tr(lang, "check_btn"), callback_data="chk_join")])
    return ikb(rows)


def wd_admin_kb(wid):
    return ikb([[
        InlineKeyboardButton(text="✅ انجام شد", callback_data=f"wd_done:{wid}"),
        InlineKeyboardButton(text="❌ رد و بازگشت", callback_data=f"wd_rej:{wid}"),
    ]])


async def send_menu(chat_id, lang, prefix=""):
    rows = []
    if WEBAPP_URL:
        rows.append([InlineKeyboardButton(text=tr(lang, "open_app"), web_app=WebAppInfo(url=WEBAPP_URL))])
    rows.append([InlineKeyboardButton(text=tr(lang, "change_lang"), callback_data="lang_menu")])
    await bot.send_message(chat_id, prefix + tr(lang, "menu"), reply_markup=ikb(rows))


async def send_captcha(chat_id, uid, lang):
    q_text, ans, options = make_captcha(lang)
    ex("UPDATE users SET captcha_answer=? WHERE id=?", (ans, uid))
    row = [InlineKeyboardButton(text=str(o), callback_data=f"cap:{o}") for o in options]
    await bot.send_message(chat_id, tr(lang, "captcha", q=esc(q_text)), reply_markup=ikb([row]))


async def send_flow(chat_id, uid):
    u = get_user(uid)
    lang = u["lang"]
    if u["verified"]:
        await send_menu(chat_id, lang)
        return
    chans = get_channels()
    if chans:
        await bot.send_message(chat_id, tr(lang, "join_title"), reply_markup=join_kb(lang, chans))
        return
    await send_captcha(chat_id, uid, lang)


# =============================== USER BOT HANDLERS ===============================
@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject):
    uid = message.from_user.id
    arg = (command.args or "").strip()
    ref = int(arg[4:]) if arg.startswith("ref_") and arg[4:].isdigit() else 0
    user = get_user(uid)
    if user is None:
        valid_ref = ref if (ref and ref != uid and get_user(ref)) else 0
        create_user(uid, message.from_user.username, message.from_user.first_name, valid_ref)
    else:
        ex(
            "UPDATE users SET username=?, first_name=? WHERE id=?",
            (message.from_user.username or "", message.from_user.first_name or "", uid),
        )
    user = get_user(uid)
    if user["banned"]:
        await message.answer(tr(user["lang"], "banned"))
        return
    if setting("maintenance") == "1" and uid != ADMIN_ID:
        await message.answer(tr(user["lang"], "maintenance"))
        return
    if not user["lang_chosen"]:
        await message.answer(tr("en", "choose_lang"), reply_markup=lang_kb())
        return
    await send_flow(message.chat.id, uid)


@router.callback_query(F.data.startswith("lang:"))
async def cb_lang(cb: CallbackQuery):
    lang = cb.data.split(":", 1)[1]
    uid = cb.from_user.id
    if lang not in ("en", "fa") or not get_user(uid):
        await cb.answer()
        return
    ex("UPDATE users SET lang=?, lang_chosen=1 WHERE id=?", (lang, uid))
    await cb.answer()
    try:
        await cb.message.edit_text(tr(lang, "lang_set"))
    except TelegramAPIError:
        pass
    await send_flow(cb.message.chat.id, uid)


@router.callback_query(F.data == "lang_menu")
async def cb_lang_menu(cb: CallbackQuery):
    await cb.answer()
    await cb.message.answer(tr("en", "choose_lang"), reply_markup=lang_kb())


@router.callback_query(F.data == "chk_join")
async def cb_check_join(cb: CallbackQuery):
    uid = cb.from_user.id
    u = get_user(uid)
    if not u:
        await cb.answer()
        return
    lang = u["lang"]
    missing = []
    for c in get_channels():
        if not await is_member(c["chat"], uid):
            missing.append(c["title"] or c["chat"])
    if missing:
        await cb.answer(tr(lang, "not_joined", missing=", ".join(missing))[:190], show_alert=True)
        return
    await cb.answer(tr(lang, "joined_ok"))
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except TelegramAPIError:
        pass
    if u["verified"]:
        await send_menu(cb.message.chat.id, lang)
        return
    await send_captcha(cb.message.chat.id, uid, lang)


@router.callback_query(F.data.startswith("cap:"))
async def cb_captcha(cb: CallbackQuery):
    uid = cb.from_user.id
    u = get_user(uid)
    if not u:
        await cb.answer()
        return
    lang = u["lang"]
    if u["verified"]:
        await cb.answer()
        return
    try:
        value = int(cb.data.split(":", 1)[1])
    except ValueError:
        await cb.answer()
        return
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except TelegramAPIError:
        pass
    if u["captcha_answer"] is not None and value == u["captcha_answer"]:
        ex("UPDATE users SET verified=1, captcha_answer=NULL WHERE id=?", (uid,))
        await cb.answer("✅")
        await send_menu(cb.message.chat.id, lang, prefix=tr(lang, "verified"))
    else:
        await cb.answer(tr(lang, "captcha_wrong"), show_alert=True)
        await send_captcha(cb.message.chat.id, uid, lang)


# =============================== ADMIN PANEL ===============================
class AdminFlow(StatesGroup):
    waiting = State()
    task_reward = State()


class GiftFlow(StatesGroup):
    code = State()
    capacity = State()
    reward_type = State()
    amount = State()


ADMIN_BUTTONS = [
    ("stats", "📊 آمار کلی"),
    ("broadcast", "📢 پیام همگانی"),
    ("add_channel", "➕ افزودن کانال جوین اجباری"),
    ("del_channel", "🗑 حذف کانال جوین اجباری"),
    ("list_channels", "📋 لیست کانال‌ها"),
    ("add_task", "➕ افزودن تسک عضویت در کانال"),
    ("del_task", "🗑 حذف تسک"),
    ("list_tasks", "📋 لیست تسک‌ها"),
    ("ref_dark", "💎 پاداش زیرمجموعه (DARK)"),
    ("ref_gh", "🎁 پاداش زیرمجموعه (GH)"),
    ("gh_inc", "⬆️ افزایش پاداش GH زیرمجموعه"),
    ("min_wd", "💰 حداقل برداشت"),
    ("withdrawals", "📤 درخواست‌های برداشت"),
    ("user_info", "🔍 مشخصات کاربر"),
    ("bal_add", "➕ افزایش موجودی کاربر"),
    ("bal_sub", "➖ کاهش موجودی کاربر"),
    ("ban", "🚫 بن / آنبن کاربر"),
    ("top", "🏆 برترین زیرمجموعه‌گیرها"),
    ("maintenance", "🛠 حالت تعمیر (روشن/خاموش)"),
    ("backup", "💾 بکاپ دستی"),
    ("restore", "♻️ بازگردانی بکاپ"),
    ("gift_create", "🎁 ساخت کد هدیه"),
    ("gift_list", "📋 کدهای هدیه"),
]

PROMPTS = {
    "broadcast": "📢 متن پیام همگانی را بفرستید (HTML مجاز است).\n\nبرای لغو: /cancel",
    "add_channel": "➕ <b>افزودن کانال جوین اجباری</b>\nفقط <b>آیدی عددی کانال</b> را بفرستید (مثلاً <code>-1001234567890</code>) یا یوزرنیم کانال (مثلاً <code>@channel</code>).\nنام و لینک کانال خودکار ثبت می‌شود.\n\n⚠️ ربات باید در کانال ادمین باشد و دسترسی «دعوت کاربران» داشته باشد.",
    "add_task": "➕ <b>افزودن تسک عضویت در کانال</b>\nفقط <b>آیدی کانال</b> را بفرستید (مثلاً <code>-1001234567890</code> یا <code>@channel</code>).\nنام کانال خودکار ثبت می‌شود و در مرحله بعد مقدار پاداش را می‌پرسم.\n\n⚠️ ربات باید در کانال ادمین باشد.",
    "ref_dark": "💎 مقدار پاداش توکن دارک برای هر زیرمجموعه تأییدشده را بفرستید (عدد):",
    "ref_gh": "🎁 مقدار GH پاداش برای هر زیرمجموعه تأییدشده را بفرستید (عدد):",
    "gh_inc": "⬆️ به‌اندازه چند GH به پاداش زیرمجموعه اضافه شود؟ (عدد مثبت، مثلاً <code>2</code>)\nمقدار فعلی در پنل نمایش داده می‌شود و با این عدد جمع می‌شود.",
    "min_wd": "💰 حداقل مقدار برداشت را بفرستید (عدد):",
    "user_info": "🔍 آیدی عددی کاربر را بفرستید:",
    "bal_add": "➕ فرمت: <code>آیدی_عددی مقدار</code>\nمثال: <code>123456 500</code>",
    "bal_sub": "➖ فرمت: <code>آیدی_عددی مقدار</code>\nمثال: <code>123456 500</code>",
    "ban": "🚫 آیدی عددی کاربر را بفرستید (بن/آنبن می‌شود):",
    "restore": "♻️ فایل بکاپ JSON را به صورت <b>Document</b> بفرستید.\n⚠️ هشدار: تمام اطلاعات فعلی با بکاپ جایگزین می‌شود.\n\nبرای لغو: /cancel",
}


def admin_menu_kb():
    rows, row = [], []
    for key, label in ADMIN_BUTTONS:
        row.append(InlineKeyboardButton(text=label, callback_data=f"adm:{key}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return ikb(rows)


def stats_text():
    total_users = scalar("SELECT COUNT(*) FROM users")
    verified = scalar("SELECT COUNT(*) FROM users WHERE verified=1")
    miners = scalar("SELECT COUNT(*) FROM users WHERE miner_on=1")
    banned = scalar("SELECT COUNT(*) FROM users WHERE banned=1")
    total_bal = scalar("SELECT COALESCE(SUM(balance),0) FROM users")
    total_gh = scalar("SELECT COALESCE(SUM(gh),0) FROM users")
    refs = scalar("SELECT COUNT(*) FROM users WHERE referral_credited=1 AND referred_by!=0")
    pending = scalar("SELECT COUNT(*) FROM withdrawals WHERE status='pending'")
    paid = scalar("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE status='done'")
    maint = "روشن" if setting("maintenance") == "1" else "خاموش"
    return (
        "📊 <b>آمار کلی</b>\n\n"
        f"👥 کل کاربران: <b>{total_users}</b>\n"
        f"✅ تأیید شده: <b>{verified}</b>\n"
        f"⛏ ماینر روشن: <b>{miners}</b>\n"
        f"🚫 بن‌شده: <b>{banned}</b>\n"
        f"💎 مجموع موجودی: <b>{fmt_num(total_bal)}</b>\n"
        f"⚡ مجموع GH: <b>{total_gh}</b>\n"
        f"🔗 زیرمجموعه تأیید شده: <b>{refs}</b>\n"
        f"📤 برداشت در انتظار: <b>{pending}</b>\n"
        f"💸 مجموع پرداخت شده: <b>{fmt_num(paid)}</b>\n"
        f"🛠 حالت تعمیر: <b>{maint}</b>"
    )


def channels_text():
    rows = get_channels()
    if not rows:
        return "📋 هیچ کانال جوین اجباری ثبت نشده است."
    lines = [f"• <b>{esc(r['title'] or r['chat'])}</b> | <code>{esc(r['chat'])}</code>" for r in rows]
    return "📋 <b>کانال‌های جوین اجباری</b>\n\n" + "\n".join(lines)


def tasks_text():
    rows = q("SELECT * FROM tasks WHERE active=1 ORDER BY id")
    if not rows:
        return "📋 هیچ تسکی ثبت نشده است."
    lines = [
        f"• #{r['id']} <b>{esc(r['title'])}</b> | <code>{esc(r['chat'])}</code> | {fmt_num(r['reward'])} DARK"
        for r in rows
    ]
    return "📋 <b>تسک‌های فعال</b>\n\n" + "\n".join(lines)


def top_text():
    rows = q(
        "SELECT u.id, u.first_name, u.username, COUNT(c.id) AS cnt FROM users c "
        "JOIN users u ON u.id=c.referred_by WHERE c.referral_credited=1 "
        "GROUP BY u.id ORDER BY cnt DESC LIMIT 10"
    )
    if not rows:
        return "🏆 هنوز زیرمجموعه تأیید شده‌ای ثبت نشده است."
    lines = [
        f"{i}. {esc(r['first_name'] or '-')} (@{esc(r['username'] or '-')}) — <b>{r['cnt']}</b> نفر · <code>{r['id']}</code>"
        for i, r in enumerate(rows, 1)
    ]
    return "🏆 <b>برترین زیرمجموعه‌گیرها</b>\n\n" + "\n".join(lines)


def user_card(uid):
    u = get_user(uid)
    if not u:
        return None
    refs = scalar("SELECT COUNT(*) FROM users WHERE referred_by=?", (uid,))
    return (
        f"👤 <b>{esc(u['first_name'] or '-')}</b> (@{esc(u['username'] or '-')})\n"
        f"🆔 <code>{uid}</code>\n"
        f"💎 موجودی: <b>{fmt_num(u['balance'])} DARK</b>\n"
        f"⚡ GH: <b>{u['gh']}</b>\n"
        f"⛏ ماینر: {'روشن' if u['miner_on'] else 'خاموش'} | مخزن: {fmt_num(u['tank'])}\n"
        f"🎁 زیرمجموعه: {refs} (تأیید شده: {scalar('SELECT COUNT(*) FROM users WHERE referred_by=? AND referral_credited=1', (uid,))})\n"
        f"🔐 کیف پول: <code>{esc(u['wallet'] or '-')}</code>\n"
        f"✅ تأیید: {'بله' if u['verified'] else 'خیر'} | 🚫 بن: {'بله' if u['banned'] else 'خیر'}\n"
        f"📅 عضویت: {fmt_time(u['created_at'])}"
    )


def wd_card_text(w):
    return (
        f"📤 <b>درخواست برداشت #{w['id']}</b>\n"
        f"👤 {esc(w['first_name'] or '-')} (@{esc(w['username'] or '-')})\n"
        f"🆔 <code>{w['user_id']}</code>\n"
        f"💰 مقدار: <b>{fmt_num(w['amount'])} DARK</b>\n"
        f"🔐 کیف پول: <code>{esc(w['wallet'])}</code>\n"
        f"🕒 {fmt_time(w['created_at'])}"
    )


def build_backup():
    tables = {t: [dict(r) for r in q(f"SELECT * FROM {t}")] for t in TABLES}
    payload = {
        "app": "dark-airdrop",
        "version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "tables": tables,
    }
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


async def send_backup(chat_id, reason):
    data = build_backup()
    now = datetime.now(timezone.utc)
    fname = f"dark_backup_{now.strftime('%Y%m%d_%H%M%S')}.json"
    caption = (
        f"💾 بکاپ {reason}\n"
        f"👥 کاربران: {scalar('SELECT COUNT(*) FROM users')}\n"
        f"📤 برداشت‌ها: {scalar('SELECT COUNT(*) FROM withdrawals')}\n"
        f"🕒 {now.strftime('%Y-%m-%d %H:%M UTC')}\n\n"
        "برای بازگردانی: پنل ادمین ← بازگردانی بکاپ ← این فایل را بفرستید."
    )
    await bot.send_document(chat_id, BufferedInputFile(data, filename=fname), caption=caption)


def restore_backup(payload):
    tables = payload.get("tables")
    if not isinstance(tables, dict) or "users" not in tables:
        raise ValueError("invalid backup file")
    db.execute("BEGIN")
    try:
        for t in TABLES:
            db.execute(f"DELETE FROM {t}")
        counts = {}
        for t in TABLES:
            rows = tables.get(t) or []
            cols = [r["name"] for r in db.execute(f"PRAGMA table_info({t})").fetchall()]
            n = 0
            for row in rows:
                use = [c for c in cols if c in row]
                if not use:
                    continue
                sql = f"INSERT OR REPLACE INTO {t} ({', '.join(use)}) VALUES ({', '.join('?' for _ in use)})"
                db.execute(sql, [row[c] for c in use])
                n += 1
            counts[t] = n
        db.execute("COMMIT")
        return counts
    except Exception:
        db.execute("ROLLBACK")
        raise


async def notify_admin_withdrawal(wid):
    w = q1(
        "SELECT w.*, u.first_name, u.username FROM withdrawals w "
        "LEFT JOIN users u ON u.id=w.user_id WHERE w.id=?",
        (wid,),
    )
    if w:
        await safe_send(ADMIN_ID, wd_card_text(w), reply_markup=wd_admin_kb(wid))


@admin_router.message(Command("admin"))
async def admin_cmd(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "🛠 <b>پنل مدیریت DARK Airdrop</b>\nیکی از گزینه‌ها را انتخاب کنید:",
        reply_markup=admin_menu_kb(),
    )


@admin_router.message(Command("cancel"))
async def admin_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("❌ عملیات لغو شد.", reply_markup=admin_menu_kb())


@admin_router.callback_query(F.data.startswith("adm:"))
async def admin_callback(cb: CallbackQuery, state: FSMContext):
    key = cb.data.split(":", 1)[1]
    await cb.answer()
    chat_id = cb.message.chat.id
    if key == "gift_create":
        await state.set_state(GiftFlow.code)
        await cb.message.answer(
            "🎁 <b>ساخت کد هدیه</b>\n"
            "مرحله ۱ از ۴: کد را بفرستید (فقط حروف انگلیسی و عدد، ۳ تا ۳۲ کاراکتر)\n"
            "مثال: <code>WELCOME2026</code>\n\nبرای لغو: /cancel"
        )
        return
    if key in PROMPTS:
        await state.set_state(AdminFlow.waiting)
        await state.update_data(action=key)
        await cb.message.answer(PROMPTS[key])
        return

    await state.clear()
    if key == "stats":
        await cb.message.answer(stats_text())
    elif key == "list_channels":
        await cb.message.answer(channels_text())
    elif key == "list_tasks":
        await cb.message.answer(tasks_text())
    elif key == "gift_list":
        rows = q("SELECT * FROM gift_codes ORDER BY id DESC LIMIT 30")
        if not rows:
            await cb.message.answer("هیچ کد هدیه‌ای ساخته نشده است.")
            return
        lines, kb_rows = [], []
        for g in rows:
            live = bool(g["active"]) and g["used"] < g["capacity"]
            status = "✅ فعال" if live else "⛔ باطل"
            lines.append(
                f"• <code>{esc(g['code'])}</code> | {fmt_num(g['amount'])} {g['reward_type']} | "
                f"{g['used']}/{g['capacity']} | {status}"
            )
            if live:
                kb_rows.append([InlineKeyboardButton(text=f"⛔ غیرفعال {g['code']}", callback_data=f"gdis:{g['id']}")])
        await cb.message.answer(
            "📋 <b>کدهای هدیه</b> (آخرین ۳۰ مورد)\n\n" + "\n".join(lines),
            reply_markup=ikb(kb_rows) if kb_rows else None,
        )
    elif key == "top":
        await cb.message.answer(top_text())
    elif key == "del_channel":
        rows = get_channels()
        if not rows:
            await cb.message.answer("هیچ کانالی برای حذف وجود ندارد.")
            return
        kb = ikb([[InlineKeyboardButton(text=f"🗑 {r['title'] or r['chat']}", callback_data=f"delch:{r['id']}")] for r in rows])
        await cb.message.answer("کانال مورد نظر برای حذف را انتخاب کنید:", reply_markup=kb)
    elif key == "del_task":
        rows = q("SELECT * FROM tasks WHERE active=1 ORDER BY id")
        if not rows:
            await cb.message.answer("هیچ تسکی برای حذف وجود ندارد.")
            return
        kb = ikb([[InlineKeyboardButton(text=f"🗑 #{r['id']} {r['title']}", callback_data=f"deltask:{r['id']}")] for r in rows])
        await cb.message.answer("تسک مورد نظر برای حذف را انتخاب کنید:", reply_markup=kb)
    elif key == "withdrawals":
        rows = q(
            "SELECT w.*, u.first_name, u.username FROM withdrawals w "
            "LEFT JOIN users u ON u.id=w.user_id WHERE w.status='pending' ORDER BY w.id"
        )
        if not rows:
            await cb.message.answer("✅ هیچ درخواست برداشت در انتظاری وجود ندارد.")
            return
        for w in rows:
            await safe_send(chat_id, wd_card_text(w), reply_markup=wd_admin_kb(w["id"]))
    elif key == "maintenance":
        new = "0" if setting("maintenance") == "1" else "1"
        set_setting("maintenance", new)
        await cb.message.answer("🛠 حالت تعمیر: <b>" + ("روشن" if new == "1" else "خاموش") + "</b>")
    elif key == "backup":
        await send_backup(chat_id, "دستی")
    elif key == "restore":
        await state.set_state(AdminFlow.waiting)
        await state.update_data(action="restore")
        await cb.message.answer(PROMPTS["restore"])


@admin_router.callback_query(F.data.startswith("delch:"))
async def admin_del_channel(cb: CallbackQuery):
    cid = int(cb.data.split(":", 1)[1])
    ex("DELETE FROM channels WHERE id=?", (cid,))
    await cb.answer("حذف شد")
    try:
        await cb.message.edit_text("✅ کانال از لیست جوین اجباری حذف شد.")
    except TelegramAPIError:
        pass


@admin_router.callback_query(F.data.startswith("deltask:"))
async def admin_del_task(cb: CallbackQuery):
    tid = int(cb.data.split(":", 1)[1])
    ex("UPDATE tasks SET active=0 WHERE id=?", (tid,))
    await cb.answer("حذف شد")
    try:
        await cb.message.edit_text("✅ تسک حذف شد.")
    except TelegramAPIError:
        pass


@admin_router.callback_query(F.data.startswith("wd_"))
async def admin_withdraw_action(cb: CallbackQuery):
    action, wid_s = cb.data.split(":", 1)
    wid = int(wid_s)
    w = q1("SELECT * FROM withdrawals WHERE id=?", (wid,))
    if not w or w["status"] != "pending":
        await cb.answer("این درخواست قبلاً بررسی شده است.", show_alert=True)
        return
    user = get_user(w["user_id"])
    lang = user["lang"] if user else "en"
    if action == "wd_done":
        ex("UPDATE withdrawals SET status='done', done_at=? WHERE id=?", (time.time(), wid))
        await safe_send(w["user_id"], tr(lang, "wd_done", amount=fmt_num(w["amount"])))
        label = "✅ انجام شد"
    else:
        ex("UPDATE withdrawals SET status='rejected', done_at=? WHERE id=?", (time.time(), wid))
        ex("UPDATE users SET balance=balance+? WHERE id=?", (w["amount"], w["user_id"]))
        await safe_send(w["user_id"], tr(lang, "wd_rejected", amount=fmt_num(w["amount"])))
        label = "❌ رد شد و بازگشت داده شد"
    await cb.answer("ثبت شد")
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except TelegramAPIError:
        pass
    await cb.message.answer(f"{label} | درخواست #{wid} | کاربر <code>{w['user_id']}</code>")


@admin_router.message(AdminFlow.task_reward)
async def admin_task_reward(message: Message, state: FSMContext):
    try:
        reward = float((message.text or "").strip())
    except ValueError:
        await message.answer("❌ پاداش باید عدد باشد. دوباره بفرستید.")
        return
    if reward <= 0:
        await message.answer("❌ پاداش باید بزرگ‌تر از صفر باشد.")
        return
    data = await state.get_data()
    await state.clear()
    ex(
        "INSERT INTO tasks(title, chat, link, reward, active) VALUES(?, ?, ?, ?, 1)",
        (data["title"], data["chat"], data["link"], reward),
    )
    await message.answer(f"✅ تسک «{esc(data['title'])}» با پاداش {fmt_num(reward)} DARK اضافه شد.")


@admin_router.message(GiftFlow.code)
async def gift_step_code(message: Message, state: FSMContext):
    code = (message.text or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{3,32}", code):
        await message.answer("❌ کد باید فقط حروف انگلیسی و عدد و بین ۳ تا ۳۲ کاراکتر باشد. دوباره بفرستید.")
        return
    if q1("SELECT 1 FROM gift_codes WHERE code=?", (code,)):
        await message.answer("❌ این کد قبلاً ساخته شده است. کد دیگری بفرستید.")
        return
    await state.update_data(code=code)
    await state.set_state(GiftFlow.capacity)
    await message.answer(
        f"✅ کد <code>{code}</code>\nمرحله ۲ از ۴: چند نفر ظرفیت استفاده از این کد را دارند؟ (عدد)"
    )


@admin_router.message(GiftFlow.capacity)
async def gift_step_capacity(message: Message, state: FSMContext):
    try:
        capacity = int((message.text or "").strip())
    except ValueError:
        await message.answer("❌ ظرفیت باید عدد صحیح باشد.")
        return
    if capacity < 1:
        await message.answer("❌ ظرفیت باید حداقل ۱ باشد.")
        return
    await state.update_data(capacity=capacity)
    await state.set_state(GiftFlow.reward_type)
    kb = ikb([[
        InlineKeyboardButton(text="💎 توکن دارک (DARK)", callback_data="gtype:DARK"),
        InlineKeyboardButton(text="⚡ GH", callback_data="gtype:GH"),
    ]])
    await message.answer("مرحله ۳ از ۴: نوع پاداش را انتخاب کنید:", reply_markup=kb)


@admin_router.callback_query(GiftFlow.reward_type, F.data.startswith("gtype:"))
async def gift_step_type(cb: CallbackQuery, state: FSMContext):
    rtype = cb.data.split(":", 1)[1]
    await cb.answer()
    if rtype not in ("DARK", "GH"):
        return
    await state.update_data(reward_type=rtype)
    await state.set_state(GiftFlow.amount)
    hint = "عدد صحیح" if rtype == "GH" else "عدد (می‌توانید اعشار داشته باشید)"
    await cb.message.answer(f"مرحله ۴ از ۴: مقدار پاداش {rtype} را بفرستید ({hint}):")


@admin_router.message(GiftFlow.amount)
async def gift_step_amount(message: Message, state: FSMContext):
    data = await state.get_data()
    try:
        amount = float((message.text or "").strip())
    except ValueError:
        await message.answer("❌ مقدار باید عدد باشد.")
        return
    if amount <= 0:
        await message.answer("❌ مقدار باید بزرگ‌تر از صفر باشد.")
        return
    if data["reward_type"] == "GH":
        if amount != int(amount):
            await message.answer("❌ برای GH فقط عدد صحیح مجاز است.")
            return
        amount = int(amount)
    await state.clear()
    ex(
        "INSERT INTO gift_codes (code, reward_type, amount, capacity, used, active, created_at) "
        "VALUES (?, ?, ?, ?, 0, 1, ?)",
        (data["code"], data["reward_type"], amount, data["capacity"], time.time()),
    )
    await message.answer(
        "🎁 <b>کد هدیه ساخته شد</b>\n\n"
        f"🔑 کد: <code>{esc(data['code'])}</code>\n"
        f"👥 ظرفیت: {data['capacity']} نفر\n"
        f"🎁 پاداش: {fmt_num(amount)} {data['reward_type']}\n\n"
        "هر کاربر فقط یک‌بار می‌تواند استفاده کند. بعد از پر شدن ظرفیت، کد خودکار باطل می‌شود."
    )


@admin_router.callback_query(F.data.startswith("gdis:"))
async def gift_disable_cb(cb: CallbackQuery):
    gid = int(cb.data.split(":", 1)[1])
    ex("UPDATE gift_codes SET active=0 WHERE id=?", (gid,))
    await cb.answer("غیرفعال شد")
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except TelegramAPIError:
        pass
    await cb.message.answer("⛔ کد هدیه غیرفعال شد.")


@admin_router.message(AdminFlow.waiting)
async def admin_input(message: Message, state: FSMContext):
    action = (await state.get_data()).get("action")
    if action == "restore":
        if not message.document:
            await message.answer("❌ لطفاً فایل بکاپ JSON را به صورت Document بفرستید. (برای لغو: /cancel)")
            return
        await state.clear()
        try:
            buf = io.BytesIO()
            await bot.download(message.document, destination=buf)
            buf.seek(0)
            payload = json.loads(buf.read().decode("utf-8"))
            counts = restore_backup(payload)
            summary = "\n".join(f"• {t}: {n}" for t, n in counts.items())
            await message.answer(f"✅ بازگردانی با موفقیت انجام شد.\n\n{summary}")
        except Exception as e:  # noqa: BLE001
            log.exception("restore failed")
            await message.answer(f"❌ خطا در بازگردانی بکاپ: {esc(e)}")
        return

    await state.clear()
    text = (message.text or "").strip()
    if not text:
        await message.answer("❌ ورودی معتبر نیست. دوباره از پنل اقدام کنید.")
        return

    if action == "broadcast":
        if not message.text:
            await message.answer("❌ فقط متن پشتیبانی می‌شود.")
            return
        body = message.html_text
        ok = fail = 0
        for r in q("SELECT id FROM users WHERE banned=0"):
            try:
                await bot.send_message(r["id"], body)
                ok += 1
            except TelegramAPIError:
                fail += 1
            await asyncio.sleep(0.05)
        await message.answer(f"📢 ارسال انجام شد.\n✅ موفق: {ok}\n❌ ناموفق: {fail}")

    elif action == "add_channel":
        chat = text.split()[0]
        if not valid_chat(chat):
            await message.answer("❌ آیدی کانال نامعتبر است. مثال: -1001234567890 یا @channel")
            return
        ok, title, link, err = await prepare_chat(chat)
        if not ok:
            await message.answer(channel_error_text(err))
            return
        ex(
            "INSERT INTO channels(chat, title, link) VALUES(?, ?, ?) ON CONFLICT(chat) "
            "DO UPDATE SET title=excluded.title, link=excluded.link",
            (chat, title, link),
        )
        await message.answer(f"✅ کانال «{esc(title)}» به لیست جوین اجباری اضافه شد.\n🔗 {esc(link)}")

    elif action == "add_task":
        chat = text.split()[0]
        if not valid_chat(chat):
            await message.answer("❌ آیدی کانال نامعتبر است.")
            return
        ok, title, link, err = await prepare_chat(chat)
        if not ok:
            await message.answer(channel_error_text(err))
            return
        await state.set_state(AdminFlow.task_reward)
        await state.update_data(chat=chat, title=title, link=link)
        await message.answer(
            f"✅ کانال «{esc(title)}» شناسایی شد.\n"
            "حالا مقدار پاداش توکن دارک این تسک را بفرستید (عدد):"
        )

    elif action == "gh_inc":
        try:
            delta = int(float(text))
        except ValueError:
            await message.answer("❌ عدد نامعتبر است.")
            return
        if delta <= 0:
            await message.answer("❌ عدد باید مثبت باشد.")
            return
        new_val = int(setting_float("ref_reward_gh")) + delta
        set_setting("ref_reward_gh", new_val)
        await message.answer(f"✅ پاداش GH هر زیرمجموعه اکنون <b>{new_val}</b> GH است.")

    elif action in ("ref_dark", "ref_gh", "min_wd"):
        try:
            value = float(text)
        except ValueError:
            await message.answer("❌ عدد نامعتبر است.")
            return
        if value < 0:
            await message.answer("❌ عدد نمی‌تواند منفی باشد.")
            return
        if action == "ref_gh":
            value = int(value)
        key = {"ref_dark": "ref_reward_dark", "ref_gh": "ref_reward_gh", "min_wd": "min_withdraw"}[action]
        set_setting(key, value)
        await message.answer(f"✅ تنظیم شد: <b>{fmt_num(value)}</b>")

    elif action == "user_info":
        try:
            uid = int(text)
        except ValueError:
            await message.answer("❌ آیدی نامعتبر است.")
            return
        card = user_card(uid)
        await message.answer(card or "❌ کاربری با این آیدی پیدا نشد.")

    elif action in ("bal_add", "bal_sub"):
        parts = text.split()
        try:
            uid, amount = int(parts[0]), float(parts[1])
        except (ValueError, IndexError):
            await message.answer("❌ فرمت نامعتبر است. مثال: 123456 500")
            return
        if not get_user(uid) or amount <= 0:
            await message.answer("❌ کاربر پیدا نشد یا مقدار نامعتبر است.")
            return
        if action == "bal_add":
            ex("UPDATE users SET balance=balance+? WHERE id=?", (amount, uid))
            change = f"+{fmt_num(amount)}"
        else:
            ex("UPDATE users SET balance=MAX(0, balance-?) WHERE id=?", (amount, uid))
            change = f"-{fmt_num(amount)}"
        u = get_user(uid)
        await safe_send(uid, tr(u["lang"], "bal_notice", change=change))
        await message.answer(f"✅ انجام شد. موجودی جدید کاربر: <b>{fmt_num(u['balance'])} DARK</b>")

    elif action == "ban":
        try:
            uid = int(text)
        except ValueError:
            await message.answer("❌ آیدی نامعتبر است.")
            return
        u = get_user(uid)
        if not u:
            await message.answer("❌ کاربری با این آیدی پیدا نشد.")
            return
        new = 0 if u["banned"] else 1
        ex("UPDATE users SET banned=? WHERE id=?", (new, uid))
        await message.answer("🚫 کاربر بن شد." if new else "✅ کاربر آزاد شد.")

    else:
        await message.answer("❌ عملیات ناشناخته. دوباره از پنل انتخاب کنید.")


# =============================== WEB APP (MINI APP API) ===============================
def verify_init_data(init_data):
    """Validate Telegram WebApp initData (HMAC-SHA256 with bot token)."""
    if not init_data:
        return None
    try:
        parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    except Exception:  # noqa: BLE001
        return None
    received = parsed.pop("hash", None)
    if not received:
        return None
    check = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, received):
        return None
    try:
        if time.time() - int(parsed.get("auth_date", "0")) > 86400:
            return None
        return json.loads(parsed.get("user", "{}"))
    except Exception:  # noqa: BLE001
        return None


def require_user(request, need_verified=True):
    tg = verify_init_data(request.headers.get("X-Init-Data", ""))
    if not tg or "id" not in tg:
        raise MiniError("unauthorized", 401)
    uid = int(tg["id"])
    u = get_user(uid)
    if not u:
        raise MiniError("unregistered", 403)
    if u["banned"]:
        raise MiniError("banned", 403)
    if setting("maintenance") == "1" and uid != ADMIN_ID:
        raise MiniError("maintenance", 503)
    if need_verified and not u["verified"]:
        raise MiniError("verify", 403, lang=u["lang"])
    return uid


async def read_json(request):
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def api_wrap(fn):
    async def inner(request):
        try:
            data = await fn(request)
            return web.json_response({"ok": True, **data})
        except MiniError as e:
            return web.json_response(
                {"ok": False, "error": e.code, "bot_username": BOT_USERNAME, **e.extra},
                status=e.status,
            )
        except Exception:  # noqa: BLE001
            log.exception("API error")
            return web.json_response({"ok": False, "error": "server"}, status=500)

    return inner


@api_wrap
async def api_me(request):
    uid = require_user(request)
    return me_payload(uid)


@api_wrap
async def api_lang(request):
    uid = require_user(request, need_verified=False)
    body = await read_json(request)
    lang = body.get("lang")
    if lang not in ("en", "fa"):
        raise MiniError("bad_request")
    ex("UPDATE users SET lang=? WHERE id=?", (lang, uid))
    return {"lang": lang}


@api_wrap
async def api_miner_start(request):
    uid = require_user(request)
    start_miner(uid)
    await credit_referral(uid)  # referral is registered when verified user starts the miner
    u = get_user(uid)
    return {"miner": miner_payload(u), "balance": round(u["balance"], 8), "gh": u["gh"]}


@api_wrap
async def api_miner_claim(request):
    uid = require_user(request)
    amount = claim_miner(uid)
    log_activity(uid, "claim", amount, "")
    u = get_user(uid)
    return {"claimed": amount, "balance": round(u["balance"], 8), "miner": miner_payload(u)}


@api_wrap
async def api_wallet(request):
    uid = require_user(request)
    body = await read_json(request)
    addr = str(body.get("address", "")).strip()
    if not re.fullmatch(r"[A-Za-z0-9:_.\-]{8,128}", addr):
        raise MiniError("invalid_wallet")
    set_wallet(uid, addr)
    return {"wallet": addr}


@api_wrap
async def api_withdraw(request):
    uid = require_user(request)
    body = await read_json(request)
    try:
        amount = round(float(body.get("amount")), 4)
    except (TypeError, ValueError):
        raise MiniError("bad_amount")
    if amount <= 0:
        raise MiniError("bad_amount")
    wid = create_withdrawal(uid, amount)
    log_activity(uid, "withdraw", amount, f"#{wid}")
    u = get_user(uid)
    await notify_admin_withdrawal(wid)
    await safe_send(uid, tr(u["lang"], "wd_received", id=wid, amount=fmt_num(amount)))
    return {"id": wid, "balance": round(u["balance"], 8)}


@api_wrap
async def api_withdrawals(request):
    uid = require_user(request)
    rows = q(
        "SELECT id, amount, wallet, status, created_at FROM withdrawals WHERE user_id=? ORDER BY id DESC LIMIT 15",
        (uid,),
    )
    return {"items": [dict(r) for r in rows]}


@api_wrap
async def api_referrals(request):
    uid = require_user(request)
    rows = q(
        "SELECT first_name, username, created_at, referral_credited FROM users "
        "WHERE referred_by=? ORDER BY created_at DESC LIMIT 100",
        (uid,),
    )
    items = [
        {
            "name": r["first_name"] or "User",
            "username": r["username"] or "",
            "created_at": r["created_at"],
            "credited": bool(r["referral_credited"]),
        }
        for r in rows
    ]
    return {"items": items}


@api_wrap
async def api_daily_claim(request):
    uid = require_user(request)
    reward = claim_daily(uid)
    log_activity(uid, "daily", reward, "")
    u = get_user(uid)
    return {"reward": reward, "balance": round(u["balance"], 8), "daily": daily_payload(u)}


@api_wrap
async def api_tasks(request):
    uid = require_user(request)
    rows = q(
        "SELECT t.id, t.title, t.link, t.reward, "
        "(SELECT COUNT(*) FROM task_done d WHERE d.task_id=t.id AND d.user_id=?) AS done "
        "FROM tasks t WHERE t.active=1 ORDER BY t.id",
        (uid,),
    )
    u = get_user(uid)
    wallet_done = bool(q1("SELECT 1 FROM task_done WHERE user_id=? AND task_id=0", (uid,)))
    items = [{
        "id": 0,
        "kind": "wallet",
        "title": "",
        "link": "",
        "reward": WALLET_TASK_GH,
        "done": wallet_done,
        "can_claim": bool(u["wallet"]) and not wallet_done,
    }]
    items += [
        {"id": r["id"], "kind": "channel", "title": r["title"], "link": r["link"],
         "reward": r["reward"], "done": bool(r["done"]), "can_claim": False}
        for r in rows
    ]
    credited = scalar("SELECT COUNT(*) FROM users WHERE referred_by=? AND referral_credited=1", (uid,))
    for i, (need, reward) in enumerate(REF_MILESTONES):
        tid = milestone_task_id(i)
        done = bool(q1("SELECT 1 FROM task_done WHERE user_id=? AND task_id=?", (uid, tid)))
        items.append({
            "id": tid,
            "kind": "referral",
            "title": "",
            "link": "",
            "reward": reward,
            "need": need,
            "progress": min(credited, need),
            "done": done,
            "can_claim": credited >= need and not done,
        })
    return {"tasks": items, "has_wallet": bool(u["wallet"])}


@api_wrap
async def api_tasks_check(request):
    uid = require_user(request)
    body = await read_json(request)
    try:
        tid = int(body.get("task_id"))
    except (TypeError, ValueError):
        raise MiniError("bad_request")
    t = q1("SELECT * FROM tasks WHERE id=? AND active=1", (tid,))
    if not t:
        raise MiniError("task_not_found", 404)
    if q1("SELECT 1 FROM task_done WHERE user_id=? AND task_id=?", (uid, tid)):
        raise MiniError("already_done")
    res = await membership(t["chat"], uid)
    if res == "error":
        raise MiniError("check_failed")
    if res != "member":
        raise MiniError("not_member")
    ex("INSERT OR IGNORE INTO task_done(user_id, task_id) VALUES(?, ?)", (uid, tid))
    ex("UPDATE users SET balance=balance+? WHERE id=?", (t["reward"], uid))
    u = get_user(uid)
    return {"reward": t["reward"], "balance": round(u["balance"], 8)}


@api_wrap
async def api_wallet_task(request):
    uid = require_user(request)
    gh = claim_wallet_task(uid)
    u = get_user(uid)
    return {"gh": gh, "gh_total": u["gh"]}


@api_wrap
async def api_activity(request):
    uid = require_user(request)
    rows = q(
        "SELECT kind, amount, note, created_at FROM activity WHERE user_id=? ORDER BY id DESC LIMIT 40",
        (uid,),
    )
    return {"items": [dict(r) for r in rows]}


@api_wrap
async def api_leaderboard(request):
    require_user(request)
    refs = q(
        "SELECT u.first_name, COUNT(c.id) AS cnt FROM users c JOIN users u ON u.id=c.referred_by "
        "WHERE c.referral_credited=1 GROUP BY u.id ORDER BY cnt DESC LIMIT 10"
    )
    miners = q("SELECT first_name, gh FROM users WHERE banned=0 ORDER BY gh DESC, id ASC LIMIT 10")
    return {
        "referrers": [{"name": r["first_name"] or "User", "count": r["cnt"]} for r in refs],
        "miners": [{"name": r["first_name"] or "User", "gh": r["gh"]} for r in miners],
    }


@api_wrap
async def api_network(request):
    require_user(request)
    now = time.time()
    return {
        "users": scalar("SELECT COUNT(*) FROM users"),
        "verified": scalar("SELECT COUNT(*) FROM users WHERE verified=1"),
        "miners": scalar("SELECT COUNT(*) FROM users WHERE miner_on=1 AND cycle_start + ? > ?", (CYCLE_SECONDS, now)),
        "total_gh": scalar("SELECT COALESCE(SUM(gh),0) FROM users"),
        "total_balance": round(scalar("SELECT COALESCE(SUM(balance),0) FROM users"), 4),
        "paid": round(scalar("SELECT COALESCE(SUM(amount),0) FROM withdrawals WHERE status='done'"), 4),
    }


@api_wrap
async def api_gift_redeem(request):
    uid = require_user(request)
    body = await read_json(request)
    rtype, amount = redeem_gift(uid, body.get("code"))
    u = get_user(uid)
    return {
        "reward_type": rtype,
        "amount": amount,
        "balance": round(u["balance"], 8),
        "gh": u["gh"],
    }


@api_wrap
async def api_milestone_claim(request):
    uid = require_user(request)
    body = await read_json(request)
    try:
        tid = int(body.get("task_id"))
    except (TypeError, ValueError):
        raise MiniError("bad_request")
    reward = claim_milestone(uid, tid)
    u = get_user(uid)
    return {"reward": reward, "gh_total": u["gh"]}


@api_wrap
async def api_box_open(request):
    uid = require_user(request)
    body = await read_json(request)
    return open_box(uid, str(body.get("box", "")))


async def index(request):
    try:
        with open(os.path.join(BASE_DIR, "index.html"), encoding="utf-8") as f:
            content = f.read()
    except FileNotFoundError:
        content = "<h3>index.html not found</h3>"
    return web.Response(text=content, content_type="text/html", headers={"Cache-Control": "no-store"})


async def health(request):
    return web.json_response({"status": "ok", "time": time.time()})


def build_web():
    app = web.Application(client_max_size=20 * 1024 * 1024)
    app.router.add_get("/", index)
    app.router.add_get("/health", health)
    app.router.add_get("/api/me", api_me)
    app.router.add_post("/api/lang", api_lang)
    app.router.add_post("/api/miner/start", api_miner_start)
    app.router.add_post("/api/miner/claim", api_miner_claim)
    app.router.add_post("/api/wallet", api_wallet)
    app.router.add_post("/api/withdraw", api_withdraw)
    app.router.add_get("/api/withdrawals", api_withdrawals)
    app.router.add_get("/api/referrals", api_referrals)
    app.router.add_get("/api/tasks", api_tasks)
    app.router.add_post("/api/tasks/check", api_tasks_check)
    app.router.add_post("/api/daily/claim", api_daily_claim)
    app.router.add_post("/api/tasks/wallet/claim", api_wallet_task)
    app.router.add_get("/api/activity", api_activity)
    app.router.add_get("/api/leaderboard", api_leaderboard)
    app.router.add_get("/api/network", api_network)
    app.router.add_post("/api/gift/redeem", api_gift_redeem)
    app.router.add_post("/api/tasks/referral/claim", api_milestone_claim)
    app.router.add_post("/api/box/open", api_box_open)
    return app


# =============================== BACKGROUND JOBS ===============================
async def backup_loop():
    while True:
        await asyncio.sleep(BACKUP_INTERVAL)
        try:
            await send_backup(ADMIN_ID, "خودکار (هر ۱۲ ساعت)")
            log.info("automatic backup sent to admin")
        except Exception:  # noqa: BLE001
            log.exception("automatic backup failed")


async def ping_loop(session):
    await asyncio.sleep(30)
    while True:
        if SELF_URL:
            try:
                async with session.get(f"{SELF_URL}/health") as r:
                    log.info("keep-alive ping -> %s", r.status)
            except Exception as e:  # noqa: BLE001
                log.warning("keep-alive ping failed: %s", e)
        await asyncio.sleep(PING_INTERVAL)


dp.include_router(admin_router)
dp.include_router(router)


async def main():
    global BOT_USERNAME
    init_db()
    me = await bot.get_me()
    BOT_USERNAME = me.username or ""
    log.info("Bot @%s is starting | admin=%s | webapp=%s", BOT_USERNAME, ADMIN_ID, WEBAPP_URL or "-")

    session = ClientSession(timeout=ClientTimeout(total=20))
    runner = web.AppRunner(build_web())
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("HTTP server listening on port %s", PORT)

    asyncio.create_task(backup_loop())
    asyncio.create_task(ping_loop(session))
    asyncio.create_task(miner_watch_loop())

    await bot.delete_webhook(drop_pending_updates=True)
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await session.close()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
