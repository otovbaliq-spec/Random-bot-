import asyncio
import io
import logging
import os
import re
import secrets
import sqlite3
import subprocess
import time
from html import escape

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile, CallbackQuery, ChatMemberUpdated, InlineKeyboardButton,
    InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup,
)
from PIL import Image, ImageDraw, ImageFont

# ================= SOZLAMALAR =================
BOT_TOKEN = os.getenv("BOT_TOKEN") or "9036067478:AAHsl35ovr73VCFTtIhvU3S4Ux1gFS7ffj0"
ADMIN_ID = int(os.getenv("ADMIN_ID") or 7740552653)
DB_PATH = os.getenv("DB_PATH") or "random_bot.db"
SPIN_SECONDS = 6
PAGE = 8

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("random_bot")

# ================= BAZA =================
db = sqlite3.connect(DB_PATH)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS numbers(
    id INTEGER PRIMARY KEY AUTOINCREMENT, number TEXT NOT NULL, user_id INTEGER,
    owner TEXT NOT NULL, status TEXT NOT NULL, receipt TEXT);
CREATE TABLE IF NOT EXISTS chats(id INTEGER PRIMARY KEY, title TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS winners(
    id INTEGER PRIMARY KEY AUTOINCREMENT, number_id INTEGER, number TEXT, owner TEXT,
    phone TEXT, method TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS prizes(
    id INTEGER PRIMARY KEY AUTOINCREMENT, photo TEXT NOT NULL, text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
""")
db.commit()
# Bir xil raqamlar ham alohida qatnashuvchi sifatida saqlanadi.
# Eski versiyada yaratilgan unique indexni ham migratsiya qilamiz.
db.execute("DROP INDEX IF EXISTS ux_number")
db.commit()


def q(sql, *args):
    return db.execute(sql, args).fetchall()


def one(sql, *args):
    return db.execute(sql, args).fetchone()


def run(sql, *args):
    cur = db.execute(sql, args)
    db.commit()
    return cur


def get_set(key, default="0"):
    row = one("SELECT value FROM settings WHERE key=?", key)
    return row["value"] if row else default


def put_set(key, value):
    run("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", key, str(value))


def pool():
    """Randomda qatnashadigan raqamlar: tasdiqlangan va hali yutmagan."""
    return q("SELECT * FROM numbers WHERE status='approved' AND id NOT IN "
             "(SELECT number_id FROM winners WHERE number_id IS NOT NULL) ORDER BY id")


# ================= HOLATLAR =================
class Reg(StatesGroup):
    name = State()
    phone = State()


class UserSt(StatesGroup):
    number = State()
    receipt = State()


class Adm(StatesGroup):
    chat = State()
    add_number = State()
    add_owner = State()
    edit_number = State()
    pick_number = State()
    interval = State()
    autopost = State()
    prize_photo = State()
    prize_text = State()


# ================= KLAVIATURALAR =================
A_CHATS = "📢 Guruh/Kanallar"
A_NUMBERS = "🔢 Raqamlar"
A_RANDOM = "🎰 Random nazorati"
A_USERS = "👥 Userlar nazorati"
A_WINNERS = "🏆 G'oliblar"
A_PRIZES = "🎁 Sovrinlar"
U_ADD = "➕ Raqam kiritish"
U_MINE = "📌 Mening raqamlarim"
U_NUMBERS = "🔢 Raqamlar ro'yxati"
U_WINNERS = "🏆 Tanlanganlar"
U_PRIZES = "🎁 Sovrinlar ro'yxati"
CANCEL = "❌ Bekor qilish"
NOT_MENU = ~F.text.in_({"📢 Guruh/Kanallar", "🔢 Raqamlar", "🎰 Random nazorati",
                        "👥 Userlar nazorati", "🏆 G'oliblar", "🎁 Sovrinlar", CANCEL})


def reply_kb(*rows):
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=t) for t in r] for r in rows], resize_keyboard=True)


def ikb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, callback_data=d) for t, d in r] for r in rows if r])


ADMIN_KB = reply_kb([A_CHATS, A_NUMBERS], [A_RANDOM, A_USERS], [A_WINNERS, A_PRIZES], [CANCEL])
USER_KB = reply_kb([U_ADD, U_MINE], [U_NUMBERS, U_WINNERS], [U_PRIZES, CANCEL])
REG_KB = ikb([("📝 Ro'yxatdan o'tish", "register")])
AGAIN_KB = ikb([("🔄 Yana aylantirish", "spin_again")])


def main_kb(uid):
    return ADMIN_KB if uid == ADMIN_ID else USER_KB


# ================= YORDAMCHI =================
async def safe(factory, retry=True):
    """Telegram xatosi botni to'xtatmasligi uchun."""
    try:
        return await factory()
    except TelegramRetryAfter as e:
        if retry:
            await asyncio.sleep(e.retry_after + 1)
            return await safe(factory, False)
    except TelegramAPIError as e:
        log.warning("Telegram xatosi: %s", e)
    return None


async def send_long(message: Message, title, lines, markup=None):
    if not lines:
        lines = ["Hozircha bo'sh."]
    chunk = f"<b>{title}</b>\n\n"
    for line in lines:
        if len(chunk) + len(line) > 3800:
            await message.answer(chunk)
            chunk = ""
        chunk += line + "\n"
    await message.answer(chunk, reply_markup=markup)


def winner_lines(admin=False):
    lines = []
    for i, w in enumerate(q("SELECT * FROM winners ORDER BY id"), 1):
        how = "🎰 random" if w["method"] == "random" else "👤 admin tanlovi"
        phone = f", {escape(w['phone'])}" if admin and w["phone"] else ""
        lines.append(f"{i}. <b>{w['number']}</b> — {escape(w['owner'])}{phone} "
                     f"({how}, {w['created']})")
    return lines


def number_lines():
    # G'olib tanlangach uning aynan shu qatordagi raqami o'yindan chiqadi.
    # Qolgan raqamlar admin g'oliblar ro'yxatini tozalaguncha faol qoladi.
    rows = q("SELECT * FROM numbers WHERE status='approved' AND id NOT IN "
              "(SELECT number_id FROM winners WHERE number_id IS NOT NULL) ORDER BY id")
    return [f"{i}. <b>{r['number']}</b> — {escape(r['owner'])}" for i, r in enumerate(rows, 1)]


# ================= VIDEO =================
def font(size):
    return ImageFont.load_default(size=size)


def make_video(numbers, winner):
    """Telegram uchun qayta aylanmaydigan, silliq 6 soniyalik MP4 animatsiya."""
    w, h, row = 480, 360, 90
    steps = 45
    # Lenta: g'olib aniq `steps` o'rnida to'xtaydi
    reel = [secrets.choice(numbers) for _ in range(steps + 3)]
    reel[steps] = winner

    def frame(pos, done=False):
        img = Image.new("RGB", (w, h), (18, 20, 45))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((35, 135, w - 35, 225), 18,
                            fill=(30, 140, 80) if done else (60, 55, 120),
                            outline=(255, 205, 60), width=4)
        base = int(pos)
        for k in range(base - 2, base + 3):
            if 0 <= k < len(reel):
                y = 180 + (k - pos) * row
                center = abs(y - 180) < 45
                d.text((w / 2, y), reel[k], anchor="mm", font=font(64 if center else 40),
                       fill=(255, 255, 255) if center else (130, 135, 175))
        d.rectangle((0, 0, w, 58), fill=(255, 205, 60))
        d.text((w / 2, 29), "WINNER!" if done else "RANDOM", anchor="mm",
               font=font(34), fill=(18, 20, 45))
        return img

    # 15 FPS: 5 soniya aylanish + 1 soniya g'olibni ko'rsatish.
    count, fps = 75, 15
    frames = [frame(steps * (1 - (1 - i / count) ** 3), False) for i in range(count)]
    frames.extend([frame(steps, True) for _ in range(fps)])

    # ffmpeg alohida thread'da chaqiriladi, shuning uchun bot polling'i qotib qolmaydi.
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
        "-r", str(fps), "-i", "-", "-an",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        # Pipe seek qilinmaydi, shuning uchun faststart o'rniga fragmented MP4.
        "-pix_fmt", "yuv420p", "-movflags", "+frag_keyframe+empty_moov",
        "-f", "mp4", "pipe:1",
    ]
    process = subprocess.Popen(command, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for image in frames:
            process.stdin.write(image.tobytes())
        process.stdin.close()
        video = process.stdout.read()
        error = process.stderr.read()
        process.wait()
    except Exception:
        process.kill()
        process.wait()
        raise
    if process.returncode != 0:
        raise RuntimeError(f"MP4 yaratilmadi: {error.decode(errors='replace')}")
    return video


# ================= RANDOM =================
draw_lock = asyncio.Lock()


def targets():
    return [ADMIN_ID] + [c["id"] for c in q("SELECT id FROM chats")]


def save_winner(n, method):
    user = one("SELECT phone FROM users WHERE id=?", n["user_id"])
    run("INSERT INTO winners(number_id,number,owner,phone,method,created) VALUES(?,?,?,?,?,?)",
        n["id"], n["number"], n["owner"], user["phone"] if user else "", method,
        time.strftime("%d.%m.%Y %H:%M", time.gmtime(time.time() + 5 * 3600)))


async def notify_winner(bot, n):
    if n["user_id"]:
        await safe(lambda: bot.send_message(
            n["user_id"],
            f"🎉 Tabriklaymiz! <b>{n['number']}</b> raqamingiz tanlandi!\n\n"
            "✅ Bu raqam o'yindan chiqarildi. Qolgan raqamlar randomda qatnashishda davom etadi.\n"
            "🔄 Yana yutish imkoniyati uchun «➕ Raqam kiritish» tugmasi orqali raqamingizni qayta yuboring.",
            reply_markup=USER_KB))


async def countdown(bot):
    msgs = []
    for chat in targets():
        m = await safe(lambda: bot.send_message(chat, "⏳ Random boshlanmoqda: <b>5</b>"))
        if m:
            msgs.append(m)
    for i in (4, 3, 2, 1):
        await asyncio.sleep(1)
        for m in msgs:
            await safe(lambda: m.edit_text(f"⏳ Random boshlanmoqda: <b>{i}</b>"), retry=False)
    await asyncio.sleep(1)
    for m in msgs:
        await safe(lambda: m.delete())


async def run_draw(bot: Bot, with_countdown=False):
    if draw_lock.locked():
        return "⏳ Random hozir aylanmoqda, kuting."
    async with draw_lock:
        if not pool():
            return "Randomda qatnashadigan tasdiqlangan raqam qolmadi."
        if with_countdown:
            await countdown(bot)
        items = pool()
        if not items:
            return "Randomda qatnashadigan tasdiqlangan raqam qolmadi."
        win = secrets.choice(items)

        # Tashqi ffmpeg/GIF ishlatmasdan Telegram xabarini yangilab jonli animatsiya qilamiz.
        # Bu Railway kabi serverlarda ham ishlaydi va chatda barcha ko'radi.
        sent = []
        for chat in targets():
            m = await safe(lambda: bot.send_message(
                chat, "🎰 <b>RANDOM BOSHLANDI</b>\n\n🔄 Raqamlar aylanmoqda..."))
            if m:
                sent.append(m)
        if not sent:
            return "Random xabari yuborilmadi. Keyinroq urinib ko'ring."

        # Har soniyada bitta yangilanish: Telegram limitlariga tushmaydi va qotmaydi.
        for step in range(max(1, SPIN_SECONDS - 1)):
            await asyncio.sleep(1)
            shown = secrets.choice(items)["number"]
            dots = "." * ((step % 3) + 1)
            spinning = (f"🎰 <b>RANDOM AYLANMOQDA{dots}</b>\n\n"
                        f"┏━━━━━━━━━━━━━━┓\n"
                        f"┃   🔢 <b>{shown}</b>   ┃\n"
                        f"┗━━━━━━━━━━━━━━┛\n\n"
                        f"⏳ {SPIN_SECONDS - step - 1} soniya qoldi...")
            for m in sent:
                await safe(lambda m=m: m.edit_text(spinning), retry=False)

        save_winner(win, "random")
        text = (f"🏆 Tanlangan raqam: <b>{win['number']}</b>\n"
                f"👤 {escape(win['owner'])}\n\n"
                "✅ Ushbu raqam o'yindan chiqarildi. Qolgan raqamlar qatnashishda davom etadi.")
        for m in sent:
            kb = AGAIN_KB if m.chat.id == ADMIN_ID else None
            await safe(lambda m=m, kb=kb: m.edit_text(text, reply_markup=kb))
        await notify_winner(bot, win)
    return None


async def post_list(bot):
    lines = number_lines()
    if not lines:
        return
    chunks, chunk = [], "🔢 <b>Qatnashayotgan raqamlar:</b>\n\n"
    for line in lines:
        if len(chunk) + len(line) > 3800:
            chunks.append(chunk)
            chunk = ""
        chunk += line + "\n"
    chunks.append(chunk)
    for c in q("SELECT id FROM chats"):
        for part in chunks:
            await safe(lambda: bot.send_message(c["id"], part))


async def scheduler(bot):
    """Avto random va avto-post."""
    while True:
        await asyncio.sleep(5)
        try:
            now = time.time()
            minutes = int(get_set("auto_min"))
            if minutes and now >= float(get_set("auto_next")) and not draw_lock.locked():
                put_set("auto_next", now + minutes * 60)
                error = await run_draw(bot)
                if error and not pool():
                    put_set("auto_min", 0)
                    await safe(lambda: bot.send_message(ADMIN_ID, f"Avto random to'xtadi: {error}"))
            hours = int(get_set("post_hours"))
            if hours and now >= float(get_set("post_next")):
                put_set("post_next", now + hours * 3600)
                await post_list(bot)
        except Exception:
            log.exception("Scheduler xatosi")


# ================= ROUTERLAR =================
events = Router()
admin = Router()
user = Router()
admin.message.filter(F.chat.type == "private", F.from_user.id == ADMIN_ID)
admin.callback_query.filter(F.from_user.id == ADMIN_ID)
user.message.filter(F.chat.type == "private")


@events.my_chat_member()
async def bot_added(ev: ChatMemberUpdated, bot: Bot):
    if ev.chat.type == "private":
        return
    status = ev.new_chat_member.status
    if status == "administrator" and ev.from_user.id == ADMIN_ID:
        await safe(lambda: bot.send_message(
            ADMIN_ID, f"Bot admin qilindi: <b>{escape(ev.chat.title or '')}</b>\nID: <code>{ev.chat.id}</code>",
            reply_markup=ikb([("➕ Ro'yxatga qo'shish", f"chat_add:{ev.chat.id}")])))
    elif status in ("left", "kicked"):
        run("DELETE FROM chats WHERE id=?", ev.chat.id)


# ---------- Admin menyu ----------
@admin.message(CommandStart())
@admin.message(Command("admin", "cancel"))
@admin.message(F.text == CANCEL)
async def admin_start(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("👑 Admin menyu", reply_markup=ADMIN_KB)


# A) Guruh/kanallar
def chats_view():
    rows = [[(f"🗑 {c['title'][:40]}", f"chat_del:{c['id']}")] for c in q("SELECT * FROM chats")]
    hours = int(get_set("post_hours"))
    instant = get_set("post_new", "1") == "1"
    rows += [[("➕ Qo'shish", "chat_new")],
             [("📤 Ro'yxatni hozir joylash", "post_now")],
             [(f"⏱ Avto-post: {f'har {hours} soatda' if hours else 'o‘chiq'}", "post_hours")],
             [(f"🆕 Yangi raqamni joylash: {'✅' if instant else '❌'}", "post_new")]]
    return "📢 <b>Guruh va kanallar</b>\n(o'chirish uchun ustiga bosing)", ikb(*rows)


@admin.message(F.text == A_CHATS)
async def a_chats(m: Message, state: FSMContext):
    await state.clear()
    text, kb = chats_view()
    await m.answer(text, reply_markup=kb)


@admin.callback_query(F.data == "chat_new")
async def chat_new(c: CallbackQuery, state: FSMContext):
    await state.set_state(Adm.chat)
    await c.message.answer(
        "Avval botni guruh/kanalga <b>admin</b> qiling. Keyin yuboring:\n"
        "• ID (-100...)\n• @username yoki https://t.me/username\n"
        "• yoki kanaldan bitta postni forward qiling\n\n"
        "Maxfiy (t.me/+...) havola ishlamaydi, ID yuboring.")
    await c.answer()


async def register_chat(bot: Bot, ref):
    try:
        chat = await bot.get_chat(ref)
        if chat.type == "private":
            return "Bu guruh yoki kanal emas."
        member = await bot.get_chat_member(chat.id, bot.id)
        if member.status != "administrator":
            return "Bot u yerda admin emas."
        if chat.type == "channel" and not getattr(member, "can_post_messages", False):
            return "Botga kanalda post joylash huquqini bering."
    except TelegramAPIError as e:
        return f"Chat topilmadi yoki ruxsat yo'q: {escape(str(e))}"
    run("INSERT OR REPLACE INTO chats(id,title) VALUES(?,?)", chat.id, chat.title or str(chat.id))
    return f"✅ Qo'shildi: {escape(chat.title or str(chat.id))}"


@admin.message(Adm.chat, NOT_MENU)
async def chat_input(m: Message, state: FSMContext, bot: Bot):
    origin = m.forward_origin
    ref = None
    if origin and getattr(origin, "chat", None):
        ref = origin.chat.id
    else:
        text = (m.text or "").strip()
        if re.fullmatch(r"-\d+", text):
            ref = int(text)
        elif found := re.search(r"t\.me/c/(\d+)", text):
            ref = int("-100" + found.group(1))
        elif found := re.fullmatch(r"(?:@|(?:https?://)?t\.me/)([A-Za-z]\w{3,})/?(?:\d+)?", text):
            ref = "@" + found.group(1)
    if ref is None:
        return await m.answer("Noto'g'ri format. ID, @username yoki forward yuboring.")
    result = await register_chat(bot, ref)
    if result.startswith("✅"):
        await state.clear()
    await m.answer(result)


@admin.callback_query(F.data.startswith("chat_add:"))
async def chat_add(c: CallbackQuery, bot: Bot):
    await c.answer()
    await c.message.answer(await register_chat(bot, int(c.data.split(":")[1])))


@admin.callback_query(F.data.startswith("chat_del:"))
async def chat_del(c: CallbackQuery):
    run("DELETE FROM chats WHERE id=?", int(c.data.split(":")[1]))
    text, kb = chats_view()
    await safe(lambda: c.message.edit_text(text, reply_markup=kb))
    await c.answer("O'chirildi")


@admin.callback_query(F.data == "post_now")
async def post_now(c: CallbackQuery, bot: Bot):
    if not q("SELECT 1 FROM chats") or not number_lines():
        return await c.answer("Chat yoki tasdiqlangan raqam yo'q", show_alert=True)
    await c.answer("Joylanmoqda...")
    await post_list(bot)


@admin.callback_query(F.data == "post_new")
async def post_new(c: CallbackQuery):
    put_set("post_new", "0" if get_set("post_new", "1") == "1" else "1")
    text, kb = chats_view()
    await safe(lambda: c.message.edit_text(text, reply_markup=kb))
    await c.answer()


@admin.callback_query(F.data == "post_hours")
async def post_hours(c: CallbackQuery, state: FSMContext):
    await state.set_state(Adm.autopost)
    await c.message.answer("Necha soatda bir ro'yxat joylansin? (0 = o'chirish)")
    await c.answer()


@admin.message(Adm.autopost, NOT_MENU)
async def autopost_input(m: Message, state: FSMContext):
    if not re.fullmatch(r"[0-9]{1,3}", m.text or ""):
        return await m.answer("0 dan 999 gacha son yuboring.")
    hours = int(m.text)
    put_set("post_hours", hours)
    put_set("post_next", time.time() + hours * 3600)
    await state.clear()
    await m.answer("✅ Saqlandi.")


# B) Raqamlar
def numbers_view(page):
    total = one("SELECT COUNT(*) c FROM numbers WHERE status='approved'")["c"]
    page = max(0, min(page, (total - 1) // PAGE))
    items = q("SELECT * FROM numbers WHERE status='approved' ORDER BY id LIMIT ? OFFSET ?",
              PAGE, page * PAGE)
    rows = [[(f"{n['number']} — {n['owner'][:30]}", f"num:{n['id']}")] for n in items]
    nav = []
    if page > 0:
        nav.append(("⬅️", f"nums:{page - 1}"))
    if (page + 1) * PAGE < total:
        nav.append(("➡️", f"nums:{page + 1}"))
    rows += [nav, [("➕ Raqam qo'shish", "num_new")]]
    return f"🔢 <b>Raqamlar</b>: {total} ta (sahifa {page + 1})", ikb(*rows)


@admin.message(F.text == A_NUMBERS)
async def a_numbers(m: Message, state: FSMContext):
    await state.clear()
    text, kb = numbers_view(0)
    await m.answer(text, reply_markup=kb)


@admin.callback_query(F.data.startswith("nums:"))
async def nums_page(c: CallbackQuery):
    text, kb = numbers_view(int(c.data.split(":")[1]))
    await safe(lambda: c.message.edit_text(text, reply_markup=kb))
    await c.answer()


@admin.callback_query(F.data.startswith("num:"))
async def num_open(c: CallbackQuery):
    n = one("SELECT * FROM numbers WHERE id=?", int(c.data.split(":")[1]))
    if not n:
        return await c.answer("Topilmadi", show_alert=True)
    await c.message.answer(
        f"Raqam: <b>{n['number']}</b>\nEga: {escape(n['owner'])}",
        reply_markup=ikb([("✏️ Tahrirlash", f"num_edit:{n['id']}"),
                          ("🗑 O'chirish", f"num_del:{n['id']}")]))
    await c.answer()


@admin.callback_query(F.data.startswith("num_del:"))
async def num_del(c: CallbackQuery):
    run("DELETE FROM numbers WHERE id=?", int(c.data.split(":")[1]))
    await safe(lambda: c.message.edit_text("🗑 Raqam o'chirildi."))
    await c.answer()


@admin.callback_query(F.data.startswith("num_edit:"))
async def num_edit(c: CallbackQuery, state: FSMContext):
    await state.set_state(Adm.edit_number)
    await state.update_data(id=int(c.data.split(":")[1]))
    await c.message.answer("Yangi raqamni yuboring (1–8 ta raqam yoki +998XXXXXXXXX):")
    await c.answer()


@admin.callback_query(F.data == "num_new")
async def num_new(c: CallbackQuery, state: FSMContext):
    await state.set_state(Adm.add_number)
    await c.message.answer("Qo'shiladigan raqamni yuboring (1–8 ta raqam yoki +998XXXXXXXXX):")
    await c.answer()


def normalize_entry_number(text):
    """Ro'yxatdagi qatnashuvchi raqamini tekshiradi va standartlaydi."""
    value = re.sub(r"[\s\-()]", "", text or "")
    if re.fullmatch(r"[0-9]{1,8}", value):
        return value
    if re.fullmatch(r"\+998[0-9]{9}", value):
        return value
    return None


def valid_number(text):
    return normalize_entry_number(text) is not None


def normalize_phone(text, require_plus=True):
    """O'zbekiston telefonini yagona +998XXXXXXXXX formatiga keltiradi."""
    # Bo'sh joy, tire va qavslarni qabul qilamiz: +998 99 899 36 00.
    raw = text or ""
    has_plus = raw.lstrip().startswith("+")
    if require_plus and not has_plus:
        return None
    value = re.sub(r"[\s\-()]", "", raw)
    if value.startswith("+"):
        value = value[1:]

    # To'liq raqam xalqaro kod bilan yuborilishi kerak: 998 + 9 ta raqam.
    if not re.fullmatch(r"998[0-9]{9}", value):
        return None
    return "+" + value


def taken(number):
    return one("SELECT 1 FROM numbers WHERE number=? AND status!='rejected'", number)


@admin.message(Adm.edit_number, NOT_MENU)
async def edit_input(m: Message, state: FSMContext):
    number = normalize_entry_number(m.text)
    if not number:
        return await m.answer("1–8 ta raqam yoki +998XXXXXXXXX formatida yuboring.")
    data = await state.get_data()
    run("UPDATE numbers SET number=? WHERE id=?", number, data["id"])
    await state.clear()
    await m.answer("✅ O'zgartirildi.")


@admin.message(Adm.add_number, NOT_MENU)
async def add_input(m: Message, state: FSMContext):
    number = normalize_entry_number(m.text)
    if not number:
        return await m.answer("1–8 ta raqam yoki +998XXXXXXXXX formatida yuboring.")
    await state.update_data(number=number)
    await state.set_state(Adm.add_owner)
    await m.answer("Egasining ism familiyasini yuboring:")


@admin.message(Adm.add_owner, NOT_MENU, F.text)
async def add_owner(m: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    owner = m.text.strip()[:60]
    run("INSERT INTO numbers(number,owner,status) VALUES(?,?,'approved')", data["number"], owner)
    await m.answer("✅ Qo'shildi.")
    await announce_number(bot, data["number"], owner)


async def announce_number(bot, number, owner):
    if get_set("post_new", "1") != "1":
        return
    for c in q("SELECT id FROM chats"):
        await safe(lambda: bot.send_message(
            c["id"], f"🆕 Yangi raqam: <b>{number}</b> — {escape(owner)}"))


# C) Random nazorati
def random_view():
    minutes = int(get_set("auto_min"))
    status = f"ishlamoqda, har {minutes} daqiqada" if minutes else "to'xtatilgan"
    return (f"🎰 <b>Random nazorati</b>\nQatnashuvchi raqamlar: {len(pool())}\nAvto random: {status}",
            ikb([("🎲 Hozir aylantirish", "spin_now")],
                [("▶️ Avto boshlash", "auto_start"), ("⏹ To'xtatish", "auto_stop")],
                [("👤 Raqamni qo'lda tanlash", "pick")]))


@admin.message(F.text == A_RANDOM)
async def a_random(m: Message, state: FSMContext):
    await state.clear()
    text, kb = random_view()
    await m.answer(text, reply_markup=kb)


@admin.callback_query(F.data.in_({"spin_now", "spin_again"}))
async def spin(c: CallbackQuery, bot: Bot):
    if draw_lock.locked():
        return await c.answer("Random aylanmoqda, kuting", show_alert=True)
    again = c.data == "spin_again"
    await c.answer("Boshlandi")
    if again:
        await safe(lambda: c.message.edit_reply_markup(reply_markup=None))
    error = await run_draw(bot, with_countdown=again)
    if error:
        await c.message.answer(error)


@admin.callback_query(F.data == "auto_start")
async def auto_start(c: CallbackQuery, state: FSMContext):
    await state.set_state(Adm.interval)
    await c.message.answer("Necha daqiqada bir random aylansin? (1–10080)")
    await c.answer()


@admin.message(Adm.interval, NOT_MENU)
async def interval_input(m: Message, state: FSMContext):
    if not re.fullmatch(r"[0-9]{1,5}", m.text or "") or not 1 <= int(m.text) <= 10080:
        return await m.answer("1 dan 10080 gacha son yuboring.")
    put_set("auto_next", time.time() + int(m.text) * 60)
    put_set("auto_min", int(m.text))
    await state.clear()
    await m.answer(f"▶️ Avto random yoqildi. Birinchisi {m.text} daqiqadan keyin.")


@admin.callback_query(F.data == "auto_stop")
async def auto_stop(c: CallbackQuery):
    put_set("auto_min", 0)
    text, kb = random_view()
    await safe(lambda: c.message.edit_text(text, reply_markup=kb))
    await c.answer("To'xtatildi")


@admin.callback_query(F.data == "pick")
async def pick(c: CallbackQuery, state: FSMContext):
    await state.set_state(Adm.pick_number)
    await c.message.answer("Tanlanadigan raqamni yuboring.\n"
                           "ℹ️ Natija hammaga «admin tanlovi» deb e'lon qilinadi.")
    await c.answer()


@admin.message(Adm.pick_number, NOT_MENU)
async def pick_input(m: Message, state: FSMContext, bot: Bot):
    number = normalize_entry_number(m.text)
    n = next((x for x in pool() if x["number"] == number), None)
    if not n:
        return await m.answer("Bunday qatnashuvchi raqam yo'q.")
    await state.clear()
    save_winner(n, "admin")
    text = (f"👤 <b>Admin tanlovi</b> (random emas)\nRaqam: <b>{n['number']}</b>\n"
            f"Ism: {escape(n['owner'])}")
    for chat in targets():
        await safe(lambda: bot.send_message(chat, text))
    await notify_winner(bot, n)


# D) Userlar nazorati
def review_kb(nid):
    return ikb([("✅ Tasdiqlash", f"ok:{nid}"), ("❌ Rad etish", f"no:{nid}")])


async def send_review(bot, n):
    u = one("SELECT * FROM users WHERE id=?", n["user_id"])
    text = (f"💳 To'lov tekshiruvi\nRaqam: <b>{n['number']}</b>\nIsm: {escape(n['owner'])}\n"
            f"Tel: {escape(u['phone']) if u else '-'}")
    if n["receipt"]:
        await safe(lambda: bot.send_photo(ADMIN_ID, n["receipt"], caption=text,
                                          reply_markup=review_kb(n["id"])))
    else:
        await safe(lambda: bot.send_message(ADMIN_ID, text + "\n(chek yuborilmagan)",
                                            reply_markup=review_kb(n["id"])))


@admin.message(F.text == A_USERS)
async def a_users(m: Message, state: FSMContext, bot: Bot):
    await state.clear()
    total = one("SELECT COUNT(*) c FROM users")["c"]
    pending = q("SELECT * FROM numbers WHERE status='pending' ORDER BY id LIMIT 10")
    count = one("SELECT COUNT(*) c FROM numbers WHERE status='pending'")["c"]
    await m.answer(f"👥 Userlar: {total}\n⏳ Kutayotgan raqamlar: {count}"
                   + ("\nDastlabki 10 tasi:" if count > 10 else ""))
    for n in pending:
        await send_review(bot, n)


@admin.callback_query(F.data.startswith(("ok:", "no:")))
async def review(c: CallbackQuery, bot: Bot):
    action, nid = c.data.split(":")
    status = "approved" if action == "ok" else "rejected"
    changed = run("UPDATE numbers SET status=? WHERE id=? AND status='pending'",
                  status, int(nid)).rowcount
    await safe(lambda: c.message.edit_reply_markup(reply_markup=None))
    if not changed:
        return await c.answer("Allaqachon ko'rib chiqilgan", show_alert=True)
    await c.answer("Bajarildi")
    n = one("SELECT * FROM numbers WHERE id=?", int(nid))
    verdict = "tasdiqlandi ✅" if action == "ok" else "rad etildi ❌"
    await c.message.answer(f"{n['number']} — {verdict}")
    await safe(lambda: bot.send_message(n["user_id"], f"<b>{n['number']}</b> raqamingiz {verdict}"))
    if action == "ok":
        await announce_number(bot, n["number"], n["owner"])


# E) G'oliblar
@admin.message(F.text == A_WINNERS)
async def a_winners(m: Message, state: FSMContext):
    await state.clear()
    await send_long(m, "🏆 Tanlanganlar", winner_lines(admin=True),
                    ikb([("♻️ Ro'yxatni tozalash", "win_clear")]))


@admin.callback_query(F.data == "win_clear")
async def win_clear(c: CallbackQuery):
    await c.message.answer("Ro'yxat tozalansinmi? Yutgan raqamlar yana qatnashadi.",
                           reply_markup=ikb([("Ha, tozalash", "win_clear_yes")]))
    await c.answer()


@admin.callback_query(F.data == "win_clear_yes")
async def win_clear_yes(c: CallbackQuery):
    run("DELETE FROM winners")
    await safe(lambda: c.message.edit_text("✅ Tozalandi."))
    await c.answer()


# F) Sovrinlar
def prize_kb(pid):
    return ikb([("📢 Guruh/kanallarga", f"pr_chats:{pid}"), ("👤 Userlarga", f"pr_users:{pid}")],
               [("📨 Hammaga", f"pr_all:{pid}"), ("🎯 Bitta chatga", f"pr_one:{pid}")],
               [("🗑 O'chirish", f"pr_del:{pid}")])


@admin.message(F.text == A_PRIZES)
async def a_prizes(m: Message, state: FSMContext):
    await state.clear()
    for p in q("SELECT * FROM prizes ORDER BY id"):
        await safe(lambda: m.answer_photo(p["photo"], caption=escape(p["text"]),
                                          reply_markup=prize_kb(p["id"])))
    await m.answer("🎁 Sovrinlar", reply_markup=ikb([("➕ Sovrin qo'shish", "pr_new")]))


@admin.callback_query(F.data == "pr_new")
async def pr_new(c: CallbackQuery, state: FSMContext):
    await state.set_state(Adm.prize_photo)
    await c.message.answer("Sovrin rasmini yuboring:")
    await c.answer()


@admin.message(Adm.prize_photo, NOT_MENU)
async def pr_photo(m: Message, state: FSMContext):
    if not m.photo:
        return await m.answer("Rasm yuboring.")
    await state.update_data(photo=m.photo[-1].file_id)
    await state.set_state(Adm.prize_text)
    await m.answer("Sovrin tavsifini yozing:")


@admin.message(Adm.prize_text, NOT_MENU, F.text)
async def pr_text(m: Message, state: FSMContext):
    data = await state.get_data()
    text = m.text[:700]
    pid = run("INSERT INTO prizes(photo,text) VALUES(?,?)", data["photo"], text).lastrowid
    await state.clear()
    await m.answer_photo(data["photo"], caption=escape(text), reply_markup=prize_kb(pid))


@admin.callback_query(F.data.startswith("pr_"))
async def pr_action(c: CallbackQuery, bot: Bot):
    action, *args = c.data.split(":")
    pid = int(args[0])
    p = one("SELECT * FROM prizes WHERE id=?", pid)
    if not p:
        return await c.answer("Sovrin topilmadi", show_alert=True)
    if action == "pr_del":
        run("DELETE FROM prizes WHERE id=?", pid)
        await safe(lambda: c.message.delete())
        return await c.answer("O'chirildi")
    if action == "pr_one":
        rows = [[(x["title"][:40], f"pr_to:{pid}:{x['id']}")] for x in q("SELECT * FROM chats")]
        if not rows:
            return await c.answer("Chat qo'shilmagan", show_alert=True)
        await c.message.answer("Qaysi chatga?", reply_markup=ikb(*rows))
        return await c.answer()
    ids = []
    if action == "pr_to":
        ids = [int(args[1])]
    if action in ("pr_chats", "pr_all"):
        ids += [x["id"] for x in q("SELECT id FROM chats")]
    if action in ("pr_users", "pr_all"):
        ids += [x["id"] for x in q("SELECT id FROM users")]
    await c.answer("Yuborilmoqda...")
    ok = 0
    for chat in ids:
        if await safe(lambda: bot.send_photo(chat, p["photo"], caption=escape(p["text"]))):
            ok += 1
        await asyncio.sleep(0.05)
    await c.message.answer(f"✅ Yuborildi: {ok}/{len(ids)}")


# ---------- User ----------
def registered(uid):
    return one("SELECT * FROM users WHERE id=?", uid)


async def need_register(m: Message):
    await m.answer("Avval ro'yxatdan o'ting.", reply_markup=REG_KB)


@user.message(CommandStart())
@user.message(Command("cancel"))
@user.message(F.text == CANCEL)
async def user_start(m: Message, state: FSMContext):
    await state.clear()
    if registered(m.from_user.id):
        await m.answer("Asosiy menyu", reply_markup=USER_KB)
    else:
        await m.answer("Assalomu alaykum! Qatnashish uchun ro'yxatdan o'ting.", reply_markup=REG_KB)


@user.callback_query(F.data == "register")
async def reg_start(c: CallbackQuery, state: FSMContext):
    if registered(c.from_user.id):
        return await c.answer("Siz ro'yxatdan o'tgansiz", show_alert=True)
    await state.set_state(Reg.name)
    await c.message.answer("Ism familiyangizni yozing:")
    await c.answer()


@user.message(F.text == U_ADD)
async def u_add(m: Message, state: FSMContext):
    await state.clear()
    if not registered(m.from_user.id):
        return await need_register(m)
    await state.set_state(UserSt.number)
    await m.answer("Raqamingizni yuboring (1–8 ta raqam yoki +998XXXXXXXXX):")


@user.message(F.text == U_MINE)
async def u_mine(m: Message, state: FSMContext):
    await state.clear()
    names = {"pending": "⏳ tekshirilmoqda", "approved": "✅ tasdiqlangan", "rejected": "❌ rad etilgan"}
    rows = q("SELECT * FROM numbers WHERE user_id=? ORDER BY id", m.from_user.id)
    await send_long(m, "📌 Mening raqamlarim",
                    [f"<b>{r['number']}</b> — {names[r['status']]}" for r in rows])


@user.message(F.text == U_NUMBERS)
async def u_numbers(m: Message, state: FSMContext):
    await state.clear()
    if not registered(m.from_user.id):
        return await need_register(m)
    await send_long(m, "🔢 Raqamlar ro'yxati", number_lines())


@user.message(F.text == U_WINNERS)
async def u_winners(m: Message, state: FSMContext):
    await state.clear()
    if not registered(m.from_user.id):
        return await need_register(m)
    await send_long(m, "🏆 Tanlanganlar", winner_lines())


@user.message(F.text == U_PRIZES)
async def u_prizes(m: Message, state: FSMContext):
    await state.clear()
    if not registered(m.from_user.id):
        return await need_register(m)
    prizes = q("SELECT * FROM prizes ORDER BY id")
    if not prizes:
        await m.answer("Hozircha sovrinlar yo'q.")
    for p in prizes:
        await safe(lambda: m.answer_photo(p["photo"], caption=escape(p["text"])))


@user.message(Reg.name)
async def reg_name(m: Message, state: FSMContext):
    name = " ".join((m.text or "").split())
    if not 5 <= len(name) <= 60 or " " not in name:
        return await m.answer("Ism va familiyani to'liq yozing (masalan: Ali Valiyev).")
    await state.update_data(name=name)
    await state.set_state(Reg.phone)
    await m.answer("Telefon raqamingizni yuboring:", reply_markup=ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📱 Raqamni yuborish", request_contact=True)],
                  [KeyboardButton(text=CANCEL)]], resize_keyboard=True))


@user.message(Reg.phone)
async def reg_phone(m: Message, state: FSMContext):
    if m.contact:
        if m.contact.user_id != m.from_user.id:
            return await m.answer("O'zingizning raqamingizni yuboring.")
        # Kontakt tugmasi yuborgan raqamda '+' bo'lmasligi mumkin.
        phone = normalize_phone(m.contact.phone_number, require_plus=False)
    else:
        phone = normalize_phone(m.text)
    if not phone:
        return await m.answer(
            "Telefonni +998901234567 yoki +998 90 123 45 67 ko'rinishida yuboring."
        )
    data = await state.get_data()
    run("INSERT OR REPLACE INTO users(id,name,phone) VALUES(?,?,?)",
        m.from_user.id, data["name"], phone)
    await state.clear()
    await m.answer("✅ Ro'yxatdan o'tdingiz!", reply_markup=USER_KB)


@user.message(UserSt.number)
async def u_number(m: Message, state: FSMContext):
    number = normalize_entry_number(m.text)
    if not number:
        return await m.answer("1–8 ta raqam yoki +998XXXXXXXXX formatida yuboring.")
    await state.update_data(number=number)
    await state.set_state(UserSt.receipt)
    await m.answer("To'lov chekining rasmini yuboring:",
                   reply_markup=ikb([("Cheksiz yuborish", "no_receipt")]))


async def submit(bot: Bot, uid, state: FSMContext, receipt):
    data = await state.get_data()
    await state.clear()
    u = registered(uid)
    if not u or "number" not in data:
        return "Qaytadan urinib ko'ring."
    nid = run("INSERT INTO numbers(number,user_id,owner,status,receipt) VALUES(?,?,?,'pending',?)",
              data["number"], uid, u["name"], receipt).lastrowid
    await send_review(bot, one("SELECT * FROM numbers WHERE id=?", nid))
    return "⏳ Raqam qabul qilindi. Admin to'lovni tasdiqlagach qatnashadi."


@user.message(UserSt.receipt)
async def u_receipt(m: Message, state: FSMContext, bot: Bot):
    if not m.photo:
        return await m.answer("Chek rasmini yuboring yoki «Cheksiz yuborish» tugmasini bosing.")
    await m.answer(await submit(bot, m.from_user.id, state, m.photo[-1].file_id))


@user.callback_query(StateFilter(UserSt.receipt), F.data == "no_receipt")
async def u_no_receipt(c: CallbackQuery, state: FSMContext, bot: Bot):
    await c.answer()
    await safe(lambda: c.message.edit_reply_markup(reply_markup=None))
    await c.message.answer(await submit(bot, c.from_user.id, state, None))


@user.message()
async def fallback(m: Message):
    if registered(m.from_user.id) or m.from_user.id == ADMIN_ID:
        await m.answer("Menyudan tanlang.", reply_markup=main_kb(m.from_user.id))
    else:
        await need_register(m)


@user.callback_query()
async def old_button(c: CallbackQuery):
    await c.answer("Bu tugma endi faol emas.")


# ================= ISHGA TUSHIRISH =================
async def main():
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher()
    dp.include_routers(events, admin, user)
    await bot.delete_webhook()
    task = asyncio.create_task(scheduler(bot))
    try:
        await dp.start_polling(bot)
    finally:
        task.cancel()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
