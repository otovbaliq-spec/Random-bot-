"""Tanishuv Chat Bot — bitta faylli Aiogram 3 implementatsiyasi (v2).

Ishga tushirish: .env yoki Railway Variables sozlang, pip install -r requirements.txt, python bot.py

Muhit o'zgaruvchilari:
  BOT_TOKEN, ADMIN_IDS (vergul bilan), DATABASE_PATH, FREE_DAILY_LIKES,
  ANONYMOUS_CHAT_ENABLED, ONLINE_MINUTES (default 5), SEEN_DAYS (default 7), LOG_LEVEL
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import aiosqlite
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton,
    Message, ReplyKeyboardMarkup, ReplyKeyboardRemove,
)
from dotenv import load_dotenv

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip().strip("\"'").strip()
ADMIN_IDS = {int(item.strip()) for item in os.getenv("ADMIN_IDS", "").split(",") if item.strip().isdigit()}
DATABASE_PATH = os.getenv("DATABASE_PATH", "tanishuv.sqlite3")
FREE_DAILY_LIKES = max(0, int(os.getenv("FREE_DAILY_LIKES", "20")))
ANONYMOUS_CHAT_ENABLED = os.getenv("ANONYMOUS_CHAT_ENABLED", "true").lower() in {"1", "true", "yes"}
ONLINE_MINUTES = max(1, int(os.getenv("ONLINE_MINUTES", "5")))
SEEN_DAYS = max(0, int(os.getenv("SEEN_DAYS", "7")))

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("tanishuv_bot")
router = Router()

# ---------------------------------------------------------------- menyu
BTN_RANDOM = "🎲 Tasodifiy chat"
BTN_MATCHES = "💞 Matchlarim"
BTN_DISCOVER = "🔎 Tanishuv"
BTN_PROFILE = "👤 Mening profilim"
BTN_PREMIUM = "⭐ Premium"
BTN_HELP = "⚙️ Yordam"
BTN_ADMIN = "🛠 Admin"


def menu_for(tg_id: int) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=BTN_RANDOM), KeyboardButton(text=BTN_MATCHES)],
        [KeyboardButton(text=BTN_DISCOVER), KeyboardButton(text=BTN_PROFILE)],
        [KeyboardButton(text=BTN_PREMIUM), KeyboardButton(text=BTN_HELP)],
    ]
    if tg_id in ADMIN_IDS:
        rows.append([KeyboardButton(text=BTN_ADMIN)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


CONTACT_KB = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="📱 Kontaktni yuborish", request_contact=True)]],
    resize_keyboard=True, one_time_keyboard=True,
)
RANDOM_KB = InlineKeyboardMarkup(inline_keyboard=[[
    InlineKeyboardButton(text="⏭ Keyingi", callback_data="random:next"),
    InlineKeyboardButton(text="⛔ Tugatish", callback_data="cend"),
]])
END_KB = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⛔ Chatni tugatish", callback_data="cend")]])

AGE_RANGES = [(18, 20), (20, 25), (25, 30), (30, 35), (35, 40), (40, 50), (50, 99)]


class Registration(StatesGroup):
    contact = State()
    confirm_name = State()
    name = State()
    age = State()
    gender = State()
    preference = State()
    region = State()
    bio = State()
    photo = State()


class AdminBulk(StatesGroup):
    confirmation = State()


# ---------------------------------------------------------------- yordamchi funksiyalar
def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return now_utc().isoformat()


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def ago_text(diff: timedelta) -> str:
    seconds = max(0, int(diff.total_seconds()))
    if seconds < 3600:
        return f"{max(1, seconds // 60)} daqiqa oldin"
    if seconds < 86400:
        return f"{seconds // 3600} soat oldin"
    return f"{seconds // 86400} kun oldin"


def is_online(last_active: str | None) -> bool:
    dt = parse_iso(last_active)
    return bool(dt) and (now_utc() - dt) <= timedelta(minutes=ONLINE_MINUTES)


def dot(last_active: str | None) -> str:
    """Yashil — online, qizil — offline."""
    return "🟢" if is_online(last_active) else "🔴"


def presence(last_active: str | None) -> str:
    if is_online(last_active):
        return "🟢 Online"
    dt = parse_iso(last_active)
    return f"🔴 Offline · {ago_text(now_utc() - dt)}" if dt else "🔴 Offline"


def age_label(low: int, high: int) -> str:
    return f"{low}+" if high >= 99 else f"{low}–{high}"


def profile_age(profile: aiosqlite.Row) -> str:
    keys = profile.keys()
    if "age_min" in keys and profile["age_min"] is not None and profile["age_max"] is not None:
        return age_label(profile["age_min"], profile["age_max"])
    try:
        born = date.fromisoformat(profile["birth_date"])
        today = date.today()
        return str(today.year - born.year - ((today.month, today.day) < (born.month, born.day)))
    except (ValueError, TypeError, KeyError):
        return "?"


def gender_label(value: str) -> str:
    return {"m": "Erkak", "f": "Ayol", "any": "Barchasi"}.get(value, value)


def is_admin(tg_id: int) -> bool:
    return tg_id in ADMIN_IDS


def profile_keyboard(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="❤️ Like", callback_data=f"like:{user_id}"),
        InlineKeyboardButton(text="➡️ O‘tkazish", callback_data=f"skip:{user_id}"),
    ], [
        InlineKeyboardButton(text="🚫 Bloklash", callback_data=f"block:{user_id}"),
        InlineKeyboardButton(text="⚠️ Shikoyat", callback_data=f"report:{user_id}"),
    ]])


def chat_button(peer_id: int, text: str = "💬 Suhbatni boshlash") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=text, callback_data=f"chat:{peer_id}")]])


def profile_text(profile: aiosqlite.Row, last_active: str | None = None) -> str:
    district = f", {profile['district']}" if profile["district"] else ""
    bio = profile["bio"] or "Bio kiritilmagan"
    lines = [f"{profile['display_name']}, {profile_age(profile)} yosh"]
    if last_active:
        lines.append(presence(last_active))
    lines.append(f"📍 {profile['region']}{district}")
    lines += ["", bio]
    return "\n".join(lines)


async def send_card(bot: Bot, chat_id: int, profile: aiosqlite.Row, caption: str, markup: InlineKeyboardMarkup | None) -> None:
    if profile["photo_file_id"]:
        await bot.send_photo(chat_id, profile["photo_file_id"], caption=caption, reply_markup=markup)
    else:
        await bot.send_message(chat_id, caption, reply_markup=markup)


async def drop_buttons(message: Message) -> None:
    try:
        await message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass


# ---------------------------------------------------------------- baza
async def connect() -> aiosqlite.Connection:
    db = await aiosqlite.connect(DATABASE_PATH)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA foreign_keys = ON")
    await db.execute("PRAGMA busy_timeout = 5000")
    return db


async def ensure_column(db: aiosqlite.Connection, table: str, column: str, ddl: str) -> None:
    cols = {row["name"] for row in await (await db.execute(f"PRAGMA table_info({table})")).fetchall()}
    if column not in cols:
        await db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


async def init_db() -> None:
    Path(DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)
    db = await connect()
    try:
        await db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER NOT NULL UNIQUE,
            role TEXT NOT NULL DEFAULT 'user',
            status TEXT NOT NULL DEFAULT 'registration',
            created_at TEXT NOT NULL,
            last_active_at TEXT NOT NULL,
            notifications_enabled INTEGER NOT NULL DEFAULT 1,
            phone TEXT,
            tg_first_name TEXT,
            tg_last_name TEXT,
            tg_username TEXT,
            contact_verified INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS profiles (
            user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            display_name TEXT NOT NULL,
            birth_date TEXT NOT NULL DEFAULT '',
            age_min INTEGER,
            age_max INTEGER,
            gender TEXT NOT NULL CHECK(gender IN ('m','f')),
            preference TEXT NOT NULL CHECK(preference IN ('m','f','any')),
            region TEXT NOT NULL,
            district TEXT NOT NULL DEFAULT '',
            bio TEXT NOT NULL DEFAULT '',
            photo_file_id TEXT
        );
        CREATE TABLE IF NOT EXISTS likes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            to_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            UNIQUE(from_user_id,to_user_id), CHECK(from_user_id != to_user_id)
        );
        CREATE TABLE IF NOT EXISTS matches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_a_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            user_b_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            UNIQUE(user_a_id,user_b_id), CHECK(user_a_id < user_b_id)
        );
        CREATE TABLE IF NOT EXISTS blocks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            blocker_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            blocked_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            created_at TEXT NOT NULL,
            UNIQUE(blocker_id,blocked_id), CHECK(blocker_id != blocked_id)
        );
        CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reporter_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            reported_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            source TEXT NOT NULL,
            starts_at TEXT NOT NULL,
            ends_at TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            note TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_telegram_id INTEGER NOT NULL,
            action TEXT NOT NULL,
            target_telegram_id INTEGER,
            details TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS random_queue (
            user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            queued_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS random_pairs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_a_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            user_b_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            UNIQUE(user_a_id,user_b_id), CHECK(user_a_id < user_b_id)
        );
        CREATE TABLE IF NOT EXISTS seen (
            viewer_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            target_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            seen_at TEXT NOT NULL,
            PRIMARY KEY(viewer_id,target_id)
        );
        CREATE TABLE IF NOT EXISTS active_chats (
            user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            peer_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            mode TEXT NOT NULL,
            first_sent INTEGER NOT NULL DEFAULT 0
        );
        """)
        # Eski bazalar uchun migratsiya
        await ensure_column(db, "users", "phone", "TEXT")
        await ensure_column(db, "users", "tg_first_name", "TEXT")
        await ensure_column(db, "users", "tg_last_name", "TEXT")
        await ensure_column(db, "users", "tg_username", "TEXT")
        await ensure_column(db, "users", "contact_verified", "INTEGER NOT NULL DEFAULT 0")
        await ensure_column(db, "profiles", "age_min", "INTEGER")
        await ensure_column(db, "profiles", "age_max", "INTEGER")
        await ensure_column(db, "likes", "status", "TEXT NOT NULL DEFAULT 'pending'")
        await db.executescript("""
        CREATE INDEX IF NOT EXISTS idx_users_status ON users(status);
        CREATE INDEX IF NOT EXISTS idx_users_last_active ON users(last_active_at);
        CREATE INDEX IF NOT EXISTS idx_profile_gender ON profiles(gender,preference);
        CREATE INDEX IF NOT EXISTS idx_likes_from_date ON likes(from_user_id,created_at);
        CREATE INDEX IF NOT EXISTS idx_likes_to_status ON likes(to_user_id,status);
        CREATE INDEX IF NOT EXISTS idx_subscriptions_user_status ON subscriptions(user_id,status);
        """)
        await db.commit()
    finally:
        await db.close()


