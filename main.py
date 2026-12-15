#!/usr/bin/env python3
"""
Dark Airdrop (ایردراپ دارک) - All-in-One Telegram Bot + Mini App Server for Render.com
======================================================================================
3-File Deployment Pack:
  1. main.py          (Telegram Bot + aiohttp REST API + 20-Feature Admin + 5m Keep-Alive + 12h Auto Backup)
  2. webapp.html      (Dark Futuristic Bilingual Telegram Mini App - 4 Tabs + Gates)
  3. requirements.txt (Dependencies)

Required Render Environment Variables:
  BOT_TOKEN            -> Your Telegram Bot Token from @BotFather (rotate if previously shared)
  ADMIN_ID             -> 8248647747
  RENDER_EXTERNAL_URL  -> Auto-set by Render (or paste your https://your-app.onrender.com URL)
  PORT                 -> Auto-set by Render (defaults to 10000)
"""

import asyncio
import csv
import hmac
import hashlib
import io
import json
import logging
import os
import random
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl

import aiohttp
import aiosqlite
from aiohttp import web
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    WebAppInfo,
    BotCommand,
    MenuButtonWebApp,
)
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("DarkAirdrop")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip().strip('"').strip("'")
ADMIN_ID = int(os.environ.get("ADMIN_ID", "8248647747"))
PORT = int(os.environ.get("PORT", "10000"))
APP_URL = (os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("WEBAPP_URL") or "").rstrip("/")
DB_PATH = os.environ.get("DB_PATH", "dark_airdrop.db")
BASE_DIR = Path(__file__).parent

TON_FRIENDLY_RE = re.compile(r"^(EQ|UQ|kQ|0Q)[A-Za-z0-9_-]{46}$")
TON_RAW_RE = re.compile(r"^(0|-1):[a-fA-F0-9]{64}$")

REFERRAL_MILESTONES = [
    (3, 5),
    (5, 10),
    (10, 20),
    (20, 30),
    (50, 100),
    (500, 1000),
]

LUCKY_BOXES = {
    "free": {
        "cost": 0,
        "pool": [0] * 45 + [200, 300, 500, 800, 1000],  # 50 items exact
        "title_fa": "باکس شانسی رایگان",
        "title_en": "Free Lucky Box",
    },
    "dark_100": {
        "cost": 100,
        "pool": [0] * 30 + [50] * 20,  # 50 items exact
        "title_fa": "باکس دارک",
        "title_en": "Dark Box",
    },
    "gold_500": {
        "cost": 500,
        "pool": [0] * 20 + [60] * 10 + [100] * 10 + [150] * 5 + [200] * 3 + [500] * 2,  # 50 items exact
        "title_fa": "باکس طلایی",
        "title_en": "Golden Box",
    },
}

BIDI_RE = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff\s]+")


def normalize_channel(raw: str) -> tuple[str, str, bool]:
    """Accepts @user, user, https://t.me/user, t.me/user, or -1001234567890."""
    s = BIDI_RE.sub("", raw or "")
    s = re.sub(r"^https?://(t\.me|telegram\.me)/", "", s, flags=re.I)
    s = re.sub(r"^(t\.me|telegram\.me)/", "", s, flags=re.I)
    s = s.split("?")[0].rstrip("/")
    if re.match(r"^-100\d+$", s) or re.match(r"^-?\d{7,}$", s):
        cid = s if s.startswith("-100") else (s if s.startswith("-") else f"-100{s}")
        return cid, f"https://t.me/c/{cid.removeprefix('-100')}", True
    handle = s.lstrip("@")
    return f"@{handle}", f"https://t.me/{handle}", False


async def resolve_chat_info(bot, raw_input: str) -> dict:
    ident, fallback_url, is_num = normalize_channel(raw_input)
    title = ident.lstrip("@")
    chat_id_str = ident if is_num else ""
    invite_url = fallback_url
    try:
        target = int(ident) if is_num else ident
        chat = await bot.get_chat(chat_id=target)
        if chat:
            title = chat.title or title
            chat_id_str = str(chat.id)
            if chat.username:
                ident = f"@{chat.username}"
                invite_url = f"https://t.me/{chat.username}"
            elif getattr(chat, "invite_link", None):
                invite_url = chat.invite_link
    except Exception as e:
        logger.warning("get_chat lookup failed for %s: %s", ident, e)
    return {
        "username": ident,
        "chat_id": chat_id_str,
        "title": title,
        "invite_url": invite_url,
    }

DEFAULT_CONFIG = {
    "bot_name": "Dark Token",
    "bot_name_fa": "دارک توکن",
    "mining_rate_per_gh": "1",
    "starting_gh": "1",
    "cycle_hours": "24",
    "ref_reward_dark": "100",
    "ref_reward_gh": "3",
    "wallet_task_reward_gh": "10",
    "min_withdrawal": "1000",
    "daily_rewards": "[5, 8, 15, 20, 30, 40, 50]",
    "welcome_msg_fa": "🔥 به دارک توکن خوش آمدید!\n\nبرای شروع استخراج، دریافت پاداش روزانه، باز کردن باکس شانسی و دعوت از دوستان، وارد مینی اپ شوید یا به جامعه ما بپیوندید:",
    "welcome_msg_en": "🔥 Welcome to Dark Token!\n\nLaunch the Mini App to mine DARK, claim daily streaks, open Lucky Boxes, and invite friends — or join our community below:",
    "community_url": "https://t.me/DarkTokenCommunity",
    "force_join_enabled": "1",
    "captcha_enabled": "1",
    "maintenance_mode": "0",
    "maintenance_msg": "ربات در حال بروزرسانی است / Bot under maintenance.",
    "backup_hours": "12",
    "keepalive_count": "0",
    "last_backup_ts": "0",
}

ADMIN_INPUT_STATE: dict[int, str] = {}
ADMIN_DRAFT: dict[int, dict] = {}
BOT_USERNAME = "DarkAirdropBot"


def now_ts() -> float:
    return time.time()


def valid_ton_wallet(addr: str) -> bool:
    addr = (addr or "").strip()
    return bool(TON_FRIENDLY_RE.match(addr) or TON_RAW_RE.match(addr))


def make_captcha():
    op = random.choice(["+", "-", "×"])
    if op == "+":
        a, b = random.randint(3, 22), random.randint(2, 16)
        return f"{a} + {b} = ?", a + b
    if op == "-":
        a, b = random.randint(10, 29), random.randint(1, 9)
        return f"{a} - {b} = ?", a - b
    a, b = random.randint(2, 9), random.randint(2, 8)
    return f"{a} × {b} = ?", a * b


def verify_webapp_init_data(init_data: str) -> dict | None:
    if not init_data or not BOT_TOKEN:
        return None
    try:
        params = dict(parse_qsl(init_data, keep_blank_values=True))
        hash_val = params.pop("hash", None)
        if not hash_val:
            return None
        data_check = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, hash_val):
            return None
        return json.loads(params["user"]) if "user" in params else None
    except Exception:
        return None


# ============================================================
# DATABASE LAYER (SQLite via aiosqlite)
# ============================================================
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript(
            """
            CREATE TABLE IF NOT EXISTS config (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS users (
                tg_id INTEGER PRIMARY KEY,
                first_name TEXT DEFAULT 'User',
                username TEXT DEFAULT '',
                language TEXT DEFAULT '',
                ref_code TEXT UNIQUE,
                referred_by INTEGER,
                balance_dark REAL DEFAULT 0,
                total_mined REAL DEFAULT 0,
                total_withdrawn REAL DEFAULT 0,
                gh_power REAL DEFAULT 1,
                miner_active INTEGER DEFAULT 0,
                miner_started_at REAL DEFAULT 0,
                channels_verified INTEGER DEFAULT 0,
                captcha_verified INTEGER DEFAULT 0,
                captcha_q TEXT DEFAULT '',
                captcha_a INTEGER DEFAULT 0,
                miner_ever_started INTEGER DEFAULT 0,
                ref_awarded INTEGER DEFAULT 0,
                streak_day INTEGER DEFAULT 0,
                last_checkin_at REAL DEFAULT 0,
                ton_wallet TEXT DEFAULT '',
                is_banned INTEGER DEFAULT 0,
                created_at REAL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS forced_channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title_fa TEXT NOT NULL,
                title_en TEXT NOT NULL,
                username TEXT NOT NULL,
                invite_url TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title_fa TEXT NOT NULL,
                title_en TEXT NOT NULL,
                channel_username TEXT DEFAULT '',
                target_url TEXT NOT NULL,
                reward_dark REAL NOT NULL,
                requires_check INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS task_claims (
                user_tg_id INTEGER,
                task_id INTEGER,
                claimed_at REAL,
                PRIMARY KEY (user_tg_id, task_id)
            );
            CREATE TABLE IF NOT EXISTS withdrawals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_tg_id INTEGER NOT NULL,
                amount_dark REAL NOT NULL,
                ton_wallet TEXT NOT NULL,
                status TEXT DEFAULT 'pending',
                created_at REAL NOT NULL,
                processed_at REAL
            );
            """
        )
        await db.executescript(
            """
            CREATE TABLE IF NOT EXISTS gift_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT UNIQUE NOT NULL,
                reward_type TEXT NOT NULL DEFAULT 'dark',
                reward_amount REAL NOT NULL,
                max_uses INTEGER NOT NULL DEFAULT 100,
                used_count INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at REAL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS gift_code_claims (
                user_tg_id INTEGER,
                gift_code_id INTEGER,
                claimed_at REAL,
                PRIMARY KEY (user_tg_id, gift_code_id)
            );
            CREATE TABLE IF NOT EXISTS ref_milestone_claims (
                user_tg_id INTEGER,
                target_refs INTEGER,
                reward_gh REAL,
                claimed_at REAL,
                PRIMARY KEY (user_tg_id, target_refs)
            );
            CREATE TABLE IF NOT EXISTS lucky_box_opens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_tg_id INTEGER NOT NULL,
                box_type TEXT NOT NULL,
                cost_dark REAL DEFAULT 0,
                reward_gh REAL DEFAULT 0,
                is_empty INTEGER DEFAULT 1,
                slot_index INTEGER DEFAULT 0,
                opened_at REAL NOT NULL
            );
            """
        )
        # Safe schema upgrades for existing Render SQLite DBs (preserves all user data)
        for col_sql in [
            "ALTER TABLE users ADD COLUMN ton_wallet_locked_at REAL DEFAULT 0",
            "ALTER TABLE users ADD COLUMN wallet_task_claimed INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN miner_full_notified INTEGER DEFAULT 0",
            "ALTER TABLE users ADD COLUMN last_free_box_at REAL DEFAULT 0",
            "ALTER TABLE forced_channels ADD COLUMN chat_id TEXT DEFAULT ''",
            "ALTER TABLE tasks ADD COLUMN chat_id TEXT DEFAULT ''",
        ]:
            try:
                await db.execute(col_sql)
            except Exception:
                pass
        for k, v in DEFAULT_CONFIG.items():
            await db.execute("INSERT OR IGNORE INTO config (key, value) VALUES (?, ?)", (k, v))
        # Upgrade default ref rewards only once if still untouched at old 50/1 values
        await db.execute(
            "INSERT OR IGNORE INTO config (key, value) VALUES ('ref_v2_migrated', '0')"
        )
        cur_m = await db.execute("SELECT value FROM config WHERE key='ref_v2_migrated'")
        m_row = await cur_m.fetchone()
        if m_row and m_row[0] == "0":
            await db.execute("UPDATE config SET value='100' WHERE key='ref_reward_dark' AND value='50'")
            await db.execute("UPDATE config SET value='3' WHERE key='ref_reward_gh' AND value='1'")
            await db.execute("UPDATE config SET value='1' WHERE key='ref_v2_migrated'")
        await db.commit()