async def get_user(db: aiosqlite.Connection, telegram_id: int, create: bool = True) -> aiosqlite.Row | None:
    row = await (await db.execute("SELECT * FROM users WHERE telegram_id=?", (telegram_id,))).fetchone()
    if row is None and create:
        stamp = now_iso()
        await db.execute("INSERT INTO users(telegram_id,created_at,last_active_at) VALUES(?,?,?)", (telegram_id, stamp, stamp))
        await db.commit()
        row = await (await db.execute("SELECT * FROM users WHERE telegram_id=?", (telegram_id,))).fetchone()
    elif row is not None:
        await db.execute("UPDATE users SET last_active_at=? WHERE id=?", (now_iso(), row["id"]))
        await db.commit()
        row = await (await db.execute("SELECT * FROM users WHERE id=?", (row["id"],))).fetchone()
    return row


async def get_profile(db: aiosqlite.Connection, user_id: int) -> aiosqlite.Row | None:
    return await (await db.execute("SELECT * FROM profiles WHERE user_id=?", (user_id,))).fetchone()


async def premium_active(db: aiosqlite.Connection, user_id: int) -> bool:
    stamp = now_iso()
    row = await (await db.execute(
        "SELECT id FROM subscriptions WHERE user_id=? AND status='active' AND (ends_at IS NULL OR ends_at>?) ORDER BY ends_at IS NOT NULL, ends_at DESC LIMIT 1",
        (user_id, stamp),
    )).fetchone()
    await db.execute("UPDATE subscriptions SET status='expired' WHERE user_id=? AND status='active' AND ends_at IS NOT NULL AND ends_at<=?", (user_id, stamp))
    await db.commit()
    return row is not None


async def is_blocked(db: aiosqlite.Connection, first: int, second: int) -> bool:
    row = await (await db.execute("SELECT 1 FROM blocks WHERE (blocker_id=? AND blocked_id=?) OR (blocker_id=? AND blocked_id=?) LIMIT 1", (first, second, second, first))).fetchone()
    return row is not None


async def audit(db: aiosqlite.Connection, admin_tg: int, action: str, target_tg: int | None, details: str) -> None:
    await db.execute("INSERT INTO audit_logs(admin_telegram_id,action,target_telegram_id,details,created_at) VALUES(?,?,?,?,?)", (admin_tg, action, target_tg, details, now_iso()))


# ---- faol suhbat (bazada saqlanadi, bot qayta ishga tushsa ham yo‘qolmaydi)
async def get_chat(db: aiosqlite.Connection, user_id: int) -> aiosqlite.Row | None:
    return await (await db.execute("SELECT * FROM active_chats WHERE user_id=?", (user_id,))).fetchone()


async def set_chat(db: aiosqlite.Connection, user_id: int, peer_id: int, mode: str) -> None:
    await db.execute(
        "INSERT INTO active_chats(user_id,peer_id,mode,first_sent) VALUES(?,?,?,0) "
        "ON CONFLICT(user_id) DO UPDATE SET peer_id=excluded.peer_id, mode=excluded.mode, first_sent=0",
        (user_id, peer_id, mode),
    )


async def clear_chat(db: aiosqlite.Connection, user_id: int) -> None:
    await db.execute("DELETE FROM active_chats WHERE user_id=?", (user_id,))


async def mark_first_sent(user_id: int) -> None:
    db = await connect()
    try:
        await db.execute("UPDATE active_chats SET first_sent=1 WHERE user_id=?", (user_id,))
        await db.commit()
    finally:
        await db.close()


async def active_pair(db: aiosqlite.Connection, user_id: int) -> aiosqlite.Row | None:
    return await (await db.execute("SELECT user_a_id,user_b_id FROM random_pairs WHERE active=1 AND (user_a_id=? OR user_b_id=?) LIMIT 1", (user_id, user_id))).fetchone()


async def end_random_pair(db: aiosqlite.Connection, user_id: int) -> int | None:
    row = await active_pair(db, user_id)
    if not row:
        return None
    peer = row["user_b_id"] if row["user_a_id"] == user_id else row["user_a_id"]
    await db.execute("UPDATE random_pairs SET active=0 WHERE user_a_id=? AND user_b_id=?", (min(user_id, peer), max(user_id, peer)))
    await clear_chat(db, user_id)
    await db.execute("DELETE FROM active_chats WHERE user_id=? AND mode='random'", (peer,))
    return peer


async def close_relations(db: aiosqlite.Connection, first: int, second: int) -> None:
    """Bloklashdan keyin Match, anonim juftlik va faol chatlarni yopadi."""
    a, b = sorted((first, second))
    await db.execute("UPDATE matches SET active=0 WHERE user_a_id=? AND user_b_id=?", (a, b))
    await db.execute("UPDATE random_pairs SET active=0 WHERE user_a_id=? AND user_b_id=?", (a, b))
    await db.execute("DELETE FROM active_chats WHERE (user_id=? AND peer_id=?) OR (user_id=? AND peer_id=?)", (first, second, second, first))


async def create_match(db: aiosqlite.Connection, first: int, second: int) -> None:
    a, b = sorted((first, second))
    await db.execute(
        "INSERT INTO matches(user_a_id,user_b_id,active,created_at) VALUES(?,?,1,?) ON CONFLICT(user_a_id,user_b_id) DO UPDATE SET active=1",
        (a, b, now_iso()),
    )


# ---------------------------------------------------------------- profillarni ko‘rsatish
async def render_profile(message: Message, profile: aiosqlite.Row, user_id: int, last_active: str | None) -> None:
    caption = profile_text(profile, last_active)
    if profile["photo_file_id"]:
        await message.answer_photo(profile["photo_file_id"], caption=caption, reply_markup=profile_keyboard(user_id))
    else:
        await message.answer(caption, reply_markup=profile_keyboard(user_id))


async def show_next(message: Message, tg_id: int) -> None:
    """tg_id — profil so‘ralayotgan haqiqiy foydalanuvchi (callback.message.from_user bot bo‘lib qoladi)."""
    db = await connect()
    try:
        user = await get_user(db, tg_id)
        mine = await get_profile(db, user["id"])
        if not mine or user["status"] != "active":
            await message.answer("Avval /start orqali profilingizni yarating.")
            return
        since = (now_utc() - timedelta(days=SEEN_DAYS)).isoformat()
        sql = """
        SELECT p.*, u.id AS target_id, u.last_active_at AS last_active
        FROM profiles p JOIN users u ON u.id=p.user_id
        WHERE u.status='active' AND u.id!=?
          AND (?='any' OR p.gender=?)
          AND (p.preference=? OR p.preference='any')
          AND NOT EXISTS (SELECT 1 FROM likes l WHERE l.from_user_id=? AND l.to_user_id=u.id)
          AND NOT EXISTS (SELECT 1 FROM seen s WHERE s.viewer_id=? AND s.target_id=u.id AND s.seen_at>?)
          AND NOT EXISTS (SELECT 1 FROM blocks b WHERE (b.blocker_id=? AND b.blocked_id=u.id) OR (b.blocker_id=u.id AND b.blocked_id=?))
        ORDER BY u.last_active_at DESC LIMIT 1
        """
        row = await (await db.execute(sql, (
            user["id"], mine["preference"], mine["preference"], mine["gender"],
            user["id"], user["id"], since, user["id"], user["id"],
        ))).fetchone()
        if not row:
            await message.answer("Hozircha mos yangi profil topilmadi. Keyinroq yana urinib ko‘ring.")
            return
        await db.execute("INSERT OR REPLACE INTO seen(viewer_id,target_id,seen_at) VALUES(?,?,?)", (user["id"], row["target_id"], now_iso()))
        await db.commit()
        await render_profile(message, row, row["target_id"], row["last_active"])
    finally:
        await db.close()


# ---------------------------------------------------------------- ro‘yxatdan o‘tish
@router.message(CommandStart())
async def start(message: Message, state: FSMContext) -> None:
    await state.clear()
    db = await connect()
    try:
        user = await get_user(db, message.from_user.id)
        profile = await get_profile(db, user["id"])
        if user["status"] == "banned":
            await message.answer("Hisobingiz cheklangan. Savollar bo‘lsa, administratorga murojaat qiling.")
            return
        if profile and user["status"] in ("active", "hidden"):
            await message.answer("Xush kelibsiz!", reply_markup=menu_for(message.from_user.id))
            return
    finally:
        await db.close()
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ 18+ tasdiqlayman", callback_data="age:yes"),
        InlineKeyboardButton(text="❌ Yo‘q", callback_data="age:no"),
    ]])
    await message.answer(
        "Tanishuv Chat Bot faqat 18 yoshdan kattalar uchun. Davom etish orqali 18+ ekaningizni va xizmat qoidalariga roziligingizni tasdiqlaysiz.\n\n"
        "Bot boshqa foydalanuvchilarga Telegram username yoki telefon raqamingizni uzatmaydi. Xavfsizlik va shikoyatlarni ko‘rib chiqish maqsadida zarur texnik ma’lumotlar saqlanishi mumkin.",
        reply_markup=keyboard,
    )


@router.callback_query(F.data.startswith("age:"))
async def age_confirm(callback: CallbackQuery, state: FSMContext) -> None:
    if callback.data == "age:no":
        await callback.message.answer("Xizmatdan foydalanish uchun 18 yosh yoki undan katta bo‘lish talab qilinadi.")
        await callback.answer()
        return
    await state.set_state(Registration.contact)
    await callback.message.answer(
        "Telegram akkauntingizni tasdiqlaymiz. Pastdagi “📱 Kontaktni yuborish” tugmasini bosing — ismingiz va kontaktingiz Telegramdan olinadi.\n\n"
        "🔒 Telefon raqamingiz boshqa foydalanuvchilarga ko‘rsatilmaydi.",
        reply_markup=CONTACT_KB,
    )
    await callback.answer()


@router.message(Registration.contact, F.contact)
async def registration_contact(message: Message, state: FSMContext) -> None:
    contact = message.contact
    if contact.user_id != message.from_user.id:
        await message.answer("Iltimos, faqat o‘zingizning kontaktingizni pastdagi tugma orqali yuboring.", reply_markup=CONTACT_KB)
        return
    phone = contact.phone_number if contact.phone_number.startswith("+") else f"+{contact.phone_number}"
    first = (contact.first_name or message.from_user.first_name or "").strip()
    last = (contact.last_name or message.from_user.last_name or "").strip()
    full_name = " ".join(part for part in (first, last) if part)[:60] or "Foydalanuvchi"
    db = await connect()
    try:
        user = await get_user(db, message.from_user.id)
        await db.execute(
            "UPDATE users SET phone=?, tg_first_name=?, tg_last_name=?, tg_username=?, contact_verified=1 WHERE id=?",
            (phone, first, last, message.from_user.username, user["id"]),
        )
        await db.commit()
    finally:
        await db.close()
    await state.update_data(name=full_name)
    await state.set_state(Registration.confirm_name)
    await message.answer("✅ Telegram akkauntingiz tasdiqlandi.", reply_markup=ReplyKeyboardRemove())
    await message.answer(
        f"Telegramdagi ismingiz: {full_name}\nProfilingizda shu ism ko‘rinsinmi?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Ha", callback_data="name:yes"),
            InlineKeyboardButton(text="✏️ Boshqa ism", callback_data="name:edit"),
        ]]),
    )


@router.message(Registration.contact)
async def registration_contact_reminder(message: Message) -> None:
    await message.answer("Davom etish uchun pastdagi “📱 Kontaktni yuborish” tugmasini bosing.", reply_markup=CONTACT_KB)


def age_keyboard() -> InlineKeyboardMarkup:
    buttons = [InlineKeyboardButton(text=age_label(lo, hi), callback_data=f"agr:{lo}:{hi}") for lo, hi in AGE_RANGES]
    return InlineKeyboardMarkup(inline_keyboard=[buttons[i:i + 3] for i in range(0, len(buttons), 3)])


async def ask_age(message: Message, state: FSMContext) -> None:
    await state.set_state(Registration.age)
    await message.answer("Yoshingiz qaysi oraliqda?", reply_markup=age_keyboard())


@router.callback_query(Registration.confirm_name, F.data.in_({"name:yes", "name:edit"}))
async def registration_name_confirm(callback: CallbackQuery, state: FSMContext) -> None:
    await drop_buttons(callback.message)
    if callback.data == "name:edit":
        await state.set_state(Registration.name)
        await callback.message.answer("Ko‘rinadigan ismingizni yozing (2–60 belgi):")
    else:
        await ask_age(callback.message, state)
    await callback.answer()


@router.message(Registration.name)
async def registration_name(message: Message, state: FSMContext) -> None:
    value = (message.text or "").strip()
    if not 2 <= len(value) <= 60:
        await message.answer("Ism 2–60 belgi bo‘lishi kerak.")
        return
    await state.update_data(name=value)
    await ask_age(message, state)


@router.callback_query(Registration.age, F.data.startswith("agr:"))
async def registration_age(callback: CallbackQuery, state: FSMContext) -> None:
    try:
        _, low, high = callback.data.split(":")
        pair = (int(low), int(high))
    except ValueError:
        await callback.answer()
        return
    if pair not in AGE_RANGES or pair[0] < 18:
        await callback.answer("Noto‘g‘ri oraliq.", show_alert=True)
        return
    await state.update_data(age_min=pair[0], age_max=pair[1])
    await state.set_state(Registration.gender)
    await drop_buttons(callback.message)
    await callback.message.answer("Jinsingizni tanlang:", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Erkak", callback_data="gender:m"),
        InlineKeyboardButton(text="Ayol", callback_data="gender:f"),
    ]]))
    await callback.answer()


@router.callback_query(Registration.gender, F.data.startswith("gender:"))
async def registration_gender(callback: CallbackQuery, state: FSMContext) -> None:
    value = callback.data.split(":", 1)[1]
    if value not in ("m", "f"):
        await callback.answer()
        return
    await state.update_data(gender=value)
    await state.set_state(Registration.preference)
    await drop_buttons(callback.message)
    await callback.message.answer("Kimlar bilan tanishmoqchisiz?", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Erkaklar", callback_data="pref:m"),
        InlineKeyboardButton(text="Ayollar", callback_data="pref:f"),
    ], [InlineKeyboardButton(text="Barchasi", callback_data="pref:any")]]))
    await callback.answer()


@router.callback_query(Registration.preference, F.data.startswith("pref:"))
async def registration_preference(callback: CallbackQuery, state: FSMContext) -> None:
    value = callback.data.split(":", 1)[1]
    if value not in ("m", "f", "any"):
        await callback.answer()
        return
    await state.update_data(preference=value)
    await state.set_state(Registration.region)
    await drop_buttons(callback.message)
    await callback.message.answer("Viloyat va tumanni vergul bilan kiriting (masalan: Toshkent shahri, Chilonzor). Aniq manzil yoki GPS yubormang.")
    await callback.answer()


@router.message(Registration.region)
async def registration_region(message: Message, state: FSMContext) -> None:
    parts = [part.strip() for part in (message.text or "").split(",", 1)]
    if not parts[0] or len(parts[0]) > 80 or (len(parts) > 1 and len(parts[1]) > 80):
        await message.answer("Hudud ma’lumotini qaytadan yozing.")
        return
    await state.update_data(region=parts[0], district=parts[1] if len(parts) == 2 else "")
    await state.set_state(Registration.bio)
    await message.answer("O‘zingiz haqingizda qisqa ma’lumot yozing (500 belgigacha). Bio bo‘lmasa '-' yuboring.")


@router.message(Registration.bio)
async def registration_bio(message: Message, state: FSMContext) -> None:
    bio = (message.text or "").strip()
    if not bio or len(bio) > 500:
        await message.answer("Bio 1–500 belgi bo‘lsin (yoki '-' yuboring).")
        return
    await state.update_data(bio="" if bio == "-" else bio)
    await state.set_state(Registration.photo)
    await message.answer("📷 Profil rasmingizni yuboring (ixtiyoriy).", reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="⏭ Rasmsiz davom etish", callback_data="photo:skip"),
    ]]))