async def get_cfg() -> dict:
    async with aiosqlite.connect(DB_PATH) as db:
        rows = await db.execute_fetchall("SELECT key, value FROM config")
        return {k: v for k, v in rows}


async def set_cfg(key: str, value: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO config (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )
        await db.commit()


async def get_or_create_user(tg_id: int, first_name="User", username="", ref_code_param=""):
    cfg = await get_cfg()
    start_gh = float(cfg.get("starting_gh", "1"))
    tg_id = int(tg_id)
    safe_name = (first_name or "User")[:64]
    safe_user = (username or "")[:64]
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM users WHERE tg_id=?", (tg_id,))
        row = await cur.fetchone()
        if row:
            # Keep user's display name/username fresh
            if (safe_name and row["first_name"] != safe_name) or (safe_user != (row["username"] or "")):
                await db.execute(
                    "UPDATE users SET first_name=?, username=? WHERE tg_id=?",
                    (safe_name, safe_user, tg_id),
                )
                await db.commit()
                cur = await db.execute("SELECT * FROM users WHERE tg_id=?", (tg_id,))
                row = await cur.fetchone()
            return dict(row)

        # Robust referral lookup: supports ref_123, ref_DK123, DK123, 123, lowercase/whitespace
        ref_by = None
        if ref_code_param:
            raw_ref = BIDI_RE.sub("", str(ref_code_param))
            clean = re.sub(r"^ref_", "", raw_ref, flags=re.I).strip()
            numeric_part = re.sub(r"^DK", "", clean, flags=re.I).strip()
            rcur = await db.execute(
                "SELECT tg_id FROM users WHERE UPPER(ref_code)=UPPER(?) OR UPPER(ref_code)=UPPER(?) OR CAST(tg_id AS TEXT)=?",
                (clean, f"DK{numeric_part}", numeric_part),
            )
            rrow = await rcur.fetchone()
            if rrow and int(rrow["tg_id"]) != tg_id:
                ref_by = int(rrow["tg_id"])
                logger.info("New referral start: user=%s referred_by=%s (param=%s)", tg_id, ref_by, ref_code_param)
            else:
                logger.info("Referral param not matched or self-ref: user=%s param=%s", tg_id, ref_code_param)

        my_code = f"DK{tg_id}"
        await db.execute(
            """INSERT OR IGNORE INTO users
               (tg_id, first_name, username, ref_code, referred_by, gh_power, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (tg_id, safe_name, safe_user, my_code, ref_by, start_gh, now_ts()),
        )
        await db.commit()
        cur = await db.execute("SELECT * FROM users WHERE tg_id=?", (tg_id,))
        created = await cur.fetchone()
        return dict(created)


async def build_backup_json() -> tuple[str, int, float]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        data = {}
        for tbl in ["config", "users", "forced_channels", "tasks", "task_claims", "withdrawals", "gift_codes", "gift_code_claims", "ref_milestone_claims", "lucky_box_opens"]:
            rows = await db.execute_fetchall(f"SELECT * FROM {tbl}")
            data[tbl] = [dict(r) for r in rows]
        payload = {
            "version": "1.1.0",
            "app": "DarkToken",
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "data": data,
        }
        user_count = len(data["users"])
        supply = sum(float(u.get("balance_dark") or 0) for u in data["users"])
        return json.dumps(payload, ensure_ascii=False, indent=2), user_count, supply


async def restore_backup_json(raw_json: str) -> dict:
    payload = json.loads(raw_json)
    data = payload.get("data", {})
    if "users" not in data:
        raise ValueError("Invalid backup JSON structure")

    async with aiosqlite.connect(DB_PATH) as db:
        for tbl in ["lucky_box_opens", "gift_code_claims", "ref_milestone_claims", "task_claims", "withdrawals", "gift_codes", "tasks", "forced_channels", "users", "config"]:
            await db.execute(f"DELETE FROM {tbl}")
        for tbl in ["config", "users", "forced_channels", "tasks", "task_claims", "withdrawals", "gift_codes", "gift_code_claims", "ref_milestone_claims", "lucky_box_opens"]:
            rows = data.get(tbl, [])
            if not rows:
                continue
            cols = list(rows[0].keys())
            placeholders = ",".join(["?"] * len(cols))
            col_sql = ",".join(cols)
            for r in rows:
                await db.execute(
                    f"INSERT INTO {tbl} ({col_sql}) VALUES ({placeholders})",
                    [r.get(c) for c in cols],
                )
        await db.commit()
    return {
        "users": len(data.get("users", [])),
        "channels": len(data.get("forced_channels", [])),
        "tasks": len(data.get("tasks", [])),
        "withdrawals": len(data.get("withdrawals", [])),
    }


async def check_user_in_channel(bot, channel_identifier: str, user_id: int, fallback_chat_id: str = "") -> tuple[bool, str]:
    """Robust membership verification handling usernames, t.me URLs, -100 IDs, bidi marks, and Enums."""
    candidates: list[str | int] = []
    if fallback_chat_id:
        fc = BIDI_RE.sub("", str(fallback_chat_id))
        if re.match(r"^-?\d+$", fc):
            candidates.append(int(fc))
        elif fc:
            candidates.append(fc)

    norm, _url, is_num = normalize_channel(channel_identifier)
    cand = int(norm) if is_num else norm
    if cand not in candidates:
        candidates.append(cand)

    last_err = ""
    for target in candidates:
        try:
            member = await bot.get_chat_member(chat_id=target, user_id=int(user_id))
            raw_status = getattr(member, "status", "")
            status_str = str(getattr(raw_status, "value", raw_status)).lower()
            logger.info("getChatMember OK: chat=%s user=%s status=%s is_member=%s", target, user_id, status_str, getattr(member, "is_member", None))
            if status_str in ("creator", "owner", "administrator", "member"):
                return True, ""
            if status_str == "restricted":
                return bool(getattr(member, "is_member", True)), ""
            return False, ""
        except Exception as e:
            last_err = str(e)
            logger.warning("getChatMember failed: chat=%s user=%s err=%s", target, user_id, e)
    return False, last_err


def compute_miner(user: dict, cfg: dict) -> dict:
    rate_per_gh = float(cfg.get("mining_rate_per_gh", "1"))
    cycle_sec = float(cfg.get("cycle_hours", "24")) * 3600.0
    gh = float(user.get("gh_power") or 1)
    cap = gh * rate_per_gh
    started = float(user.get("miner_started_at") or 0)
    active_flag = bool(user.get("miner_active"))
    if started <= 0:
        return {
            "active": False,
            "is_full": False,
            "mined": 0.0,
            "capacity": cap,
            "remaining": cycle_sec,
            "progress": 0.0,
        }
    elapsed = max(0.0, now_ts() - started)
    is_full = elapsed >= cycle_sec
    clamped = min(elapsed, cycle_sec)
    mined = cap * (clamped / cycle_sec)
    return {
        "active": active_flag and not is_full,
        "is_full": is_full,
        "mined": mined,
        "capacity": cap,
        "remaining": max(0.0, cycle_sec - clamped),
        "progress": min(100.0, (clamped / cycle_sec) * 100.0),
    }


# ============================================================
# TELEGRAM BOT HANDLERS (/start, /app, language once, Mini App + Community, /admin paginated)
# ============================================================
def build_home_markup_and_text(lang: str, cfg: dict) -> tuple[str, InlineKeyboardMarkup]:
    """Returns admin-configurable welcome message + Launch Mini App & Community buttons."""
    lang = "en" if lang == "en" else "fa"
    if lang == "fa":
        text = cfg.get("welcome_msg_fa") or DEFAULT_CONFIG["welcome_msg_fa"]
        app_label = "🚀 ورود به مینی اپ"
        comm_label = "🌐 جامعه"
    else:
        text = cfg.get("welcome_msg_en") or DEFAULT_CONFIG["welcome_msg_en"]
        app_label = "🚀 Launch Mini App"
        comm_label = "🌐 Community"

    comm_url = (cfg.get("community_url") or DEFAULT_CONFIG["community_url"]).strip()
    if comm_url.startswith("@"):
        comm_url = f"https://t.me/{comm_url.lstrip('@')}"
    elif not comm_url.startswith("http"):
        comm_url = f"https://t.me/{comm_url}"

    # Telegram strictly requires HTTPS for WebAppInfo URLs; fallback safely if unset
    if APP_URL and APP_URL.startswith("https://"):
        app_btn = InlineKeyboardButton(app_label, web_app=WebAppInfo(url=f"{APP_URL}?lang={lang}"))
    elif APP_URL and APP_URL.startswith("http://"):
        app_btn = InlineKeyboardButton(app_label, url=f"{APP_URL}?lang={lang}")
    else:
        app_btn = InlineKeyboardButton(app_label, callback_data="no_url_warn")

    kb = InlineKeyboardMarkup(
        [
            [app_btn],
            [InlineKeyboardButton(comm_label, url=comm_url)],
        ]
    )
    return text, kb


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        tg_user = update.effective_user
        msg = update.effective_message
        if not tg_user or not msg:
            return

        # Parse referral parameter from context.args OR raw command text
        ref_param = ""
        if context.args:
            ref_param = context.args[0]
        elif msg.text and " " in msg.text:
            ref_param = msg.text.split(None, 1)[1].strip()

        logger.info("/start received from tg_id=%s ref_param=%r", tg_user.id, ref_param)
        user = await get_or_create_user(
            tg_user.id,
            tg_user.first_name or "User",
            tg_user.username or "",
            ref_param,
        )
        if user.get("is_banned"):
            await msg.reply_text("⛔ حساب شما مسدود شده است / Your account is banned.")
            return

        # Notify referrer gently that a friend started via their link (reward credits after gates + miner ON)
        if ref_param and user.get("referred_by") and not user.get("ref_awarded") and not user.get("language"):
            try:
                cfg_n = await get_cfg()
                await context.bot.send_message(
                    chat_id=int(user["referred_by"]),
                    text=(
                        f"👤 کاربر جدید <b>{user.get('first_name') or 'Friend'}</b> با لینک دعوت شما وارد ربات شد!\n"
                        f"⏳ به محض عضویت در کانال‌ها، حل کپچا، ثبت ولت و روشن کردن ماینر، "
                        f"<b>+{cfg_n.get('ref_reward_dark','100')} DARK و +{cfg_n.get('ref_reward_gh','3')} GH</b> دریافت می‌کنید."
                    ),
                    parse_mode="HTML",
                )
            except Exception as ne:
                logger.warning("Could not notify referrer: %s", ne)

        # FIRST-TIME ONLY language selector; subsequent /start goes directly to Welcome + Mini App + Community!
        existing_lang = (user.get("language") or "").strip()
        if existing_lang in ("fa", "en"):
            cfg = await get_cfg()
            text, kb = build_home_markup_and_text(existing_lang, cfg)
            await msg.reply_text(text, parse_mode="HTML", reply_markup=kb)
            return

        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🇮🇷 فارسی", callback_data="lang:fa"),
                    InlineKeyboardButton("🇬🇧 English", callback_data="lang:en"),
                ]
            ]
        )
        await msg.reply_text(
            "🌑 <b>دارک توکن | Dark Token</b>\n\n"
            "زبان ربات را انتخاب کنید:\n"
            "Choose the bot language:",
            parse_mode="HTML",
            reply_markup=kb,
        )
    except Exception as e:
        logger.exception("cmd_start error: %s", e)
        try:
            if update.effective_message:
                await update.effective_message.reply_text(
                    "⚠️ خطایی رخ داد، لطفا چند ثانیه دیگر دوباره /start را بزنید."
                )
        except Exception:
            pass


async def cmd_app(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tg_user = update.effective_user
    msg = update.effective_message
    if not tg_user or not msg:
        return
    user = await get_or_create_user(tg_user.id, tg_user.first_name or "User", tg_user.username or "")
    cfg = await get_cfg()
    lang = user.get("language") if user.get("language") in ("fa", "en") else "fa"
    text, kb = build_home_markup_and_text(lang, cfg)
    await msg.reply_text(text, parse_mode="HTML", reply_markup=kb)


async def send_miniapp_button(query_or_msg, lang: str, ref_code: str = ""):
    cfg = await get_cfg()
    text, kb = build_home_markup_and_text(lang, cfg)
    await query_or_msg.edit_message_text(text, parse_mode="HTML", reply_markup=kb)


def admin_keyboard(page: int = 1) -> InlineKeyboardMarkup:
    """Page 1: 20 core capabilities + Next Page. Page 2: extra capabilities + Prev Page."""
    if page == 2:
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("📝 21. متن خوش‌آمد فارسی", callback_data="adm:set_wlc_fa"),
                    InlineKeyboardButton("📝 22. متن خوش‌آمد انگلیسی", callback_data="adm:set_wlc_en"),
                ],
                [
                    InlineKeyboardButton("🌐 23. لینک دکمه جامعه", callback_data="adm:set_comm_url"),
                    InlineKeyboardButton("💼 24. پاداش ثبت ولت (GH)", callback_data="adm:set_wallet_gh"),
                ],
                [
                    InlineKeyboardButton("🎟 25. ساخت کد هدیه جدید", callback_data="adm:gc_new"),
                    InlineKeyboardButton("📋 26. مدیریت کدهای هدیه", callback_data="adm:gc_list"),
                ],
                [
                    InlineKeyboardButton("🔎 27. پروفایل کامل کاربر", callback_data="adm:user_info"),
                    InlineKeyboardButton("🔓 28. آنلاک ولت / ریست تایمر", callback_data="adm:reset_user"),
                ],
                [
                    InlineKeyboardButton("🏆 29. برترین‌ها و واریزی‌ها", callback_data="adm:top_payouts"),
                    InlineKeyboardButton("🔔 30. یادآوری ماینرهای پر", callback_data="adm:notify_full"),
                ],
                [
                    InlineKeyboardButton("➡️ صفحه قبلی (۱ از ۲)", callback_data="adm:page:1"),
                ],
            ]
        )

    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📊 1. آمار ربات", callback_data="adm:stats"),
                InlineKeyboardButton("💸 2. برداشت‌های منتظر", callback_data="adm:withdraws"),
            ],
            [
                InlineKeyboardButton("➕ 3. افزودن کانال اجباری", callback_data="adm:add_ch"),
                InlineKeyboardButton("🗑 4. حذف کانال اجباری", callback_data="adm:del_ch"),
            ],
            [
                InlineKeyboardButton("➕ 5. افزودن تسک کانال", callback_data="adm:add_task"),
                InlineKeyboardButton("🗑 6. حذف تسک", callback_data="adm:del_task"),
            ],
            [
                InlineKeyboardButton("🎁 7. پاداش زیرمجموعه DARK", callback_data="adm:set_ref_dark"),
                InlineKeyboardButton("⚡ 8. پاداش زیرمجموعه GH", callback_data="adm:set_ref_gh"),
            ],
            [
                InlineKeyboardButton("💰 9. حداقل برداشت", callback_data="adm:set_min_wd"),
                InlineKeyboardButton("⛏ 10. نرخ ماینر (1GH)", callback_data="adm:set_rate"),
            ],
            [
                InlineKeyboardButton("🚀 11. GH اولیه", callback_data="adm:set_start_gh"),
                InlineKeyboardButton("📅 12. پاداش ۷ روزه", callback_data="adm:set_daily"),
            ],
            [
                InlineKeyboardButton("👤 13. تغییر موجودی/GH کاربر", callback_data="adm:edit_user"),
                InlineKeyboardButton("🚫 14. بن / آنبن کاربر", callback_data="adm:ban_user"),
            ],
            [
                InlineKeyboardButton("📢 15. پیام همگانی", callback_data="adm:broadcast"),
                InlineKeyboardButton("🔒 16. جوین اجباری ON/OFF", callback_data="adm:tog_force"),
            ],
            [
                InlineKeyboardButton("🧮 17. کپچا ON/OFF", callback_data="adm:tog_cap"),
                InlineKeyboardButton("🛠 18. حالت تعمیرات ON/OFF", callback_data="adm:tog_maint"),
            ],
            [
                InlineKeyboardButton("📦 19. بکاپ کامل JSON", callback_data="adm:backup"),
                InlineKeyboardButton("♻️ 20. بازگردانی بکاپ / CSV", callback_data="adm:restore_info"),
            ],
            [
                InlineKeyboardButton("صفحه بعدی (۲ از ۲) ⬅️", callback_data="adm:page:2"),
            ],
        ]
    )


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    ADMIN_INPUT_STATE.pop(ADMIN_ID, None)
    cfg = await get_cfg()
    await update.effective_message.reply_text(
        f"🛡 <b>پنل مدیریت حرفه‌ای دارک توکن (۳۰ قابلیت)</b>\n"
        f"📄 صفحه ۱ از ۲ (۲۰ قابلیت اصلی)\n"
        f"💓 Keep-Alive pings: <code>{cfg.get('keepalive_count', '0')}</code> | "
        f"Auto Backup: <code>{cfg.get('backup_hours', '12')}h</code>",
        parse_mode="HTML",
        reply_markup=admin_keyboard(1),
    )


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data or ""
    uid = query.from_user.id

    if data == "no_url_warn":
        await query.answer("RENDER_EXTERNAL_URL تنظیم نشده است / URL not configured", show_alert=True)
        return

    # Language selection (only selectable on first start — after that, change inside Mini App!)
    if data.startswith("lang:"):
        lang = data.split(":")[1]
        if lang not in ("fa", "en"):
            return
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute("SELECT language FROM users WHERE tg_id=?", (uid,))
            row = await cur.fetchone()
            if row and row[0] in ("fa", "en"):
                await send_miniapp_button(query, row[0])
                return
            await db.execute("UPDATE users SET language=? WHERE tg_id=?", (lang, uid))
            await db.commit()
        await send_miniapp_button(query, lang)
        return

    # Admin-only callbacks
    if uid != ADMIN_ID:
        return

    # Withdrawal "انجام شد" / Reject inline buttons!
    if data.startswith("wd_done:") or data.startswith("wd_reject:"):
        action, wd_id_str = data.split(":")
        wd_id = int(wd_id_str)
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute("SELECT * FROM withdrawals WHERE id=?", (wd_id,))
            wd = await cur.fetchone()
            if not wd or wd["status"] != "pending":
                await query.edit_message_text("⚠️ این درخواست قبلا بررسی شده است.")
                return
            user_tg = int(wd["user_tg_id"])
            amount = float(wd["amount_dark"])
            if action == "wd_done":
                await db.execute(
                    "UPDATE withdrawals SET status='completed', processed_at=? WHERE id=?",
                    (now_ts(), wd_id),
                )
                await db.execute(
                    "UPDATE users SET total_withdrawn = total_withdrawn + ? WHERE tg_id=?",
                    (amount, user_tg),
                )
                await db.commit()
                await query.edit_message_text(f"✅ درخواست برداشت #{wd_id} ({amount} DARK) انجام شد و به کاربر اطلاع داده شد.")
                try:
                    await context.bot.send_message(
                        chat_id=user_tg,
                        text=f"✅ <b>درخواست برداشت شما واریز و انجام شد!</b>\n\nمقدار: <b>{amount} DARK</b>\nکیف پول: <code>{wd['ton_wallet']}</code>",
                        parse_mode="HTML",
                    )
                except Exception as e:
                    logger.warning("Notify user failed: %s", e)
            else:
                await db.execute(
                    "UPDATE withdrawals SET status='rejected', processed_at=? WHERE id=?",
                    (now_ts(), wd_id),
                )
                await db.execute(
                    "UPDATE users SET balance_dark = balance_dark + ? WHERE tg_id=?",
                    (amount, user_tg),
                )
                await db.commit()
                await query.edit_message_text(f"❌ درخواست #{wd_id} رد شد و {amount} DARK به موجودی کاربر بازگشت.")
                try:
                    await context.bot.send_message(
                        chat_id=user_tg,
                        text=f"❌ درخواست برداشت #{wd_id} رد شد و مبلغ {amount} DARK به موجودی شما بازگردانده شد.",
                    )
                except Exception:
                    pass
        return

    if not data.startswith("adm:"):
        return
    cmd = data.split(":", 1)[1]
    cfg = await get_cfg()

    if cmd == "page:1" or cmd == "page:2":
        pg = 2 if cmd.endswith("2") else 1
        await query.edit_message_text(
            f"🛡 <b>پنل مدیریت حرفه‌ای دارک توکن (۳۰ قابلیت)</b>\n"
            f"📄 صفحه {pg} از ۲ {'(قابلیت‌های پیشرفته و پیام خوش‌آمد)' if pg == 2 else '(۲۰ قابلیت اصلی)'}\n"
            f"💓 Keep-Alive pings: <code>{cfg.get('keepalive_count', '0')}</code> | "
            f"Auto Backup: <code>{cfg.get('backup_hours', '12')}h</code>",
            parse_mode="HTML",
            reply_markup=admin_keyboard(pg),
        )
        return
    elif cmd in ("set_wlc_fa", "set_wlc_en", "set_comm_url", "set_wallet_gh", "user_info", "reset_user"):
        ADMIN_INPUT_STATE[ADMIN_ID] = cmd
        extra_prompts = {
            "set_wlc_fa": "📝 متن جدید خوش‌آمدگویی <b>فارسی</b> (که بالای دکمه‌های ورود به مینی اپ و جامعه نمایش داده می‌شود) را بفرستید:",
            "set_wlc_en": "📝 Send the new <b>English</b> welcome message shown above Launch Mini App & Community buttons:",
            "set_comm_url": "🌐 لینک کانال/گروه دکمه <b>جامعه (Community)</b> را بفرستید:\nمثال: <code>https://t.me/DarkTokenCommunity</code> یا <code>@DarkTokenCommunity</code>",
            "set_wallet_gh": "💼 مقدار پاداش <b>GH</b> برای تسک ثبت کیف پول TON را بفرستید (پیش‌فرض: <code>10</code>):",
            "user_info": "🔎 آیدی عددی تلگرام کاربر را برای مشاهده پروفایل کامل بفرستید:",
            "reset_user": "🔓 آیدی عددی کاربر را برای <b>بازکردن قفل ولت + ریست تایمر روزانه و باکس رایگان</b> بفرستید:",
        }
        await query.message.reply_text(extra_prompts[cmd], parse_mode="HTML")
        return
    elif cmd == "top_payouts":
        async with aiosqlite.connect(DB_PATH) as db:
            top_u = await db.execute_fetchall(
                "SELECT tg_id, first_name, gh_power, balance_dark FROM users ORDER BY gh_power DESC LIMIT 10"
            )
            paid = await db.execute_fetchall(
                "SELECT id, user_tg_id, amount_dark FROM withdrawals WHERE status='completed' ORDER BY id DESC LIMIT 5"
            )
        lines = ["🏆 <b>۱۰ ماینر برتر شبکه:</b>"]
        for i, r in enumerate(top_u, 1):
            lines.append(f"{i}. {r[1]} (<code>{r[0]}</code>) — <b>{r[2]} GH</b> | {float(r[3]):.1f} DARK")
        lines.append("\n✅ <b>آخرین واریزی‌های انجام‌شده:</b>")
        if paid:
            for p in paid:
                lines.append(f"• #{p[0]} — <code>{p[1]}</code> — <b>{p[2]} DARK</b>")
        else:
            lines.append("هنوز واریزی ثبت نشده است.")
        await query.message.reply_text("\n".join(lines), parse_mode="HTML")
        return
    elif cmd == "notify_full":
        sent_n = 0
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            rows = await db.execute_fetchall("SELECT * FROM users WHERE miner_active=1 AND miner_full_notified=0")
            for r in rows:
                u = dict(r)
                m = compute_miner(u, cfg)
                if m["is_full"]:
                    await db.execute("UPDATE users SET miner_active=0, miner_full_notified=1 WHERE tg_id=?", (u["tg_id"],))
                    try:
                        await context.bot.send_message(
                            chat_id=int(u["tg_id"]),
                            text=f"⛏ <b>مخزن ماینر دارک توکن شما پر شد!</b>\n\nجمع‌شده: <b>{m['capacity']:.2f} DARK</b>",
                            parse_mode="HTML",
                        )
                        sent_n += 1
                    except Exception:
                        pass
            await db.commit()
        await query.message.reply_text(f"🔔 بررسی انجام شد. تعداد یادآوری ارسال‌شده: <b>{sent_n}</b>", parse_mode="HTML")
        return
    elif cmd == "stats":
        async with aiosqlite.connect(DB_PATH) as db:
            u_cnt = (await (await db.execute("SELECT COUNT(*) FROM users")).fetchone())[0]
            m_cnt = (await (await db.execute("SELECT COUNT(*) FROM users WHERE miner_active=1")).fetchone())[0]
            supply = (await (await db.execute("SELECT COALESCE(SUM(balance_dark),0) FROM users")).fetchone())[0]
            wd_p = (await (await db.execute("SELECT COUNT(*) FROM withdrawals WHERE status='pending'")).fetchone())[0]
            ch_cnt = (await (await db.execute("SELECT COUNT(*) FROM forced_channels")).fetchone())[0]
            tk_cnt = (await (await db.execute("SELECT COUNT(*) FROM tasks")).fetchone())[0]
        await query.message.reply_text(
            f"📊 <b>آمار زنده ایردراپ دارک</b>\n\n"
            f"👥 کل کاربران: <b>{u_cnt}</b>\n"
            f"⛏ ماینرهای فعال: <b>{m_cnt}</b>\n"
            f"💎 مجموع موجودی DARK: <b>{supply:.2f}</b>\n"
            f"💸 برداشت‌های منتظر: <b>{wd_p}</b>\n"
            f"📢 کانال‌های اجباری: <b>{ch_cnt}</b> | تسک‌ها: <b>{tk_cnt}</b>\n"
            f"💓 پینگ Keep-Alive رندر: <b>{cfg.get('keepalive_count','0')}</b>",
            parse_mode="HTML",
        )
    elif cmd == "withdraws":
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            rows = await db.execute_fetchall(
                "SELECT * FROM withdrawals WHERE status='pending' ORDER BY id DESC LIMIT 15"
            )
        if not rows:
            await query.message.reply_text("✅ هیچ درخواست برداشت منتظری وجود ندارد.")
            return
        for r in rows:
            kb = InlineKeyboardMarkup(
                [[
                    InlineKeyboardButton("✅ انجام شد", callback_data=f"wd_done:{r['id']}"),
                    InlineKeyboardButton("❌ رد و برگشت", callback_data=f"wd_reject:{r['id']}"),
                ]]
            )
            await query.message.reply_text(
                f"💸 درخواست #{r['id']}\n👤 آیدی: <code>{r['user_tg_id']}</code>\n"
                f"💰 مقدار: <b>{r['amount_dark']} DARK</b>\n💼 TON: <code>{r['ton_wallet']}</code>",
                parse_mode="HTML",
                reply_markup=kb,
            )
    elif cmd == "gc_new":
        ADMIN_DRAFT[ADMIN_ID] = {}
        ADMIN_INPUT_STATE[ADMIN_ID] = "gc_code"
        await query.message.reply_text(
            "🎟 <b>ساخت کد هدیه جدید (مرحله ۱ از ۴)</b>\n\n"
            "کد هدیه را فقط با <b>حروف انگلیسی و عدد</b> ارسال کنید:\nمثال: <code>DARK2026</code>",
            parse_mode="HTML",
        )
    elif cmd.startswith("gc_type:"):
        rtype = cmd.split(":")[1]
        if ADMIN_ID not in ADMIN_DRAFT or "code" not in ADMIN_DRAFT[ADMIN_ID]:
            await query.message.reply_text("دوباره از منوی ادمین روی ساخت کد هدیه بزنید.")
            return
        ADMIN_DRAFT[ADMIN_ID]["reward_type"] = rtype
        ADMIN_INPUT_STATE[ADMIN_ID] = "gc_amount"
        unit = "GH" if rtype == "gh" else "توکن DARK"
        await query.edit_message_text(
            f"🎟 مرحله ۴ از ۴: مقدار پاداش (<b>{unit}</b>) را به عدد بفرستید:\nمثال: <code>50</code>",
            parse_mode="HTML",
        )
    elif cmd == "gc_list":
        async with aiosqlite.connect(DB_PATH) as db:
            rows = await db.execute_fetchall("SELECT id, code, reward_type, reward_amount, used_count, max_uses, is_active FROM gift_codes ORDER BY id DESC LIMIT 20")
        if not rows:
            await query.message.reply_text("هنوز کد هدیه‌ای ساخته نشده است.")
            return
        kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton(
                f"🗑 {r[1]} (+{r[3]} {str(r[2]).upper()} | {r[4]}/{r[5]})",
                callback_data=f"adm:rm_gc:{r[0]}"
            )] for r in rows]
        )
        await query.message.reply_text("لیست کدهای هدیه (برای حذف روی کد بزنید):", reply_markup=kb)
    elif cmd.startswith("rm_gc:"):
        gcid = int(cmd.split(":")[1])
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM gift_codes WHERE id=?", (gcid,))
            await db.commit()
        await query.edit_message_text("✅ کد هدیه حذف شد.")
    elif cmd == "add_ch":
        ADMIN_INPUT_STATE[ADMIN_ID] = "add_ch"
        await query.message.reply_text(
            "📢 <b>افزودن کانال جوین اجباری</b>\n\n"
            "فقط <b>آیدی کانال</b> را بفرستید (ربات خودکار نام و لینک را می‌گیرد):\n"
            "مثال: <code>@MyChannel</code> یا <code>-1001234567890</code>\n"
            "⚠️ مطمئن شوید ربات ادمین آن کانال است.",
            parse_mode="HTML",
        )
    elif cmd == "del_ch":
        async with aiosqlite.connect(DB_PATH) as db:
            rows = await db.execute_fetchall("SELECT id, title_fa, username FROM forced_channels")
        if not rows:
            await query.message.reply_text("کانالی ثبت نشده است.")
            return
        kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton(f"🗑 {r[1]} ({r[2]})", callback_data=f"adm:rm_ch:{r[0]}")] for r in rows]
        )
        await query.message.reply_text("کدام کانال حذف شود؟", reply_markup=kb)
    elif cmd.startswith("rm_ch:"):
        cid = int(cmd.split(":")[1])
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM forced_channels WHERE id=?", (cid,))
            await db.commit()
        await query.edit_message_text("✅ کانال با موفقیت حذف شد.")
    elif cmd == "add_task":
        ADMIN_INPUT_STATE[ADMIN_ID] = "add_task_ch"
        ADMIN_DRAFT[ADMIN_ID] = {}
        await query.message.reply_text(
            "📋 <b>افزودن تسک عضویت در کانال</b>\n\n"
            "فقط <b>آیدی کانال</b> را بفرستید (مثال: <code>@MyChannel</code>)\n"
            "یا اگر خواستید پاداش را هم همین‌جا بنویسید: <code>@MyChannel 30</code>",
            parse_mode="HTML",
        )
    elif cmd == "del_task":
        async with aiosqlite.connect(DB_PATH) as db:
            rows = await db.execute_fetchall("SELECT id, title_fa, reward_dark FROM tasks")
        if not rows:
            await query.message.reply_text("تسکی وجود ندارد.")
            return
        kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton(f"🗑 {r[1]} (+{r[2]} DARK)", callback_data=f"adm:rm_tk:{r[0]}")] for r in rows]
        )
        await query.message.reply_text("کدام تسک حذف شود؟", reply_markup=kb)
    elif cmd.startswith("rm_tk:"):
        tid = int(cmd.split(":")[1])
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM tasks WHERE id=?", (tid,))
            await db.commit()
        await query.edit_message_text("✅ تسک با موفقیت حذف شد.")
    elif cmd in ("set_ref_dark", "set_ref_gh", "set_min_wd", "set_rate", "set_start_gh", "set_daily", "edit_user", "ban_user", "broadcast"):
        ADMIN_INPUT_STATE[ADMIN_ID] = cmd
        prompts = {
            "set_ref_dark": "عدد جدید پاداش DARK هر زیرمجموعه را بفرستید:",
            "set_ref_gh": "عدد جدید پاداش GH هر زیرمجموعه را بفرستید:",
            "set_min_wd": "حداقل برداشت جدید (DARK) را بفرستید:",
            "set_rate": "مقدار DARK تولیدی هر 1 GH در 24 ساعت را بفرستید:",
            "set_start_gh": "قدرت GH اولیه برای کاربران جدید را بفرستید:",
            "set_daily": "۷ عدد با کاما برای پاداش روز ۱ تا ۷ بفرستید:\nمثال: <code>5,8,15,20,30,40,50</code>",
            "edit_user": "فرمت ویرایش کاربر:\n<code>USER_ID DARK_DELTA GH_DELTA</code>\nمثال: <code>123456 500 2</code>",
            "ban_user": "آیدی عددی کاربر را برای تغییر وضعیت بن/آنبن بفرستید:",
            "broadcast": "متن پیام همگانی را ارسال کنید:",
        }
        await query.message.reply_text(prompts[cmd], parse_mode="HTML")
    elif cmd == "tog_force":
        nv = "0" if cfg.get("force_join_enabled") == "1" else "1"
        await set_cfg("force_join_enabled", nv)
        await query.message.reply_text(f"🔒 جوین اجباری: {'فعال ✅' if nv=='1' else 'غیرفعال ❌'}")
    elif cmd == "tog_cap":
        nv = "0" if cfg.get("captcha_enabled") == "1" else "1"
        await set_cfg("captcha_enabled", nv)
        await query.message.reply_text(f"🧮 کپچای ریاضی: {'فعال ✅' if nv=='1' else 'غیرفعال ❌'}")
    elif cmd == "tog_maint":
        nv = "0" if cfg.get("maintenance_mode") == "1" else "1"
        await set_cfg("maintenance_mode", nv)
        await query.message.reply_text(f"🛠 حالت تعمیرات: {'فعال ⚠️' if nv=='1' else 'غیرفعال ✅'}")
    elif cmd == "backup":
        raw, u_cnt, supply = await build_backup_json()
        bio = io.BytesIO(raw.encode("utf-8"))
        bio.name = f"dark-backup-{datetime.now().strftime('%Y%m%d-%H%M')}.json"
        await context.bot.send_document(
            chat_id=ADMIN_ID,
            document=bio,
            caption=f"📦 بکاپ کامل ایردراپ دارک\n👥 کاربران: {u_cnt}\n💎 موجودی کل: {supply:.2f} DARK",
        )
    elif cmd == "restore_info":
        # Also send CSV export
        async with aiosqlite.connect(DB_PATH) as db:
            rows = await db.execute_fetchall("SELECT tg_id, first_name, username, balance_dark, gh_power, ton_wallet FROM users")
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["tg_id", "first_name", "username", "balance_dark", "gh_power", "ton_wallet"])
        writer.writerows(rows)
        cbio = io.BytesIO(out.getvalue().encode("utf-8"))
        cbio.name = "dark-users.csv"
        await context.bot.send_document(
            chat_id=ADMIN_ID,
            document=cbio,
            caption="♻️ برای <b>بازگردانی بکاپ</b> کافیست فایل <code>.json</code> بکاپ را مستقیما در همین چت برای ربات ارسال کنید تا تمام اطلاعات برگردد!",
            parse_mode="HTML",
        )


async def on_admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    state = ADMIN_INPUT_STATE.pop(ADMIN_ID, None)
    if not state:
        return
    txt = (update.message.text or "").strip()
    try:
        if state == "add_ch":
            info = await resolve_chat_info(context.bot, txt)
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "INSERT INTO forced_channels (title_fa, title_en, username, chat_id, invite_url) VALUES (?,?,?,?,?)",
                    (info["title"], info["title"], info["username"], info["chat_id"], info["invite_url"]),
                )
                await db.commit()
            await update.message.reply_text(
                f"✅ کانال جوین اجباری ثبت شد!\n"
                f"📌 نام: <b>{info['title']}</b>\n"
                f"🆔 آیدی: <code>{info['username']}</code>\n"
                f"🔢 شناسه عددی: <code>{info['chat_id'] or 'auto'}</code>\n"
                f"🔗 لینک: {info['invite_url']}",
                parse_mode="HTML",
            )
        elif state == "add_task_ch":
            parts = txt.split()
            ch_raw = parts[0]
            info = await resolve_chat_info(context.bot, ch_raw)
            if len(parts) >= 2:
                rew = float(parts[1])
                async with aiosqlite.connect(DB_PATH) as db:
                    await db.execute(
                        "INSERT INTO tasks (title_fa, title_en, channel_username, chat_id, target_url, reward_dark) VALUES (?,?,?,?,?,?)",
                        (f"عضویت در {info['title']}", f"Join {info['title']}", info["username"], info["chat_id"], info["invite_url"], rew),
                    )
                    await db.commit()
                await update.message.reply_text(f"✅ تسک کانال {info['username']} (+{rew} DARK) با موفقیت ثبت شد!")
            else:
                ADMIN_DRAFT[ADMIN_ID] = {"task_info": info}
                ADMIN_INPUT_STATE[ADMIN_ID] = "add_task_reward"
                await update.message.reply_text(
                    f"📌 کانال شناسایی شد: <b>{info['title']}</b> (<code>{info['username']}</code>)\n\n"
                    "حالا فقط مقدار پاداش <b>توکن DARK</b> را به عدد بفرستید (مثال: <code>25</code>):",
                    parse_mode="HTML",
                )
        elif state == "add_task_reward":
            info = ADMIN_DRAFT.pop(ADMIN_ID, {}).get("task_info")
            if not info:
                await update.message.reply_text("دوباره از منوی ادمین شروع کنید.")
                return
            rew = float(txt)
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "INSERT INTO tasks (title_fa, title_en, channel_username, chat_id, target_url, reward_dark) VALUES (?,?,?,?,?,?)",
                    (f"عضویت در {info['title']}", f"Join {info['title']}", info["username"], info["chat_id"], info["invite_url"], rew),
                )
                await db.commit()
            await update.message.reply_text(f"✅ تسک کانال {info['username']} با پاداش +{rew} DARK ثبت شد!")
        elif state == "gc_code":
            code = re.sub(r"[^A-Za-z0-9]", "", txt).upper()
            if len(code) < 2:
                await update.message.reply_text("❌ کد فقط باید شامل حروف انگلیسی و عدد باشد. دوباره ارسال کنید:")
                ADMIN_INPUT_STATE[ADMIN_ID] = "gc_code"
                return
            ADMIN_DRAFT[ADMIN_ID] = {"code": code}
            ADMIN_INPUT_STATE[ADMIN_ID] = "gc_max"
            await update.message.reply_text(
                f"🎟 مرحله ۲ از ۴ — کد: <code>{code}</code>\n\n"
                "ظرفیت کد هدیه را مشخص کنید (چند نفر بتوانند استفاده کنند؟ مثال: <code>50</code>):",
                parse_mode="HTML",
            )
        elif state == "gc_max":
            max_uses = int(txt)
            if max_uses < 1:
                raise ValueError("ظرفیت باید حداقل ۱ باشد")
            ADMIN_DRAFT.setdefault(ADMIN_ID, {})["max_uses"] = max_uses
            kb = InlineKeyboardMarkup(
                [[
                    InlineKeyboardButton("💎 توکن دارک (DARK)", callback_data="adm:gc_type:dark"),
                    InlineKeyboardButton("⚡ قدرت ماینر (GH)", callback_data="adm:gc_type:gh"),
                ]]
            )
            await update.message.reply_text(
                f"🎟 مرحله ۳ از ۴ — کد <code>{ADMIN_DRAFT[ADMIN_ID]['code']}</code> (ظرفیت: {max_uses} نفر)\n\n"
                "نوع پاداش کد هدیه را انتخاب کنید:",
                parse_mode="HTML",
                reply_markup=kb,
            )
        elif state == "gc_amount":
            draft = ADMIN_DRAFT.pop(ADMIN_ID, {})
            amt = float(txt)
            if amt <= 0 or "code" not in draft:
                raise ValueError("مبلغ باید بیشتر از صفر باشد")
            code = draft["code"]
            max_uses = int(draft["max_uses"])
            rtype = draft.get("reward_type", "dark")
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "INSERT INTO gift_codes (code, reward_type, reward_amount, max_uses, used_count, is_active, created_at) VALUES (?,?,?,?,0,1,?)",
                    (code, rtype, amt, max_uses, now_ts()),
                )
                await db.commit()
            unit = "GH" if rtype == "gh" else "DARK"
            await update.message.reply_text(
                f"✅ <b>کد هدیه ساخته شد!</b>\n\n"
                f"🎟 کد: <code>{code}</code>\n"
                f"🎁 پاداش: <b>+{amt} {unit}</b>\n"
                f"👥 ظرفیت: <b>{max_uses} نفر</b>\n"
                f"🔒 هر کاربر فقط ۱ بار مجاز است.",
                parse_mode="HTML",
            )
        elif state == "set_ref_dark":
            await set_cfg("ref_reward_dark", str(float(txt)))
            await update.message.reply_text(f"✅ پاداش زیرمجموعه (DARK): {txt}")
        elif state == "set_ref_gh":
            await set_cfg("ref_reward_gh", str(float(txt)))
            await update.message.reply_text(f"✅ پاداش زیرمجموعه (GH): {txt}")
        elif state == "set_wlc_fa":
            await set_cfg("welcome_msg_fa", txt)
            await update.message.reply_text("✅ متن خوش‌آمدگویی فارسی با موفقیت بروزرسانی شد!")
        elif state == "set_wlc_en":
            await set_cfg("welcome_msg_en", txt)
            await update.message.reply_text("✅ متن خوش‌آمدگویی انگلیسی با موفقیت بروزرسانی شد!")
        elif state == "set_comm_url":
            url_v = txt.strip()
            if url_v.startswith("@"):
                url_v = f"https://t.me/{url_v.lstrip('@')}"
            elif not url_v.startswith("http"):
                url_v = f"https://t.me/{url_v}"
            await set_cfg("community_url", url_v)
            await update.message.reply_text(f"✅ لینک دکمه جامعه ثبت شد:\n{url_v}")
        elif state == "set_wallet_gh":
            await set_cfg("wallet_task_reward_gh", str(float(txt)))
            await update.message.reply_text(f"✅ پاداش تسک ثبت ولت: {txt} GH")
        elif state == "user_info":
            uid_q = int(txt)
            async with aiosqlite.connect(DB_PATH) as db:
                db.row_factory = aiosqlite.Row
                urow = await (await db.execute("SELECT * FROM users WHERE tg_id=?", (uid_q,))).fetchone()
                if not urow:
                    await update.message.reply_text("❌ کاربری با این آیدی یافت نشد.")
                    return
                refs_q = (await (await db.execute("SELECT COUNT(*) FROM users WHERE referred_by=? AND ref_awarded=1", (uid_q,))).fetchone())[0]
            u = dict(urow)
            await update.message.reply_text(
                f"👤 <b>پروفایل کامل کاربر</b>\n\n"
                f"نام: <b>{u['first_name']}</b> (@{u.get('username') or '-'})\n"
                f"🆔 آیدی: <code>{u['tg_id']}</code>\n"
                f"🌐 زبان: <code>{u.get('language') or 'انتخاب‌نشده'}</code>\n"
                f"💎 موجودی: <b>{float(u['balance_dark']):.2f} DARK</b>\n"
                f"⚡ قدرت ماینر: <b>{u['gh_power']} GH</b>\n"
                f"👥 زیرمجموعه تاییدشده: <b>{refs_q}</b>\n"
                f"💼 ولت TON: <code>{u.get('ton_wallet') or 'ثبت نشده'}</code>\n"
                f"🚫 وضعیت بن: {'بله ⛔' if u.get('is_banned') else 'خیر ✅'}",
                parse_mode="HTML",
            )
        elif state == "reset_user":
            uid_r = int(txt)
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "UPDATE users SET ton_wallet='', ton_wallet_locked_at=0, last_checkin_at=0, last_free_box_at=0 WHERE tg_id=?",
                    (uid_r,),
                )
                await db.commit()
            await update.message.reply_text(f"🔓 قفل ولت و تایمر روزانه/باکس رایگان کاربر <code>{uid_r}</code> ریست شد.", parse_mode="HTML")
        elif state == "set_min_wd":
            await set_cfg("min_withdrawal", str(float(txt)))
            await update.message.reply_text(f"✅ حداقل برداشت: {txt} DARK")
        elif state == "set_rate":
            await set_cfg("mining_rate_per_gh", str(float(txt)))
            await update.message.reply_text(f"✅ نرخ ماینر (1GH/24h): {txt} DARK")
        elif state == "set_start_gh":
            await set_cfg("starting_gh", str(float(txt)))
            await update.message.reply_text(f"✅ قدرت GH اولیه: {txt}")
        elif state == "set_daily":
            nums = [float(x.strip()) for x in txt.split(",")]
            if len(nums) != 7:
                raise ValueError("Need exactly 7 numbers")
            await set_cfg("daily_rewards", json.dumps(nums))
            await update.message.reply_text(f"✅ پاداش ۷ روزه بروزرسانی شد: {nums}")
        elif state == "edit_user":
            uid_s, dark_d, gh_d = txt.split()
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "UPDATE users SET balance_dark = MAX(0, balance_dark + ?), gh_power = MAX(1, gh_power + ?) WHERE tg_id=?",
                    (float(dark_d), float(gh_d), int(uid_s)),
                )
                await db.commit()
            await update.message.reply_text("✅ موجودی و قدرت کاربر بروزرسانی شد.")
        elif state == "ban_user":
            uid_t = int(txt)
            async with aiosqlite.connect(DB_PATH) as db:
                cur = await db.execute("SELECT is_banned FROM users WHERE tg_id=?", (uid_t,))
                row = await cur.fetchone()
                if not row:
                    await update.message.reply_text("کاربر پیدا نشد.")
                    return
                nv = 0 if row[0] else 1
                await db.execute("UPDATE users SET is_banned=? WHERE tg_id=?", (nv, uid_t))
                await db.commit()
            await update.message.reply_text(f"✅ وضعیت کاربر {uid_t}: {'بن شد 🚫' if nv else 'آزاد شد ✅'}")
        elif state == "broadcast":
            async with aiosqlite.connect(DB_PATH) as db:
                rows = await db.execute_fetchall("SELECT tg_id FROM users WHERE is_banned=0")
            sent = 0
            for (u_id,) in rows:
                try:
                    await context.bot.send_message(chat_id=int(u_id), text=f"📢 {txt}")
                    sent += 1
                    await asyncio.sleep(0.04)
                except Exception:
                    pass
            await update.message.reply_text(f"✅ پیام همگانی برای {sent} کاربر ارسال شد.")
    except Exception as e:
        await update.message.reply_text(f"❌ خطا در فرمت ورودی: {e}")


async def on_admin_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Restore full bot & users data simply by sending the backup .json file to the bot!"""
    if update.effective_user.id != ADMIN_ID:
        return
    doc = update.message.document
    if not doc or not (doc.file_name or "").endswith(".json"):
        return
    try:
        tg_file = await doc.get_file()
        raw_bytes = await tg_file.download_as_bytearray()
        summary = await restore_backup_json(raw_bytes.decode("utf-8"))
        await update.message.reply_text(
            f"♻️ <b>بکاپ با موفقیت کامل بازگردانی شد!</b>\n\n"
            f"👥 کاربران: <b>{summary['users']}</b>\n"
            f"📢 کانال‌ها: <b>{summary['channels']}</b>\n"
            f"📋 تسک‌ها: <b>{summary['tasks']}</b>\n"
            f"💸 برداشت‌ها: <b>{summary['withdrawals']}</b>",
            parse_mode="HTML",
        )
    except Exception as e:
        await update.message.reply_text(f"❌ خطا در بازگردانی بکاپ: {e}")


# ============================================================
# AIOHTTP WEB SERVER (Serves webapp.html + Full REST API)
# ============================================================
async def resolve_api_user(request: web.Request, bot_app: Application) -> dict:
    init_data = request.headers.get("X-Telegram-Init-Data", "")
    parsed = verify_webapp_init_data(init_data)
    if parsed and "id" in parsed:
        return await get_or_create_user(
            int(parsed["id"]), parsed.get("first_name", "User"), parsed.get("username", "")
        )
    if init_data:
        logger.warning("verify_webapp_init_data failed (len=%s). Check BOT_TOKEN!", len(init_data))
    # Fallback: read Telegram user ID passed by Mini App or query param (ensures membership check targets real user)
    fallback_id = request.query.get("tg_id") or request.headers.get("X-Telegram-User-Id") or request.headers.get("X-User-Id")
    if fallback_id and str(fallback_id).isdigit():
        return await get_or_create_user(int(fallback_id), request.headers.get("X-Telegram-User-Name", "User"), "")
    return await get_or_create_user(ADMIN_ID, "Preview User", "")


def build_web_app(bot_app: Application) -> web.Application:
    app = web.Application()

    async def handle_health(_req):
        return web.json_response({"ok": True, "status": "alive", "ts": now_ts()})

    async def handle_index(_req):
        html_path = BASE_DIR / "webapp.html"
        return web.Response(text=html_path.read_text(encoding="utf-8"), content_type="text/html")

    async def handle_state(req):
        cfg = await get_cfg()
        user = await resolve_api_user(req, bot_app)
        miner = compute_miner(user, cfg)
        if miner["is_full"] and user["miner_active"]:
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute("UPDATE users SET miner_active=0 WHERE tg_id=?", (user["tg_id"],))
                await db.commit()
            user["miner_active"] = 0

        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            channels = [dict(r) for r in await db.execute_fetchall("SELECT * FROM forced_channels")]
            tasks = [dict(r) for r in await db.execute_fetchall("SELECT * FROM tasks")]
            claims = {r[0] for r in await db.execute_fetchall("SELECT task_id FROM task_claims WHERE user_tg_id=?", (user["tg_id"],))}
            wds = [dict(r) for r in await db.execute_fetchall("SELECT * FROM withdrawals WHERE user_tg_id=? ORDER BY id DESC", (user["tg_id"],))]
            refs = [dict(r) for r in await db.execute_fetchall("SELECT tg_id, first_name, ref_awarded, channels_verified, captcha_verified FROM users WHERE referred_by=?", (user["tg_id"],))]
            ms_claims = {r[0] for r in await db.execute_fetchall("SELECT target_refs FROM ref_milestone_claims WHERE user_tg_id=?", (user["tg_id"],))}
            box_opens = [dict(r) for r in await db.execute_fetchall("SELECT box_type, reward_gh, is_empty, opened_at FROM lucky_box_opens WHERE user_tg_id=? ORDER BY id DESC LIMIT 8", (user["tg_id"],))]
            all_u = await db.execute_fetchall("SELECT tg_id, first_name, gh_power, balance_dark, total_mined, miner_active FROM users ORDER BY gh_power DESC, total_mined DESC")

        credited_refs_cnt = sum(1 for r in refs if r["ref_awarded"])
        referral_milestones = [
            {
                "target": t,
                "reward_gh": gh,
                "current": credited_refs_cnt,
                "unlocked": credited_refs_cnt >= t,
                "claimed": t in ms_claims,
            }
            for t, gh in REFERRAL_MILESTONES
        ]

        network_stats = {
            "total_users": len(all_u),
            "active_miners": sum(1 for r in all_u if r["miner_active"]),
            "total_gh": round(sum(float(r["gh_power"] or 0) for r in all_u), 1),
            "total_dark": round(sum(float(r["balance_dark"] or 0) for r in all_u), 1),
        }
        leaderboard = [
            {
                "rank": idx + 1,
                "first_name": r["first_name"] or "Miner",
                "gh_power": float(r["gh_power"] or 1),
                "total_mined": round(float(r["total_mined"] or 0), 1),
                "is_me": int(r["tg_id"]) == int(user["tg_id"]),
            }
            for idx, r in enumerate(all_u[:6])
        ]

        daily_rewards = json.loads(cfg.get("daily_rewards", "[5,8,15,20,30,40,50]"))
        rem_daily = max(0, int((float(user["last_checkin_at"]) + 86400) - now_ts())) if user["last_checkin_at"] else 0
        last_fb = float(user.get("last_free_box_at") or 0)
        rem_free_box = max(0, int((last_fb + 86400) - now_ts())) if last_fb > 0 else 0

        return web.json_response({
            "bot_username": BOT_USERNAME,
            "config": {
                "mining_rate_per_gh": float(cfg.get("mining_rate_per_gh", "1")),
                "ref_reward_dark": float(cfg.get("ref_reward_dark", "50")),
                "ref_reward_gh": float(cfg.get("ref_reward_gh", "1")),
                "wallet_task_reward_gh": float(cfg.get("wallet_task_reward_gh", "10")),
                "min_withdrawal": float(cfg.get("min_withdrawal", "1000")),
                "daily_rewards": daily_rewards,
                "force_join_enabled": cfg.get("force_join_enabled") == "1",
                "captcha_enabled": cfg.get("captcha_enabled") == "1",
                "maintenance_mode": cfg.get("maintenance_mode") == "1",
            },
            "user": user,
            "miner": miner,
            "network_stats": network_stats,
            "leaderboard": leaderboard,
            "daily": {
                "rewards": daily_rewards,
                "streak_day": int(user["streak_day"]),
                "next_day": 1 if int(user["streak_day"]) >= 7 else int(user["streak_day"]) + 1,
                "remaining_seconds": rem_daily,
            },
            "forced_channels": channels,
            "tasks": [{**t, "claimed": t["id"] in claims} for t in tasks],
            "withdrawals": wds,
            "referrals": refs,
            "referral_milestones": referral_milestones,
            "credited_refs_count": credited_refs_cnt,
            "lucky_boxes": {
                "free_remaining_seconds": rem_free_box,
                "recent_opens": box_opens,
            },
        })

    async def handle_lang(req):
        user = await resolve_api_user(req, bot_app)
        body = await req.json()
        lang = "en" if body.get("language") == "en" else "fa"
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE users SET language=? WHERE tg_id=?", (lang, user["tg_id"]))
            await db.commit()
        return web.json_response({"ok": True, "language": lang})

    async def handle_verify_channels(req):
        user = await resolve_api_user(req, bot_app)
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            channels = await db.execute_fetchall("SELECT username, chat_id FROM forced_channels")
        for ch in channels:
            ok, err_detail = await check_user_in_channel(
                bot_app.bot, ch["username"], user["tg_id"], ch["chat_id"] or ""
            )
            if not ok:
                hint = f" ({err_detail})" if err_detail else ""
                return web.json_response(
                    {"ok": False, "error": f"ابتدا در کانال {ch['username']} عضو شوید{hint}"},
                    status=400,
                )
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE users SET channels_verified=1 WHERE tg_id=?", (user["tg_id"],))
            await db.commit()
        return web.json_response({"ok": True})

    async def handle_captcha_get(req):
        user = await resolve_api_user(req, bot_app)
        q, a = make_captcha()
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE users SET captcha_q=?, captcha_a=? WHERE tg_id=?", (q, a, user["tg_id"]))
            await db.commit()
        return web.json_response({"question": q})

    async def handle_captcha_post(req):
        user = await resolve_api_user(req, bot_app)
        body = await req.json()
        try:
            ans = int(body.get("answer"))
        except Exception:
            ans = -9999
        if ans != int(user.get("captcha_a") or -8888):
            q, a = make_captcha()
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute("UPDATE users SET captcha_q=?, captcha_a=? WHERE tg_id=?", (q, a, user["tg_id"]))
                await db.commit()
            return web.json_response({"ok": False, "new_question": q}, status=400)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE users SET captcha_verified=1 WHERE tg_id=?", (user["tg_id"],))
            await db.commit()
        return web.json_response({"ok": True})

    async def handle_wallet_register(req):
        cfg = await get_cfg()
        user = await resolve_api_user(req, bot_app)
        if user.get("ton_wallet"):
            return web.json_response({"error": "کیف پول شما قبلا ثبت شده و غیرقابل تغییر است / Wallet is already locked."}, status=400)
        body = await req.json()
        wallet = str(body.get("ton_wallet") or "").strip()
        if not valid_ton_wallet(wallet):
            return web.json_response({"error": "آدرس کیف پول تون (TON) نامعتبر است / Invalid TON address."}, status=400)
        async with aiosqlite.connect(DB_PATH) as db:
            dup = await (await db.execute("SELECT tg_id FROM users WHERE ton_wallet=? AND tg_id!=?", (wallet, user["tg_id"]))).fetchone()
            if dup:
                return web.json_response({"error": "این آدرس کیف پول قبلا توسط کاربر دیگری ثبت شده است / Duplicate wallet!"}, status=409)
            await db.execute(
                "UPDATE users SET ton_wallet=?, ton_wallet_locked_at=? WHERE tg_id=?",
                (wallet, now_ts(), user["tg_id"]),
            )
            await db.commit()
        return web.json_response({"ok": True, "ton_wallet": wallet, "bonus_gh": float(cfg.get("wallet_task_reward_gh", "10"))})

    async def handle_wallet_bonus(req):
        cfg = await get_cfg()
        user = await resolve_api_user(req, bot_app)
        if not user.get("ton_wallet"):
            return web.json_response({"error": "ابتدا کیف پول TON خود را در بخش حساب من ثبت کنید!"}, status=400)
        if user.get("wallet_task_claimed"):
            return web.json_response({"error": "پاداش ثبت ولت قبلا دریافت شده است!"}, status=400)
        bonus_gh = float(cfg.get("wallet_task_reward_gh", "10"))
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE users SET wallet_task_claimed=1, gh_power=gh_power+? WHERE tg_id=? AND wallet_task_claimed=0",
                (bonus_gh, user["tg_id"]),
            )
            await db.commit()
        return web.json_response({"ok": True, "bonus_gh": bonus_gh})

    async def handle_miner_start(req):
        cfg = await get_cfg()
        user = await resolve_api_user(req, bot_app)
        if not user.get("ton_wallet"):
            return web.json_response(
                {
                    "code": "WALLET_REQUIRED",
                    "error": "اول باید آدرس کیف پول TON خود را در بخش حساب کاربری ثبت کنید / Register your TON wallet first!",
                },
                status=400,
            )
        miner = compute_miner(user, cfg)
        if miner["is_full"]:
            return web.json_response({"error": "Tank is full! Claim first."}, status=400)
        if miner["active"]:
            return web.json_response({"error": "Already running."}, status=400)

        ref_credited = False
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE users SET miner_active=1, miner_started_at=?, miner_ever_started=1, miner_full_notified=0 WHERE tg_id=?",
                (now_ts(), user["tg_id"]),
            )
            # Credit referrer strictly AFTER joining channels + solving captcha + starting miner!
            ch_ok = cfg.get("force_join_enabled") != "1" or bool(user["channels_verified"])
            cap_ok = cfg.get("captcha_enabled") != "1" or bool(user["captcha_verified"])
            if user["referred_by"] and not user["ref_awarded"] and ch_ok and cap_ok:
                r_dark = float(cfg.get("ref_reward_dark", "50"))
                r_gh = float(cfg.get("ref_reward_gh", "1"))
                await db.execute("UPDATE users SET ref_awarded=1 WHERE tg_id=?", (user["tg_id"],))
                await db.execute(
                    "UPDATE users SET balance_dark=balance_dark+?, gh_power=gh_power+? WHERE tg_id=?",
                    (r_dark, r_gh, int(user["referred_by"])),
                )
                ref_credited = True
            await db.commit()

        if ref_credited:
            try:
                await bot_app.bot.send_message(
                    chat_id=int(user["referred_by"]),
                    text=f"🎉 زیرمجموعه شما ({user['first_name']}) تمام مراحل را کامل کرد و ماینر را روشن کرد!\n+{cfg['ref_reward_dark']} DARK & +{cfg['ref_reward_gh']} GH اضافه شد.",
                )
            except Exception:
                pass
        return web.json_response({"ok": True, "referral_credited": ref_credited})

    async def handle_miner_claim(req):
        cfg = await get_cfg()
        user = await resolve_api_user(req, bot_app)
        miner = compute_miner(user, cfg)
        amt = round(miner["mined"], 4)
        if amt <= 0:
            return web.json_response({"error": "Nothing to claim"}, status=400)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE users SET balance_dark=balance_dark+?, total_mined=total_mined+?, miner_active=0, miner_started_at=0, miner_full_notified=0 WHERE tg_id=?",
                (amt, amt, user["tg_id"]),
            )
            await db.commit()
        return web.json_response({"ok": True, "claimed": amt})

    async def handle_daily(req):
        cfg = await get_cfg()
        user = await resolve_api_user(req, bot_app)
        if user["last_checkin_at"] and now_ts() - float(user["last_checkin_at"]) < 86400:
            return web.json_response({"error": "Already claimed today"}, status=400)
        rewards = json.loads(cfg.get("daily_rewards", "[5,8,15,20,30,40,50]"))
        next_day = 1 if int(user["streak_day"]) >= 7 else int(user["streak_day"]) + 1
        amt = float(rewards[next_day - 1])
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE users SET streak_day=?, last_checkin_at=?, balance_dark=balance_dark+? WHERE tg_id=?",
                (next_day, now_ts(), amt, user["tg_id"]),
            )
            await db.commit()
        return web.json_response({"ok": True, "day": next_day, "reward": amt})

    async def handle_task_claim(req):
        user = await resolve_api_user(req, bot_app)
        tid = int((await req.json()).get("task_id"))
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            task = await (await db.execute("SELECT * FROM tasks WHERE id=?", (tid,))).fetchone()
            if not task:
                return web.json_response({"error": "Task not found"}, status=404)
            already = await (await db.execute("SELECT 1 FROM task_claims WHERE user_tg_id=? AND task_id=?", (user["tg_id"], tid))).fetchone()
            if already:
                return web.json_response({"error": "Already claimed"}, status=400)
            if task["requires_check"] and (task["channel_username"] or task["chat_id"]):
                ok, err_detail = await check_user_in_channel(
                    bot_app.bot, task["channel_username"] or "", user["tg_id"], task["chat_id"] or ""
                )
                if not ok:
                    hint = f" ({err_detail})" if err_detail else ""
                    return web.json_response({"error": f"ابتدا در کانال {task['channel_username']} عضو شوید{hint}"}, status=400)
            await db.execute("INSERT INTO task_claims (user_tg_id, task_id, claimed_at) VALUES (?,?,?)", (user["tg_id"], tid, now_ts()))
            await db.execute("UPDATE users SET balance_dark=balance_dark+? WHERE tg_id=?", (float(task["reward_dark"]), user["tg_id"]))
            await db.commit()
        return web.json_response({"ok": True, "reward": float(task["reward_dark"])})

    async def handle_withdraw(req):
        cfg = await get_cfg()
        user = await resolve_api_user(req, bot_app)
        wallet = str(user.get("ton_wallet") or "").strip()
        if not wallet or not valid_ton_wallet(wallet):
            return web.json_response({"error": "ابتدا آدرس کیف پول TON خود را در حساب من ثبت کنید!"}, status=400)
        body = await req.json()
        amt = float(body.get("amount_dark") or 0)
        min_wd = float(cfg.get("min_withdrawal", "1000"))
        if amt < min_wd:
            return web.json_response({"error": f"Minimum withdrawal is {min_wd} DARK"}, status=400)
        if amt > float(user["balance_dark"]):
            return web.json_response({"error": "Insufficient balance"}, status=400)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE users SET balance_dark=balance_dark-? WHERE tg_id=?",
                (amt, user["tg_id"]),
            )
            cur = await db.execute(
                "INSERT INTO withdrawals (user_tg_id, amount_dark, ton_wallet, status, created_at) VALUES (?,?,?,'pending',?)",
                (user["tg_id"], amt, wallet, now_ts()),
            )
            wd_id = cur.lastrowid
            await db.commit()
        kb = InlineKeyboardMarkup(
            [[
                InlineKeyboardButton("✅ انجام شد", callback_data=f"wd_done:{wd_id}"),
                InlineKeyboardButton("❌ رد و بازگشت", callback_data=f"wd_reject:{wd_id}"),
            ]]
        )
        await bot_app.bot.send_message(
            chat_id=ADMIN_ID,
            text=f"💸 <b>درخواست برداشت جدید #{wd_id}</b>\n\n"
                 f"👤 {user['first_name']} (<code>{user['tg_id']}</code>)\n"
                 f"💰 مقدار: <b>{amt} DARK</b>\n"
                 f"💼 کیف پول TON:\n<code>{wallet}</code>",
            parse_mode="HTML",
            reply_markup=kb,
        )
        return web.json_response({"ok": True, "id": wd_id})

    app.router.add_get("/", handle_index)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/keepalive", handle_health)
    app.router.add_get("/api/state", handle_state)
    app.router.add_post("/api/lang", handle_lang)
    app.router.add_post("/api/verify_channels", handle_verify_channels)
    app.router.add_get("/api/captcha", handle_captcha_get)
    app.router.add_post("/api/captcha", handle_captcha_post)
    app.router.add_post("/api/wallet", handle_wallet_register)
    async def handle_gift_redeem(req):
        user = await resolve_api_user(req, bot_app)
        body = await req.json()
        code = re.sub(r"[^A-Za-z0-9]", "", str(body.get("code") or "")).upper()
        if not code:
            return web.json_response({"error": "کد هدیه نامعتبر است"}, status=400)
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            gc = await (await db.execute("SELECT * FROM gift_codes WHERE code=?", (code,))).fetchone()
            if not gc:
                return web.json_response({"error": "کد هدیه پیدا نشد!"}, status=404)
            if not gc["is_active"] or int(gc["used_count"]) >= int(gc["max_uses"]):
                return web.json_response({"error": "ظرفیت این کد هدیه تمام شده و باطل است!"}, status=400)
            used = await (await db.execute("SELECT 1 FROM gift_code_claims WHERE user_tg_id=? AND gift_code_id=?", (user["tg_id"], gc["id"]))).fetchone()
            if used:
                return web.json_response({"error": "شما قبلا از این کد هدیه استفاده کرده‌اید!"}, status=400)
            cur = await db.execute(
                "UPDATE gift_codes SET used_count = used_count + 1, is_active = CASE WHEN used_count + 1 >= max_uses THEN 0 ELSE 1 END WHERE id=? AND is_active=1 AND used_count < max_uses",
                (gc["id"],),
            )
            if cur.rowcount == 0:
                return web.json_response({"error": "ظرفیت این کد هدیه تمام شده است!"}, status=400)
            await db.execute("INSERT INTO gift_code_claims (user_tg_id, gift_code_id, claimed_at) VALUES (?,?,?)", (user["tg_id"], gc["id"], now_ts()))
            amt = float(gc["reward_amount"])
            rtype = gc["reward_type"]
            if rtype == "gh":
                await db.execute("UPDATE users SET gh_power = gh_power + ? WHERE tg_id=?", (amt, user["tg_id"]))
            else:
                await db.execute("UPDATE users SET balance_dark = balance_dark + ? WHERE tg_id=?", (amt, user["tg_id"]))
            await db.commit()
        return web.json_response({"ok": True, "code": code, "reward_type": rtype, "reward_amount": amt})

    async def handle_ref_milestone(req):
        user = await resolve_api_user(req, bot_app)
        body = await req.json()
        target = int(body.get("target") or 0)
        tier = next(((t, gh) for t, gh in REFERRAL_MILESTONES if t == target), None)
        if not tier:
            return web.json_response({"error": "مرحله نامعتبر است"}, status=400)
        t_cnt, reward_gh = tier
        async with aiosqlite.connect(DB_PATH) as db:
            cnt = (await (await db.execute("SELECT COUNT(*) FROM users WHERE referred_by=? AND ref_awarded=1", (user["tg_id"],))).fetchone())[0]
            if cnt < t_cnt:
                return web.json_response({"error": f"برای این پاداش نیاز به {t_cnt} زیرمجموعه تاییدشده دارید (فعلی: {cnt})."}, status=400)
            already = await (await db.execute("SELECT 1 FROM ref_milestone_claims WHERE user_tg_id=? AND target_refs=?", (user["tg_id"], t_cnt))).fetchone()
            if already:
                return web.json_response({"error": "پاداش این مرحله قبلا دریافت شده است!"}, status=400)
            await db.execute("INSERT INTO ref_milestone_claims (user_tg_id, target_refs, reward_gh, claimed_at) VALUES (?,?,?,?)", (user["tg_id"], t_cnt, reward_gh, now_ts()))
            await db.execute("UPDATE users SET gh_power = gh_power + ? WHERE tg_id=?", (reward_gh, user["tg_id"]))
            await db.commit()
        return web.json_response({"ok": True, "target": t_cnt, "reward_gh": reward_gh})

    async def handle_box_open(req):
        user = await resolve_api_user(req, bot_app)
        body = await req.json()
        box_type = str(body.get("box_type") or "")
        spec = LUCKY_BOXES.get(box_type)
        if not spec:
            return web.json_response({"error": "باکس نامعتبر است"}, status=400)
        cost = float(spec["cost"])
        pool = spec["pool"]
        slot_idx = secrets.randbelow(len(pool))
        reward_gh = float(pool[slot_idx])
        is_empty = reward_gh <= 0
        async with aiosqlite.connect(DB_PATH) as db:
            if box_type == "free":
                last_fb = float(user.get("last_free_box_at") or 0)
                if last_fb > 0 and now_ts() - last_fb < 86400:
                    return web.json_response({"error": "باکس رایگان هر ۲۴ ساعت فقط یکبار قابل باز شدن است!"}, status=400)
                await db.execute(
                    "UPDATE users SET last_free_box_at=?, gh_power=gh_power+? WHERE tg_id=?",
                    (now_ts(), reward_gh, user["tg_id"]),
                )
            else:
                cur = await db.execute(
                    "UPDATE users SET balance_dark=balance_dark-?, gh_power=gh_power+? WHERE tg_id=? AND balance_dark>=?",
                    (cost, reward_gh, user["tg_id"], cost),
                )
                if cur.rowcount == 0:
                    return web.json_response({"error": f"موجودی دارک کافی نیست (نیاز به {int(cost)} DARK)"}, status=400)
            await db.execute(
                "INSERT INTO lucky_box_opens (user_tg_id, box_type, cost_dark, reward_gh, is_empty, slot_index, opened_at) VALUES (?,?,?,?,?,?,?)",
                (user["tg_id"], box_type, cost, reward_gh, 1 if is_empty else 0, slot_idx, now_ts()),
            )
            await db.commit()
        return web.json_response({
            "ok": True,
            "box_type": box_type,
            "reward_gh": reward_gh,
            "is_empty": is_empty,
            "slot_index": slot_idx,
            "total_items": len(pool),
        })

    app.router.add_post("/api/boxes/open", handle_box_open)
    app.router.add_post("/api/gift/redeem", handle_gift_redeem)
    app.router.add_post("/api/tasks/referral_milestone", handle_ref_milestone)
    app.router.add_post("/api/tasks/wallet_bonus", handle_wallet_bonus)
    app.router.add_post("/api/miner/start", handle_miner_start)
    app.router.add_post("/api/miner/claim", handle_miner_claim)
    app.router.add_post("/api/tasks/daily", handle_daily)
    app.router.add_post("/api/tasks/claim", handle_task_claim)
    app.router.add_post("/api/withdraw", handle_withdraw)
    return app