async def finish_registration(target: Message, tg_id: int, state: FSMContext, photo_id: str | None) -> None:
    data = await state.get_data()
    needed = ("name", "age_min", "age_max", "gender", "preference", "region", "district", "bio")
    if not all(key in data for key in needed):
        await state.clear()
        await target.answer("Ro‘yxatdan o‘tish ma’lumotlari yo‘qolgan. Iltimos, /start bosib qaytadan boshlang.")
        return
    db = await connect()
    try:
        user = await get_user(db, tg_id)
        await db.execute(
            """INSERT INTO profiles(user_id,display_name,birth_date,age_min,age_max,gender,preference,region,district,bio,photo_file_id)
            VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET display_name=excluded.display_name,
            age_min=excluded.age_min,age_max=excluded.age_max,gender=excluded.gender,preference=excluded.preference,
            region=excluded.region,district=excluded.district,bio=excluded.bio,photo_file_id=excluded.photo_file_id""",
            (user["id"], data["name"], "", data["age_min"], data["age_max"], data["gender"], data["preference"], data["region"], data["district"], data["bio"], photo_id),
        )
        await db.execute("UPDATE users SET status='active' WHERE id=? AND status!='banned'", (user["id"],))
        await db.commit()
    finally:
        await db.close()
    await state.clear()
    await target.answer("🎉 Profilingiz yaratildi va faollashtirildi!", reply_markup=menu_for(tg_id))


@router.message(Registration.photo, F.photo)
async def registration_photo(message: Message, state: FSMContext) -> None:
    await finish_registration(message, message.from_user.id, state, message.photo[-1].file_id)


@router.callback_query(Registration.photo, F.data == "photo:skip")
async def registration_photo_skip(callback: CallbackQuery, state: FSMContext) -> None:
    await drop_buttons(callback.message)
    await finish_registration(callback.message, callback.from_user.id, state, None)
    await callback.answer()


@router.message(Registration.photo)
async def registration_photo_reminder(message: Message) -> None:
    await message.answer("Rasm yuboring yoki “Rasmsiz davom etish” tugmasini bosing.")


# ---------------------------------------------------------------- profil
@router.message(F.text == BTN_PROFILE)
async def my_profile(message: Message) -> None:
    db = await connect()
    try:
        user = await get_user(db, message.from_user.id)
        profile = await get_profile(db, user["id"])
        if not profile:
            await message.answer("Avval /start orqali ro‘yxatdan o‘ting.")
            return
        premium = await premium_active(db, user["id"])
        text = profile_text(profile, now_iso())
        text += f"\n\nHolat: {'Premium' if premium else 'Bepul'}"
        text += "\n✅ Telegram tasdiqlangan" if user["contact_verified"] else ""
        text += "\n⚠️ Profil yashirilgan" if user["status"] == "hidden" else ""
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🙈 Yashirish", callback_data="profile:hide"),
            InlineKeyboardButton(text="👁 Ko‘rsatish", callback_data="profile:show"),
        ], [InlineKeyboardButton(text="🗑 Profilni o‘chirish", callback_data="profile:delete")]])
        if profile["photo_file_id"]:
            await message.answer_photo(profile["photo_file_id"], caption=text, reply_markup=keyboard)
        else:
            await message.answer(text + "\n\n📷 Rasm qo‘shish uchun shu yerga rasm yuboring.", reply_markup=keyboard)
    finally:
        await db.close()


@router.message(F.photo)
async def save_photo(message: Message) -> None:
    db = await connect()
    try:
        user = await get_user(db, message.from_user.id)
        if not await get_profile(db, user["id"]):
            await message.answer("Avval /start orqali ro‘yxatdan o‘ting.")
            return
        if await get_chat(db, user["id"]):
            await message.answer("Chatda faqat matnli xabarlar qo‘llab-quvvatlanadi.")
            return
        await db.execute("UPDATE profiles SET photo_file_id=? WHERE user_id=?", (message.photo[-1].file_id, user["id"]))
        await db.commit()
        await message.answer("Profil rasmingiz saqlandi.")
    finally:
        await db.close()


@router.callback_query(F.data.startswith("profile:"))
async def profile_action(callback: CallbackQuery) -> None:
    action = callback.data.split(":", 1)[1]
    db = await connect()
    try:
        user = await get_user(db, callback.from_user.id)
        if action == "delete":
            await db.execute("DELETE FROM users WHERE id=?", (user["id"],))
            await db.commit()
            await callback.message.answer("Profil va unga bog‘liq ma’lumotlar o‘chirildi. Qayta boshlash uchun /start bosing.", reply_markup=ReplyKeyboardRemove())
        elif user["status"] in ("active", "hidden"):
            status = "hidden" if action == "hide" else "active"
            await db.execute("UPDATE users SET status=? WHERE id=?", (status, user["id"]))
            await db.commit()
            await callback.message.answer("Profil yashirildi." if status == "hidden" else "Profil yana ko‘rinadigan bo‘ldi.")
        else:
            await callback.answer("Bu amal hozir mavjud emas.", show_alert=True)
            return
    finally:
        await db.close()
    await callback.answer()


# ---------------------------------------------------------------- tanishuv, like, match
@router.message(F.text == BTN_DISCOVER)
async def discovery(message: Message) -> None:
    await show_next(message, message.from_user.id)


@router.callback_query(F.data.startswith("skip:"))
async def skip_profile(callback: CallbackQuery) -> None:
    await callback.answer("O‘tkazildi.")
    await drop_buttons(callback.message)
    await show_next(callback.message, callback.from_user.id)


@router.callback_query(F.data.startswith("like:"))
async def like_profile(callback: CallbackQuery) -> None:
    target_id = int(callback.data.split(":", 1)[1])
    db = await connect()
    kind = None
    notify = None
    try:
        user = await get_user(db, callback.from_user.id)
        if user["status"] != "active":
            await callback.answer("Like yuborish uchun profilingiz faol bo‘lishi kerak.", show_alert=True)
            return
        target = await (await db.execute(
            "SELECT u.telegram_id, p.display_name FROM users u JOIN profiles p ON p.user_id=u.id WHERE u.id=? AND u.status='active'", (target_id,))).fetchone()
        if not target or target_id == user["id"] or await is_blocked(db, user["id"], target_id):
            await callback.answer("Bu profil hozir mavjud emas.", show_alert=True)
            return
        existing = await (await db.execute("SELECT 1 FROM likes WHERE from_user_id=? AND to_user_id=?", (user["id"], target_id))).fetchone()
        if existing:
            kind = "dup"
        else:
            if not await premium_active(db, user["id"]) and FREE_DAILY_LIKES:
                since = now_utc().replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
                count = await (await db.execute("SELECT COUNT(*) FROM likes WHERE from_user_id=? AND created_at>=?", (user["id"], since))).fetchone()
                if count[0] >= FREE_DAILY_LIKES:
                    await callback.answer("Bugungi bepul Like limitingiz tugadi.", show_alert=True)
                    return
            await db.execute("INSERT INTO likes(from_user_id,to_user_id,created_at,status) VALUES(?,?,?,'pending')", (user["id"], target_id, now_iso()))
            reverse = await (await db.execute(
                "SELECT 1 FROM likes WHERE from_user_id=? AND to_user_id=? AND status IN ('pending','accepted')", (target_id, user["id"]))).fetchone()
            if reverse:
                await db.execute("UPDATE likes SET status='accepted' WHERE (from_user_id=? AND to_user_id=?) OR (from_user_id=? AND to_user_id=?)",
                                 (user["id"], target_id, target_id, user["id"]))
                await create_match(db, user["id"], target_id)
                kind = "match"
                mine = await get_profile(db, user["id"])
                notify = (target["telegram_id"], mine["display_name"] if mine else "Foydalanuvchi", user["id"])
            else:
                kind = "liked"
                mine = await get_profile(db, user["id"])
                notify = (target["telegram_id"], mine, user["id"])
        await db.commit()
    finally:
        await db.close()

    await drop_buttons(callback.message)
    if kind == "dup":
        await callback.answer("Siz bu profilga avval Like bosgansiz.")
    elif kind == "match":
        await callback.answer("💞 Match!")
        await callback.message.answer(f"💞 Sizlarda o‘zaro Match! {target['display_name']} bilan suhbatni boshlashingiz mumkin.", reply_markup=chat_button(target_id))
        try:
            await callback.bot.send_message(notify[0], f"💞 Sizda yangi Match bor! {notify[1]} bilan suhbatni boshlang.", reply_markup=chat_button(notify[2]))
        except Exception:
            log.info("Match notification failed for telegram id %s", notify[0])
    else:
        await callback.answer("❤️ Like yuborildi.")
        if notify and notify[1]:
            tg_target, liker_profile, liker_id = notify
            markup = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="✅ Qabul qilish", callback_data=f"lk:acc:{liker_id}"),
                InlineKeyboardButton(text="❌ Rad etish", callback_data=f"lk:rej:{liker_id}"),
            ]])
            caption = "❤️ Sizni yoqtirishdi!\n\n" + profile_text(liker_profile, now_iso()) + "\n\nQabul qilasizmi?"
            try:
                await send_card(callback.bot, tg_target, liker_profile, caption, markup)
            except Exception:
                log.info("Like notification failed for telegram id %s", tg_target)
    await show_next(callback.message, callback.from_user.id)


@router.callback_query(F.data.startswith("lk:"))
async def like_response(callback: CallbackQuery) -> None:
    try:
        _, action, liker_raw = callback.data.split(":")
        liker_id = int(liker_raw)
    except ValueError:
        await callback.answer()
        return
    db = await connect()
    liker_tg = None
    my_name = "Foydalanuvchi"
    liker_name = ""
    try:
        me = await get_user(db, callback.from_user.id)
        like = await (await db.execute("SELECT 1 FROM likes WHERE from_user_id=? AND to_user_id=? AND status='pending'", (liker_id, me["id"]))).fetchone()
        liker = await (await db.execute(
            "SELECT u.telegram_id,u.status,p.display_name FROM users u JOIN profiles p ON p.user_id=u.id WHERE u.id=?", (liker_id,))).fetchone()
        if not like or not liker or me["status"] != "active":
            await drop_buttons(callback.message)
            await callback.answer("Bu so‘rov eskirgan yoki mavjud emas.", show_alert=True)
            return
        if action == "rej":
            await db.execute("UPDATE likes SET status='rejected' WHERE from_user_id=? AND to_user_id=?", (liker_id, me["id"]))
            await db.execute("INSERT OR REPLACE INTO seen(viewer_id,target_id,seen_at) VALUES(?,?,?)", (me["id"], liker_id, now_iso()))
            await db.commit()
        else:
            if liker["status"] != "active" or await is_blocked(db, me["id"], liker_id):
                await drop_buttons(callback.message)
                await callback.answer("Bu foydalanuvchi hozir mavjud emas.", show_alert=True)
                return
            await db.execute("UPDATE likes SET status='accepted' WHERE from_user_id=? AND to_user_id=?", (liker_id, me["id"]))
            await db.execute(
                "INSERT INTO likes(from_user_id,to_user_id,created_at,status) VALUES(?,?,?,'accepted') "
                "ON CONFLICT(from_user_id,to_user_id) DO UPDATE SET status='accepted'", (me["id"], liker_id, now_iso()))
            await create_match(db, me["id"], liker_id)
            mine = await get_profile(db, me["id"])
            my_name = mine["display_name"] if mine else my_name
            liker_tg, liker_name = liker["telegram_id"], liker["display_name"]
            await db.commit()
    finally:
        await db.close()
    await drop_buttons(callback.message)
    if action == "rej":
        await callback.answer("Rad etildi.")
        await callback.message.answer("❌ Rad etildi.")
        return
    await callback.answer("💞 Match!")
    await callback.message.answer(f"💞 Match! {liker_name} bilan endi suhbatlashishingiz mumkin.", reply_markup=chat_button(liker_id))
    try:
        await callback.bot.send_message(liker_tg, f"💞 {my_name} sizning yoqtirishingizni qabul qildi — sizlarda Match!", reply_markup=chat_button(me["id"]))
    except Exception:
        log.info("Accept notification failed for telegram id %s", liker_tg)


@router.message(F.text == BTN_MATCHES)
@router.message(Command("matches"))
async def show_matches(message: Message) -> None:
    db = await connect()
    try:
        user = await get_user(db, message.from_user.id)
        rows = await (await db.execute("""SELECT CASE WHEN m.user_a_id=? THEN m.user_b_id ELSE m.user_a_id END AS peer_id,
        p.display_name, u.last_active_at AS last_active
        FROM matches m
        JOIN users u ON u.id=CASE WHEN m.user_a_id=? THEN m.user_b_id ELSE m.user_a_id END
        JOIN profiles p ON p.user_id=u.id
        WHERE m.active=1 AND (m.user_a_id=? OR m.user_b_id=?) ORDER BY u.last_active_at DESC LIMIT 50""",
        (user["id"], user["id"], user["id"], user["id"]))).fetchall()
        if not rows:
            await message.answer("Hozircha faol Match yo‘q.")
            return
        buttons = [[InlineKeyboardButton(text=f"{dot(row['last_active'])} {row['display_name']}", callback_data=f"chat:{row['peer_id']}")] for row in rows]
        await message.answer("Suhbatni boshlash uchun Matchni tanlang:\n🟢 online · 🔴 offline", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    finally:
        await db.close()


@router.callback_query(F.data.startswith("chat:"))
async def choose_chat(callback: CallbackQuery) -> None:
    peer_id = int(callback.data.split(":", 1)[1])
    db = await connect()
    try:
        user = await get_user(db, callback.from_user.id)
        if user["status"] != "active":
            await callback.answer("Profilingiz faol emas.", show_alert=True)
            return
        current = await get_chat(db, user["id"])
        if current and current["mode"] == "random":
            await callback.answer("Avval anonim suhbatni /endchat bilan yakunlang.", show_alert=True)
            return
        a, b = sorted((user["id"], peer_id))
        valid = await (await db.execute("SELECT 1 FROM matches WHERE user_a_id=? AND user_b_id=? AND active=1", (a, b))).fetchone()
        peer = await (await db.execute(
            "SELECT p.display_name,u.last_active_at FROM users u JOIN profiles p ON p.user_id=u.id WHERE u.id=? AND u.status='active'", (peer_id,))).fetchone()
        if not valid or not peer or await is_blocked(db, user["id"], peer_id):
            await callback.answer("Faol Match mavjud emas.", show_alert=True)
            return
        await db.execute("DELETE FROM random_queue WHERE user_id=?", (user["id"],))
        await set_chat(db, user["id"], peer_id, "match")
        await db.commit()
    finally:
        await db.close()
    await callback.message.answer(
        f"💬 {peer['display_name']} bilan chat ochildi.\n{presence(peer['last_active_at'])}\n\nMatn yozing — xabaringiz suhbatdoshga yetkaziladi.",
        reply_markup=END_KB,
    )
    await callback.answer()


async def do_end_chat(bot: Bot, tg_id: int) -> None:
    peer_tg = None
    db = await connect()
    try:
        user = await get_user(db, tg_id)
        await db.execute("DELETE FROM random_queue WHERE user_id=?", (user["id"],))
        peer_id = await end_random_pair(db, user["id"])
        await clear_chat(db, user["id"])
        if peer_id:
            row = await (await db.execute("SELECT telegram_id FROM users WHERE id=?", (peer_id,))).fetchone()
            peer_tg = row["telegram_id"] if row else None
        await db.commit()
    finally:
        await db.close()
    if peer_tg:
        try:
            await bot.send_message(peer_tg, "Suhbatdoshingiz anonim chatni yakunladi.", reply_markup=menu_for(peer_tg))
        except Exception:
            pass


@router.message(Command("endchat"))
async def end_chat(message: Message) -> None:
    await do_end_chat(message.bot, message.from_user.id)
    await message.answer("Suhbat yakunlandi.", reply_markup=menu_for(message.from_user.id))


@router.callback_query(F.data == "cend")
async def end_chat_callback(callback: CallbackQuery) -> None:
    await do_end_chat(callback.bot, callback.from_user.id)
    await drop_buttons(callback.message)
    await callback.message.answer("Suhbat yakunlandi.", reply_markup=menu_for(callback.from_user.id))
    await callback.answer()


# ---------------------------------------------------------------- bloklash va shikoyat
@router.message(Command("block"))
async def block_command(message: Message) -> None:
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Foydalanish: /block TELEGRAM_ID. Chat ichida ham ‘Chatni tugatish’ orqali yopishingiz mumkin.")
        return
    db = await connect()
    try:
        user = await get_user(db, message.from_user.id)
        target = await (await db.execute("SELECT id FROM users WHERE telegram_id=?", (int(parts[1]),))).fetchone()
        if not target or target["id"] == user["id"]:
            await message.answer("Foydalanuvchi topilmadi.")
            return
        await db.execute("INSERT OR IGNORE INTO blocks(blocker_id,blocked_id,created_at) VALUES(?,?,?)", (user["id"], target["id"], now_iso()))
        await close_relations(db, user["id"], target["id"])
        await db.commit()
        await message.answer("Foydalanuvchi bloklandi; Match yopildi.")
    finally:
        await db.close()


@router.callback_query(F.data.startswith("block:"))
async def block_callback(callback: CallbackQuery) -> None:
    target_id = int(callback.data.split(":", 1)[1])
    db = await connect()
    try:
        user = await get_user(db, callback.from_user.id)
        if target_id == user["id"]:
            await callback.answer("Bu amal bajarilmadi.", show_alert=True)
            return
        await db.execute("INSERT OR IGNORE INTO blocks(blocker_id,blocked_id,created_at) VALUES(?,?,?)", (user["id"], target_id, now_iso()))
        await close_relations(db, user["id"], target_id)
        await db.commit()
    finally:
        await db.close()
    await callback.answer("Foydalanuvchi bloklandi.")
    await drop_buttons(callback.message)
    await show_next(callback.message, callback.from_user.id)


@router.callback_query(F.data.startswith("report:"))
async def report_callback(callback: CallbackQuery) -> None:
    target_id = int(callback.data.split(":", 1)[1])
    db = await connect()
    try:
        user = await get_user(db, callback.from_user.id)
        exists = await (await db.execute("SELECT 1 FROM users WHERE id=?", (target_id,))).fetchone()
        if exists and target_id != user["id"]:
            await db.execute("INSERT INTO reports(reporter_id,reported_id,reason,created_at) VALUES(?,?,?,?)", (user["id"], target_id, "Foydalanuvchi shikoyati", now_iso()))
            await db.commit()
    finally:
        await db.close()
    await callback.answer("Shikoyatingiz qabul qilindi.", show_alert=True)


# ---------------------------------------------------------------- tasodifiy anonim chat
PAIRED_TEXT = "🎲 Anonim suhbatdosh topildi! Xabarlaringiz anonim uzatiladi.\nKeyingi suhbatdosh uchun ⏭, tugatish uchun ⛔ yoki /endchat."


async def random_matchmake(tg_id: int) -> tuple[str, int | None]:
    db = await connect()
    peer_tg = None
    try:
        user = await get_user(db, tg_id)
        profile = await get_profile(db, user["id"])
        if not profile or user["status"] != "active":
            return "no_profile", None
        if await active_pair(db, user["id"]):
            return "busy", None
        await db.commit()
        await db.execute("BEGIN IMMEDIATE")
        candidates = await (await db.execute(
            "SELECT q.user_id,u.telegram_id FROM random_queue q JOIN users u ON u.id=q.user_id "
            "WHERE q.user_id!=? AND u.status='active' ORDER BY q.queued_at LIMIT 20", (user["id"],))).fetchall()
        peer = None
        for candidate in candidates:
            if not await is_blocked(db, user["id"], candidate["user_id"]):
                peer = candidate
                break
        if peer:
            a, b = sorted((user["id"], peer["user_id"]))
            await db.execute("DELETE FROM random_queue WHERE user_id IN (?,?)", (user["id"], peer["user_id"]))
            await db.execute(
                "INSERT INTO random_pairs(user_a_id,user_b_id,active,created_at) VALUES(?,?,1,?) "
                "ON CONFLICT(user_a_id,user_b_id) DO UPDATE SET active=1, created_at=excluded.created_at", (a, b, now_iso()))
            await set_chat(db, user["id"], peer["user_id"], "random")
            await set_chat(db, peer["user_id"], user["id"], "random")
            peer_tg = peer["telegram_id"]
        else:
            await clear_chat(db, user["id"])
            await db.execute("INSERT OR REPLACE INTO random_queue(user_id,queued_at) VALUES(?,?)", (user["id"], now_iso()))
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    finally:
        await db.close()
    return ("paired", peer_tg) if peer_tg else ("queued", None)


async def random_search(bot: Bot, tg_id: int, reply) -> None:
    status, peer_tg = await random_matchmake(tg_id)
    if status == "no_profile":
        await reply("Avval faol profil yarating (/start).")
    elif status == "busy":
        await reply("Siz allaqachon anonim chatdasiz. Tugatish: /endchat", reply_markup=RANDOM_KB)
    elif status == "paired":
        await reply(PAIRED_TEXT, reply_markup=RANDOM_KB)
        try:
            await bot.send_message(peer_tg, PAIRED_TEXT, reply_markup=RANDOM_KB)
        except Exception:
            log.info("Random pair notification failed for telegram id %s", peer_tg)
    else:
        await reply("🔍 Suhbatdosh qidirilmoqda... Topilganda xabar beramiz. Bekor qilish: /random_cancel")


@router.message(F.text == BTN_RANDOM)
async def random_info(message: Message) -> None:
    if not ANONYMOUS_CHAT_ENABLED:
        await message.answer("Tasodifiy chat vaqtincha o‘chirilgan.")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Roziman, qidirish", callback_data="random:join"),
        InlineKeyboardButton(text="Bekor", callback_data="random:cancel"),
    ]])
    await message.answer(
        "Tasodifiy chatda suhbatdoshingizga profilingiz, username va telefoningiz uzatilmaydi. Biroq xavfsizlik hamda shikoyatlarni tekshirish uchun bot zarur texnik ma’lumotlarni saqlashi mumkin. Davom etishga rozimisiz?",
        reply_markup=keyboard,
    )