# ============================================================
# BACKGROUND LOOPS: 5-MIN RENDER KEEP-ALIVE + 12-HOUR AUTO BACKUP
# ============================================================
async def keepalive_loop():
    """Sends a strong keep-alive ping every 5 minutes (300s) so Render never sleeps."""
    target = f"{APP_URL}/keepalive" if APP_URL else f"http://127.0.0.1:{PORT}/keepalive"
    while True:
        await asyncio.sleep(300)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(target, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                    logger.info("Keep-alive ping -> %s (%s)", target, resp.status)
            cfg = await get_cfg()
            await set_cfg("keepalive_count", str(int(cfg.get("keepalive_count", "0")) + 1))
        except Exception as e:
            logger.warning("Keep-alive ping error: %s", e)


async def auto_backup_loop(bot_app: Application):
    """Automatically sends full JSON backup of all users & bot state to Admin every 12 hours."""
    while True:
        await asyncio.sleep(600)
        try:
            cfg = await get_cfg()
            hours = max(1.0, float(cfg.get("backup_hours", "12")))
            last_ts = float(cfg.get("last_backup_ts", "0"))
            if now_ts() - last_ts >= hours * 3600:
                raw, u_cnt, supply = await build_backup_json()
                bio = io.BytesIO(raw.encode("utf-8"))
                bio.name = f"dark-auto-backup-{datetime.now().strftime('%Y%m%d-%H%M')}.json"
                await bot_app.bot.send_document(
                    chat_id=ADMIN_ID,
                    document=bio,
                    caption=f"🕛 بکاپ خودکار ۱۲ ساعته ایردراپ دارک\n👥 کاربران: {u_cnt}\n💎 موجودی کل: {supply:.2f} DARK",
                )
                await set_cfg("last_backup_ts", str(now_ts()))
                logger.info("12h auto backup delivered to admin %s", ADMIN_ID)
        except Exception as e:
            logger.warning("Auto backup failed: %s", e)


async def main():
    global BOT_USERNAME
    if not BOT_TOKEN:
        raise RuntimeError("Missing BOT_TOKEN environment variable! Set BOT_TOKEN in Render Environment.")

    await init_db()
    bot_app = Application.builder().token(BOT_TOKEN).build()
    bot_app.add_handler(CommandHandler("start", cmd_start))
    bot_app.add_handler(CommandHandler("app", cmd_app))
    bot_app.add_handler(CommandHandler("admin", cmd_admin))
    bot_app.add_handler(CallbackQueryHandler(on_callback))
    bot_app.add_handler(MessageHandler(filters.Document.ALL, on_admin_document))
    bot_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_admin_text))

    await bot_app.initialize()
    me = await bot_app.bot.get_me()
    BOT_USERNAME = me.username or "DarkAirdropBot"

    # Register Bot Commands menu + Mini App corner Menu Button next to keyboard!
    try:
        await bot_app.bot.set_my_commands(
            [
                BotCommand("start", "شروع و نمایش منوی دارک توکن / Start"),
                BotCommand("app", "ورود مستقیم به مینی اپ / Open Mini App"),
                BotCommand("admin", "پنل مدیریت (ویژه ادمین) / Admin Panel"),
            ]
        )
        if APP_URL and APP_URL.startswith("https://"):
            await bot_app.bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(
                    text="مینی اپ",
                    web_app=WebAppInfo(url=APP_URL),
                )
            )
            logger.info("Chat Menu Button (Mini App) registered -> %s", APP_URL)
        else:
            logger.warning("Skipping MenuButtonWebApp because APP_URL is not HTTPS: %r", APP_URL)
    except Exception as e:
        logger.warning("Failed to set commands/menu button: %s", e)

    await bot_app.start()
    await bot_app.updater.start_polling(drop_pending_updates=True)

    web_app = build_web_app(bot_app)
    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info("Dark Airdrop running on port %s as @%s", PORT, BOT_USERNAME)

    async def miner_full_reminder_loop():
        """Every 60s checks active miners whose 24h tank filled up and sends Telegram reminder."""
        while True:
            await asyncio.sleep(60)
            try:
                cfg = await get_cfg()
                async with aiosqlite.connect(DB_PATH) as db:
                    db.row_factory = aiosqlite.Row
                    rows = await db.execute_fetchall(
                        "SELECT * FROM users WHERE miner_active=1 AND miner_full_notified=0"
                    )
                    for r in rows:
                        u = dict(r)
                        m = compute_miner(u, cfg)
                        if not m["is_full"]:
                            continue
                        await db.execute(
                            "UPDATE users SET miner_active=0, miner_full_notified=1 WHERE tg_id=?",
                            (u["tg_id"],),
                        )
                        await db.commit()
                        txt = (
                            f"⛏ <b>Your Dark Token Miner Tank is Full!</b>\n\nCollected: <b>{m['capacity']:.2f} DARK</b>\nOpen the Mini App to claim and restart!"
                            if u.get("language") == "en"
                            else f"⛏ <b>مخزن ماینر دارک توکن شما پر شد!</b>\n\nمقدار جمع‌شده: <b>{m['capacity']:.2f} DARK</b>\nماینر خودکار متوقف شده است. وارد مینی اپ شوید و توکن‌ها را دریافت کنید!"
                        )
                        try:
                            await bot_app.bot.send_message(chat_id=int(u["tg_id"]), text=txt, parse_mode="HTML")
                        except Exception as se:
                            logger.warning("Full tank notify failed for %s: %s", u["tg_id"], se)
            except Exception as e:
                logger.warning("miner_full_reminder_loop error: %s", e)

    bg_tasks = [
        asyncio.create_task(keepalive_loop()),
        asyncio.create_task(auto_backup_loop(bot_app)),
        asyncio.create_task(miner_full_reminder_loop()),
    ]

    try:
        await asyncio.Event().wait()
    finally:
        for t in bg_tasks:
            t.cancel()
        await runner.cleanup()
        await bot_app.updater.stop()
        await bot_app.stop()
        await bot_app.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