@router.callback_query(F.data == "random:join")
async def random_join(callback: CallbackQuery) -> None:
    if not ANONYMOUS_CHAT_ENABLED:
        await callback.answer("Tasodifiy chat o‘chirilgan.", show_alert=True)
        return
    await callback.answer()
    await drop_buttons(callback.message)
    await random_search(callback.bot, callback.from_user.id, callback.message.answer)


@router.callback_query(F.data == "random:next")
async def random_next(callback: CallbackQuery) -> None:
    if not ANONYMOUS_CHAT_ENABLED:
        await callback.answer("Tasodifiy chat o‘chirilgan.", show_alert=True)
        return
    await callback.answer()
    await drop_buttons(callback.message)
    await do_end_chat(callback.bot, callback.from_user.id)
    await random_search(callback.bot, callback.from_user.id, callback.message.answer)


async def cancel_queue(tg_id: int) -> None:
    db = await connect()
    try:
        user = await get_user(db, tg_id)
        await db.execute("DELETE FROM random_queue WHERE user_id=?", (user["id"],))
        await db.commit()
    finally:
        await db.close()


@router.callback_query(F.data == "random:cancel")
async def random_cancel_callback(callback: CallbackQuery) -> None:
    await cancel_queue(callback.from_user.id)
    await drop_buttons(callback.message)
    await callback.message.answer("Tasodifiy chat navbati bekor qilindi.")
    await callback.answer()


@router.message(Command("random_cancel"))
async def random_cancel_command(message: Message) -> None:
    await cancel_queue(message.from_user.id)
    await message.answer("Tasodifiy chat navbati bekor qilindi.")


# ---------------------------------------------------------------- Premium
@router.message(F.text == BTN_PREMIUM)
async def premium_info(message: Message) -> None:
    await message.answer("Premium qo‘shimcha imkoniyatlarni beradi. Hozircha bot ichida to‘lov provayderi ulanmagan; shu sababli xarid qilib bo‘lmaydi. Admin faqat bepul sovg‘a Premium bera oladi.")


async def grant_premium(db: aiosqlite.Connection, user_id: int, days: int, admin_id: int, reason: str, source: str = "admin_gift") -> None:
    starts = now_utc()
    ends = (starts + timedelta(days=days)).isoformat() if days > 0 else None
    await db.execute("INSERT INTO subscriptions(user_id,source,starts_at,ends_at,status,note) VALUES(?,?,?,?,?,?)", (user_id, source, starts.isoformat(), ends, "active", reason))
    target = await (await db.execute("SELECT telegram_id FROM users WHERE id=?", (user_id,))).fetchone()
    await audit(db, admin_id, "grant_premium", target["telegram_id"] if target else None, f"days={days}; source={source}; reason={reason}")


# ---------------------------------------------------------------- admin
ADMIN_HELP = (
    "🛠 Admin buyruqlari:\n"
    "/user TG_ID — foydalanuvchi ma’lumoti\n"
    "/premium TG_ID KUN [sabab] — Premium berish (0 = muddatsiz)\n"
    "/free TG_ID [sabab] — Bepul tarifga o‘tkazish\n"
    "/bulk_premium KUN — barcha faol profillarga Premium\n"
    "/bulk_free — barcha Premiumlarni bekor qilish\n"
    "/ban TG_ID [sabab] · /unban TG_ID\n"
    "/reports — ochiq shikoyatlar · /resolve ID — shikoyatni yopish"
)


async def deny(message: Message) -> bool:
    """Admin bo‘lmasa rad etadi; True — rad etildi."""
    if is_admin(message.from_user.id):
        return False
    await message.answer("Bu buyruq faqat adminlar uchun.")
    return True


@router.message(F.text == BTN_ADMIN)
@router.message(Command("admin"))
async def admin_panel(message: Message) -> None:
    if await deny(message):
        return
    cutoff = (now_utc() - timedelta(minutes=ONLINE_MINUTES)).isoformat()
    today = now_utc().replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    db = await connect()
    try:
        async def one(sql: str, params: tuple = ()) -> int:
            return (await (await db.execute(sql, params)).fetchone())[0]
        total = await one("SELECT COUNT(*) FROM users")
        active = await one("SELECT COUNT(*) FROM users WHERE status='active'")
        online = await one("SELECT COUNT(*) FROM users WHERE last_active_at>?", (cutoff,))
        new_today = await one("SELECT COUNT(*) FROM users WHERE created_at>=?", (today,))
        premium = await one("SELECT COUNT(DISTINCT user_id) FROM subscriptions WHERE status='active' AND (ends_at IS NULL OR ends_at>?)", (now_iso(),))
        matches = await one("SELECT COUNT(*) FROM matches WHERE active=1")
        reports = await one("SELECT COUNT(*) FROM reports WHERE status='open'")
        banned = await one("SELECT COUNT(*) FROM users WHERE status='banned'")
    finally:
        await db.close()
    await message.answer(
        f"📊 Statistika\nJami: {total} (bugun +{new_today})\nFaol profil: {active}\n🟢 Online: {online}\n"
        f"⭐ Premium: {premium} · Bepul: {max(0, active - premium)}\n💞 Faol Match: {matches}\n"
        f"⚠️ Ochiq shikoyat: {reports}\n🚫 Bloklangan: {banned}\n\n{ADMIN_HELP}"
    )


@router.message(Command("user"))
async def admin_user(message: Message) -> None:
    if await deny(message):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Foydalanish: /user TELEGRAM_ID")
        return
    db = await connect()
    try:
        row = await (await db.execute("SELECT * FROM users WHERE telegram_id=?", (int(parts[1]),))).fetchone()
        if not row:
            await message.answer("Foydalanuvchi topilmadi.")
            return
        profile = await get_profile(db, row["id"])
        premium = await premium_active(db, row["id"])
        sub = await (await db.execute("SELECT source,ends_at FROM subscriptions WHERE user_id=? AND status='active' ORDER BY id DESC LIMIT 1", (row["id"],))).fetchone()
        sent = (await (await db.execute("SELECT COUNT(*) FROM likes WHERE from_user_id=?", (row["id"],))).fetchone())[0]
        got = (await (await db.execute("SELECT COUNT(*) FROM likes WHERE to_user_id=?", (row["id"],))).fetchone())[0]
        matches = (await (await db.execute("SELECT COUNT(*) FROM matches WHERE active=1 AND (user_a_id=? OR user_b_id=?)", (row["id"], row["id"]))).fetchone())[0]
        reports = (await (await db.execute("SELECT COUNT(*) FROM reports WHERE reported_id=?", (row["id"],))).fetchone())[0]
    finally:
        await db.close()
    tariff = "Bepul"
    if premium and sub:
        tariff = f"Premium ({sub['source']}, {'muddatsiz' if not sub['ends_at'] else 'gacha ' + sub['ends_at'][:10]})"
    lines = [
        f"👤 {profile['display_name'] if profile else '— profil yo‘q —'} · TG {row['telegram_id']}",
        f"{presence(row['last_active_at'])} · holat: {row['status']}",
        f"Tarif: {tariff}",
        f"Telefon: {row['phone'] or '—'} · username: @{row['tg_username']}" if row["tg_username"] else f"Telefon: {row['phone'] or '—'} · username: —",
        f"Kontakt tasdiqlangan: {'ha' if row['contact_verified'] else 'yo‘q'}",
        f"Like yuborgan: {sent} · olgan: {got} · Match: {matches} · shikoyat: {reports}",
        f"Ro‘yxatdan o‘tgan: {row['created_at'][:10]}",
    ]
    if profile:
        lines.insert(2, f"{profile_age(profile)} yosh · {gender_label(profile['gender'])} → {gender_label(profile['preference'])} · {profile['region']}")
    await message.answer("\n".join(lines))


@router.message(Command("premium"))
async def admin_premium(message: Message) -> None:
    if await deny(message):
        return
    parts = (message.text or "").split(maxsplit=3)
    if len(parts) < 3 or not parts[1].isdigit() or not parts[2].isdigit():
        await message.answer("Foydalanish: /premium TELEGRAM_ID KUN [sabab]. 0 = muddatsiz Premium.")
        return
    tg_id, days = int(parts[1]), int(parts[2])
    if days > 3650:
        await message.answer("Muddat 3650 kundan oshmasin.")
        return
    db = await connect()
    try:
        target = await (await db.execute("SELECT id FROM users WHERE telegram_id=?", (tg_id,))).fetchone()
        if not target:
            await message.answer("Foydalanuvchi topilmadi.")
            return
        await grant_premium(db, target["id"], days, message.from_user.id, parts[3] if len(parts) > 3 else "Admin sovg‘asi")
        await db.commit()
    finally:
        await db.close()
    await message.answer("Premium berildi; amal audit jurnaliga yozildi.")
    try:
        await message.bot.send_message(tg_id, "⭐ Sizga admin tomonidan Premium sovg‘a qilindi.")
    except Exception:
        pass


@router.message(Command("free"))
async def admin_free(message: Message) -> None:
    if await deny(message):
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer("Foydalanish: /free TELEGRAM_ID [sabab]")
        return
    tg_id = int(parts[1])
    db = await connect()
    try:
        target = await (await db.execute("SELECT id FROM users WHERE telegram_id=?", (tg_id,))).fetchone()
        if not target:
            await message.answer("Foydalanuvchi topilmadi.")
            return
        await db.execute("UPDATE subscriptions SET status='cancelled', ends_at=? WHERE user_id=? AND status='active'", (now_iso(), target["id"]))
        await audit(db, message.from_user.id, "set_free", tg_id, parts[2] if len(parts) > 2 else "")
        await db.commit()
    finally:
        await db.close()
    await message.answer("Foydalanuvchi Bepul tarifga o‘tkazildi.")


@router.message(Command("ban"))
async def admin_ban(message: Message) -> None:
    if await deny(message):
        return
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 2 or not parts[1].isdigit():
        await message.answer("Foydalanish: /ban TELEGRAM_ID [sabab]")
        return
    tg_id = int(parts[1])
    if tg_id in ADMIN_IDS:
        await message.answer("Adminni bloklab bo‘lmaydi.")
        return
    db = await connect()
    try:
        target = await (await db.execute("SELECT id FROM users WHERE telegram_id=?", (tg_id,))).fetchone()
        if not target:
            await message.answer("Foydalanuvchi topilmadi.")
            return
        await db.execute("UPDATE users SET status='banned' WHERE id=?", (target["id"],))
        await db.execute("DELETE FROM random_queue WHERE user_id=?", (target["id"],))
        await end_random_pair(db, target["id"])
        await clear_chat(db, target["id"])
        await db.execute("DELETE FROM active_chats WHERE peer_id=?", (target["id"],))
        await audit(db, message.from_user.id, "ban", tg_id, parts[2] if len(parts) > 2 else "")
        await db.commit()
    finally:
        await db.close()
    await message.answer("Foydalanuvchi bloklandi.")


@router.message(Command("unban"))
async def admin_unban(message: Message) -> None:
    if await deny(message):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Foydalanish: /unban TELEGRAM_ID")
        return
    db = await connect()
    try:
        target = await (await db.execute("SELECT id FROM users WHERE telegram_id=? AND status='banned'", (int(parts[1]),))).fetchone()
        if not target:
            await message.answer("Bloklangan foydalanuvchi topilmadi.")
            return
        has_profile = await get_profile(db, target["id"])
        await db.execute("UPDATE users SET status=? WHERE id=?", ("active" if has_profile else "registration", target["id"]))
        await audit(db, message.from_user.id, "unban", int(parts[1]), "")
        await db.commit()
    finally:
        await db.close()
    await message.answer("Foydalanuvchi blokdan chiqarildi.")


@router.message(Command("reports"))
async def admin_reports(message: Message) -> None:
    if await deny(message):
        return
    db = await connect()
    try:
        rows = await (await db.execute(
            "SELECT r.id,r.reason,r.created_at,ru.telegram_id AS reporter_tg,du.telegram_id AS reported_tg "
            "FROM reports r JOIN users ru ON ru.id=r.reporter_id JOIN users du ON du.id=r.reported_id "
            "WHERE r.status='open' ORDER BY r.id DESC LIMIT 10")).fetchall()
    finally:
        await db.close()
    if not rows:
        await message.answer("Ochiq shikoyatlar yo‘q.")
        return
    lines = [f"#{r['id']} · {r['created_at'][:16]} · shikoyatchi {r['reporter_tg']} → {r['reported_tg']}\n   {r['reason']}" for r in rows]
    await message.answer("⚠️ Ochiq shikoyatlar:\n" + "\n".join(lines) + "\n\n/user TG_ID, /ban TG_ID, /resolve ID")


@router.message(Command("resolve"))
async def admin_resolve(message: Message) -> None:
    if await deny(message):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Foydalanish: /resolve SHIKOYAT_ID")
        return
    db = await connect()
    try:
        cursor = await db.execute("UPDATE reports SET status='closed' WHERE id=? AND status='open'", (int(parts[1]),))
        await audit(db, message.from_user.id, "resolve_report", None, f"report_id={parts[1]}")
        await db.commit()
        changed = cursor.rowcount
    finally:
        await db.close()
    await message.answer("Shikoyat yopildi." if changed else "Ochiq shikoyat topilmadi.")


async def ask_bulk_confirmation(message: Message, state: FSMContext, mode: str, days: int) -> None:
    db = await connect()
    try:
        if mode == "premium":
            count = (await (await db.execute("SELECT COUNT(*) FROM users WHERE status='active'")).fetchone())[0]
            text = f"Tasdiqlaysizmi? Faol profilga ega {count} foydalanuvchiga {str(days) + ' kunlik' if days else 'muddatsiz'} sovg‘a Premium beriladi."
        else:
            count = (await (await db.execute("SELECT COUNT(DISTINCT user_id) FROM subscriptions WHERE status='active'")).fetchone())[0]
            text = f"Tasdiqlaysizmi? {count} foydalanuvchining faol Premium obunasi bekor qilinadi (Bepul tarifga qaytadi)."
    finally:
        await db.close()
    await state.set_state(AdminBulk.confirmation)
    await state.update_data(bulk_mode=mode, bulk_days=days)
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Tasdiqlash", callback_data="bulk:yes"),
        InlineKeyboardButton(text="❌ Bekor", callback_data="bulk:no"),
    ]])
    await message.answer(text + " Tasdiqsiz amal bajarilmaydi.", reply_markup=keyboard)


@router.message(Command("bulk_premium"))
async def bulk_premium(message: Message, state: FSMContext) -> None:
    if await deny(message):
        return
    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit() or int(parts[1]) > 3650:
        await message.answer("Foydalanish: /bulk_premium KUN (0 = muddatsiz). Faqat faol profillar tanlanadi.")
        return
    await ask_bulk_confirmation(message, state, "premium", int(parts[1]))


@router.message(Command("bulk_free"))
async def bulk_free(message: Message, state: FSMContext) -> None:
    if await deny(message):
        return
    await ask_bulk_confirmation(message, state, "free", 0)


@router.callback_query(AdminBulk.confirmation, F.data.startswith("bulk:"))
async def bulk_confirmation(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Ruxsat yo‘q.", show_alert=True)
        return
    await drop_buttons(callback.message)
    if callback.data == "bulk:no":
        await state.clear()
        await callback.message.answer("Ommaviy amal bekor qilindi.")
        await callback.answer()
        return
    data = await state.get_data()
    mode, days = data.get("bulk_mode"), int(data.get("bulk_days", -1))
    if mode not in ("premium", "free") or days < 0:
        await state.clear()
        await callback.answer("Tasdiqlash ma’lumoti topilmadi.", show_alert=True)
        return
    db = await connect()
    count = 0
    try:
        if mode == "free":
            count = (await (await db.execute("SELECT COUNT(DISTINCT user_id) FROM subscriptions WHERE status='active'")).fetchone())[0]
            await db.execute("UPDATE subscriptions SET status='cancelled', ends_at=? WHERE status='active'", (now_iso(),))
            await audit(db, callback.from_user.id, "bulk_free", None, f"users={count}")
            await db.commit()
        else:
            users = await (await db.execute("SELECT id FROM users WHERE status='active' ORDER BY id")).fetchall()
            for row in users:
                await grant_premium(db, row["id"], days, callback.from_user.id, "Ommaviy sovg‘a Premium", source="bulk_gift")
                count += 1
                if count % 100 == 0:
                    await db.commit()
            await db.commit()
    except Exception:
        await db.rollback()
        log.exception("Bulk operation failed")
        await callback.message.answer(f"Amal xatolik sabab to‘xtadi; {count} akkauntgacha qayta ishlangan bo‘lishi mumkin. Audit jurnalini tekshiring.")
        await state.clear()
        await callback.answer()
        return
    finally:
        await db.close()
    await state.clear()
    await callback.message.answer(f"Bajarildi: {count} foydalanuvchi " + ("Bepul tarifga o‘tkazildi." if mode == "free" else "Premium oldi."))
    await callback.answer()


# ---------------------------------------------------------------- yordam
@router.message(F.text == BTN_HELP)
async def help_menu(message: Message) -> None:
    text = (
        "Buyruqlar:\n/start — ro‘yxatdan o‘tish\n/matches — Matchlar\n/endchat — suhbatni yakunlash\n"
        "/random_cancel — anonim navbatni bekor qilish\n/block TELEGRAM_ID — foydalanuvchini bloklash\n\n"
        "🟢 — foydalanuvchi hozir online, 🔴 — offline.\n"
        "Suhbatda Telegram username va telefon raqami boshqa foydalanuvchiga uzatilmaydi. "
        "Xavf yoki qoidabuzarlik bo‘lsa profil ostidagi ‘Shikoyat’ tugmasidan foydalaning."
    )
    if is_admin(message.from_user.id):
        text += "\n\n" + ADMIN_HELP
    await message.answer(text)


# ---------------------------------------------------------------- xabarlarni uzatish
@router.message(F.text)
async def relay_message(message: Message) -> None:
    text = (message.text or "").strip()
    if not text or text.startswith("/"):
        return
    db = await connect()
    try:
        user = await get_user(db, message.from_user.id)
        if user["status"] == "banned":
            await message.answer("Hisobingiz cheklangan.")
            return
        chat = await get_chat(db, user["id"])
        if not chat:
            queued = await (await db.execute("SELECT 1 FROM random_queue WHERE user_id=?", (user["id"],))).fetchone()
            if queued:
                await message.answer("🔍 Hozir navbatdasiz. Juft topilgach suhbat boshlanadi.")
                return
            pair = await active_pair(db, user["id"])
            if not pair:
                await message.answer("Xabar yuborish uchun avval ‘Matchlarim’ yoki ‘Tasodifiy chat’dan suhbat boshlang.")
                return
            peer_guess = pair["user_b_id"] if pair["user_a_id"] == user["id"] else pair["user_a_id"]
            await set_chat(db, user["id"], peer_guess, "random")
            await db.commit()
            chat = await get_chat(db, user["id"])
        peer_id, mode = chat["peer_id"], chat["mode"]
        peer = await (await db.execute("SELECT telegram_id FROM users WHERE id=? AND status='active'", (peer_id,))).fetchone()
        valid = False
        if peer and user["status"] == "active" and not await is_blocked(db, user["id"], peer_id):
            a, b = sorted((user["id"], peer_id))
            table = "random_pairs" if mode == "random" else "matches"
            valid = await (await db.execute(f"SELECT 1 FROM {table} WHERE user_a_id=? AND user_b_id=? AND active=1", (a, b))).fetchone() is not None
        if not valid:
            await clear_chat(db, user["id"])
            await db.commit()
            await message.answer("Suhbat yopiq yoki foydalanuvchi bloklangan.", reply_markup=menu_for(message.from_user.id))
            return
        peer_chat = await get_chat(db, peer_id)
        needs_reply_button = mode == "match" and not (peer_chat and peer_chat["mode"] == "match" and peer_chat["peer_id"] == user["id"])
        mine = await get_profile(db, user["id"])
        my_name = mine["display_name"] if mine else "Foydalanuvchi"
        peer_tg, first_sent, my_id = peer["telegram_id"], chat["first_sent"], user["id"]
    finally:
        await db.close()

    body = text[:3800]
    outgoing = f"🕶 Anonim:\n{body}" if mode == "random" else f"💬 {my_name}:\n{body}"
    markup = chat_button(my_id, "↩️ Javob yozish") if needs_reply_button else None
    try:
        await message.bot.send_message(peer_tg, outgoing, reply_markup=markup)
    except Exception:
        await message.answer("Xabar yetkazilmadi. Suhbatdoshingiz botni bloklagan yoki botni ishga tushirmagan bo‘lishi mumkin.")
        return
    if not first_sent:
        # “Yuborildi” xabari suhbatning faqat birinchi xabaridan keyin chiqadi
        await mark_first_sent(my_id)
        await message.answer("✅ Xabar yuborildi.")


async def main() -> None:
    if not BOT_TOKEN or BOT_TOKEN == "replace_me":
        raise RuntimeError("BOT_TOKEN topilmadi. Railway Variables (yoki .env) ga BotFather tokenini kiriting.")
    await init_db()
    bot = Bot(BOT_TOKEN)
    dispatcher = Dispatcher()
    dispatcher.include_router(router)
    log.info("Bot ishga tushdi; database=%s; adminlar=%d", DATABASE_PATH, len(ADMIN_IDS))
    try:
        await bot.delete_webhook(drop_pending_updates=False)
        await dispatcher.start_polling(bot, allowed_updates=dispatcher.resolve_used_update_types())
    finally:
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        log.info("Bot to‘xtatildi")
