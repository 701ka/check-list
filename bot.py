import os
import io
import sys
import json
import asyncio
import calendar
import logging
import datetime
import threading
import urllib.request
import urllib.error
import urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler
from zoneinfo import ZoneInfo
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.error import Forbidden
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes
from telegram.helpers import escape_markdown

try:
    from PIL import Image, ImageDraw, ImageFont
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

# Logging sozlamalari
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# Telegram va WebApp sozlamalari
TOKEN = os.environ.get("BOT_TOKEN", "YOUR_TELEGRAM_BOT_TOKEN_HERE")
WEBAPP_URL = os.environ.get("WEBAPP_URL", "https://your-username.vercel.app/")

# Supabase sozlamalari
SUPABASE_URL = os.environ.get("SUPABASE_URL", "https://upyedruydpvsweoxzihm.supabase.co").rstrip("/")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "sb_publishable_VdhMNljkwKlij1T1GJbRHA_g2hYLv_c")
DB_LIMIT_MB = 500.0
DB_WARN_MB = 450.0

#ixtiyoriy: zaxira ID lar
DEFAULT_USER_IDS_RAW = os.environ.get("DEFAULT_USER_IDS", "")

# Admin ID lar (vergul bilan): /status va baza ogohlantirishlari faqat ularga
ADMIN_IDS_RAW = os.environ.get("ADMIN_IDS", "")

# Telegram cheklovi ~30 xabar/soniya — ommaviy yuborishda pauza
BROADCAST_DELAY_SEC = 0.05

# Toshkent vaqt mintaqasi (UTC+5)
TIMEZONE = ZoneInfo("Asia/Tashkent")

USERS_FILE = "users.json"
SENT_LOG_FILE = "sent_log.json"

REMINDER_SLOTS = [
    ("morning", 9, 0),
    ("afternoon", 15, 0),
    ("evening", 21, 0),
]

REMINDER_TITLES = {
    "morning": "🌅 *Xayrli tong!*",
    "afternoon": "☀️ *Kun yarmi o'tdi!*",
    "evening": "🌙 *Kun yakunlanmoqda!*",
}

REMINDER_BODIES = {
    "morning": "Yangi kun — yangi imkoniyatlar! Bugungi rejalaringiz va odatlaringizni ko'zdan kechirib, kunni samarali boshlang. 💪",
    "afternoon": "Ishlar qanday ketyapti? Bugun bajargan odatlaringizni *Habit Tracker*'ga belgilab qo'yishni unutmang! 📝",
    "evening": "Bugun o'zingiz uchun nimalar qildingiz? Kech bo'lmasdan qilgan barcha odatlaringizni belgilang va natijangizni ko'ring! 🔥",
}

UZ_MONTHS = [
    "", "Yanvar", "Fevral", "Mart", "Aprel", "May", "Iyun",
    "Iyul", "Avgust", "Sentabr", "Oktabr", "Noyabr", "Dekabr"
]

COLOR_HEX = {
    "indigo": (99, 102, 241),
    "emerald": (16, 185, 129),
    "amber": (245, 158, 11),
    "rose": (244, 63, 94),
    "cyan": (6, 182, 212),
}

_sent_cache: dict[str, set[str]] = {}


def supabase_request(method: str, path: str, payload=None, extra_headers=None):
    """Supabase REST API ga HTTP so'rov yuboradi"""
    if not SUPABASE_URL or not SUPABASE_KEY:
        return None
    url = f"{SUPABASE_URL}{path}"
    headers = {
        "apikey": SUPABASE_KEY,
        "Content-Type": "application/json",
    }
    if SUPABASE_KEY.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {SUPABASE_KEY}"
    if extra_headers:
        headers.update(extra_headers)

    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else True
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        logger.warning(f"Supabase HTTP {e.code} ({path}): {err_body}")
    except Exception as e:
        logger.warning(f"Supabase request error ({path}): {e}")
    return None


def parse_id_list(raw: str) -> set[int]:
    ids = set()
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if part.isdigit():
            ids.add(int(part))
    return ids


def parse_default_users() -> set[int]:
    return parse_id_list(DEFAULT_USER_IDS_RAW)


ADMIN_IDS = parse_id_list(ADMIN_IDS_RAW)


def is_admin(user_id: int) -> bool:
    # ADMIN_IDS sozlanmagan bo'lsa — eski xatti-harakat (hamma uchun ochiq)
    return not ADMIN_IDS or int(user_id) in ADMIN_IDS


def md(text) -> str:
    """Foydalanuvchi matnini Markdown (v1) uchun xavfsiz qiladi"""
    return escape_markdown(str(text or ""), version=1)


def load_users() -> set[int]:
    """Supabase, env va users.json dan barcha foydalanuvchilar ID larini yuklaydi"""
    users = parse_default_users()

    # 1. Supabase dan yuklash
    rows = supabase_request("GET", "/rest/v1/bot_users?select=user_id")
    if isinstance(rows, list):
        for r in rows:
            if "user_id" in r:
                users.add(int(r["user_id"]))

    # 2. Mahalliy zaxira fayldan yuklash
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                for uid in json.load(f):
                    users.add(int(uid))
        except Exception as e:
            logger.error(f"users.json yuklashda xatolik: {e}")
    return users


def save_user(user_id: int, first_name: str = "", username: str = ""):
    """Foydalanuvchini Supabase va mahalliy faylga saqlaydi"""
    supabase_request(
        "POST",
        "/rest/v1/bot_users?on_conflict=user_id",
        payload={
            "user_id": int(user_id),
            "first_name": first_name or "",
            "username": username or "",
        },
        extra_headers={"Prefer": "resolution=merge-duplicates"},
    )

    users = set()
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                users = set(int(x) for x in json.load(f))
        except Exception:
            pass
    if int(user_id) not in users:
        users.add(int(user_id))
        try:
            with open(USERS_FILE, "w", encoding="utf-8") as f:
                json.dump(list(users), f)
        except Exception as e:
            logger.error(f"users.json saqlashda xatolik: {e}")


def get_user_habits(user_id: int) -> list:
    """Supabase dan foydalanuvchining odatlarini oladi"""
    q = urllib.parse.quote(f"tg_{user_id}")
    rows = supabase_request("GET", f"/rest/v1/habit_progress?user_id=eq.{q}&select=habits")
    if isinstance(rows, list) and rows and isinstance(rows[0].get("habits"), list):
        return rows[0]["habits"]
    return []


def get_all_habits() -> dict[int, list] | None:
    """Barcha Telegram foydalanuvchilarining odatlarini BITTA so'rovda oladi.
    Natija: {telegram_id: habits}. Xato bo'lsa None."""
    rows = supabase_request("GET", "/rest/v1/habit_progress?user_id=like.tg_*&select=user_id,habits")
    if not isinstance(rows, list):
        return None
    result = {}
    for r in rows:
        uid = str(r.get("user_id", ""))[3:]
        if uid.isdigit() and isinstance(r.get("habits"), list):
            result[int(uid)] = r["habits"]
    return result


def remove_user(user_id: int):
    """Botni bloklagan foydalanuvchini ro'yxatdan o'chiradi"""
    supabase_request("DELETE", f"/rest/v1/bot_users?user_id=eq.{int(user_id)}")
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                users = [int(x) for x in json.load(f) if int(x) != int(user_id)]
            with open(USERS_FILE, "w", encoding="utf-8") as f:
                json.dump(users, f)
        except Exception as e:
            logger.error(f"users.json yangilashda xatolik: {e}")


def get_db_size_mb() -> float | None:
    """Supabase bazasi hajmini MB da oladi"""
    res = supabase_request("POST", "/rest/v1/rpc/get_db_size_mb", payload={})
    if isinstance(res, (int, float)):
        return float(res)
    return None


def load_sent_for_date(date_str: str) -> set[str]:
    if date_str in _sent_cache:
        return _sent_cache[date_str]
    if os.path.exists(SENT_LOG_FILE):
        try:
            with open(SENT_LOG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and date_str in data:
                    _sent_cache[date_str] = set(data[date_str])
                    return _sent_cache[date_str]
        except Exception:
            pass
    _sent_cache[date_str] = set()
    return _sent_cache[date_str]


def mark_sent(date_str: str, period: str):
    sent = load_sent_for_date(date_str)
    sent.add(period)
    _sent_cache[date_str] = sent
    try:
        with open(SENT_LOG_FILE, "w", encoding="utf-8") as f:
            json.dump({date_str: list(sent)}, f)
    except Exception:
        pass


def unmark_sent(date_str: str, period: str):
    load_sent_for_date(date_str).discard(period)


def days_counted(year: int, month: int) -> int:
    """Foiz hisoblash uchun kunlar soni: joriy oyda — bugungacha, o'tgan oylarda — butun oy"""
    now = datetime.datetime.now(TIMEZONE)
    if (year, month) == (now.year, now.month):
        return now.day
    return calendar.monthrange(year, month)[1]


def get_webapp_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 Habit Tracker-ni ochish", web_app=WebAppInfo(url=WEBAPP_URL))]
    ])


def generate_monthly_report_image(habits: list, year: int, month: int) -> io.BytesIO | None:
    """Oylik progress uchun chiroyli PNG rasm yaratadi"""
    if not HAS_PIL:
        return None

    days_in_month = days_counted(year, month)
    month_prefix = f"{year}-{month:02d}-"
    width = 820
    row_h = 54
    header_h = 165
    footer_h = 55
    habit_count = max(1, len(habits))
    height = header_h + habit_count * row_h + footer_h

    img = Image.new("RGB", (width, height), (15, 23, 42))  # slate-900
    draw = ImageDraw.Draw(img)

    try:
        font_title = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 26)
        font_sub = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 16)
        font_bold = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 16)
        font_small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 13)
    except Exception:
        font_title = ImageFont.load_default()
        font_sub = ImageFont.load_default()
        font_bold = ImageFont.load_default()
        font_small = ImageFont.load_default()

    # Yuqori karta
    draw.rounded_rectangle([24, 20, width - 24, 140], radius=18, fill=(30, 41, 59))
    month_title = f"{UZ_MONTHS[month]} {year} — Oylik Hisobot"
    draw.text((46, 38), month_title, fill=(248, 250, 252), font=font_title)

    total_possible = len(habits) * days_in_month
    total_done = 0
    for h in habits:
        recs = h.get("records") or {}
        for k, v in recs.items():
            if v and str(k).startswith(month_prefix):
                total_done += 1

    overall_pct = round((total_done / total_possible) * 100) if total_possible > 0 else 0
    draw.text(
        (46, 82),
        f"Umumiy natija: {total_done} / {total_possible} belgi ({overall_pct}%)",
        fill=(148, 163, 184),
        font=font_sub,
    )

    # O'ng tomonda katta foiz badge
    draw.rounded_rectangle([width - 155, 42, width - 46, 118], radius=14, fill=(79, 70, 229))
    draw.text((width - 130, 64), f"{overall_pct}%", fill=(255, 255, 255), font=font_title)

    # Har bir odat qatori
    y = header_h
    if not habits:
        draw.text((46, y + 10), "Hozircha odatlar qo'shilmagan.", fill=(148, 163, 184), font=font_sub)
    else:
        for idx, h in enumerate(habits):
            name = str(h.get("name", "Odat"))[:30]
            color_rgb = COLOR_HEX.get(h.get("color", "indigo"), (99, 102, 241))
            recs = h.get("records") or {}
            done = sum(1 for k, v in recs.items() if v and str(k).startswith(month_prefix))
            pct = min(100, round((done / days_in_month) * 100)) if days_in_month > 0 else 0

            # Qator foni
            draw.rounded_rectangle([24, y, width - 24, y + 42], radius=10, fill=(30, 41, 59))
            # Rangli nuqta
            draw.ellipse([38, y + 15, 50, y + 27], fill=color_rgb)
            # Nomi
            draw.text((62, y + 11), f"{idx + 1}. {name}", fill=(241, 245, 249), font=font_bold)

            # Progress bar
            bar_x1, bar_x2 = 420, 690
            draw.rounded_rectangle([bar_x1, y + 14, bar_x2, y + 28], radius=7, fill=(51, 65, 85))
            if pct > 0:
                fill_x2 = bar_x1 + max(12, int((bar_x2 - bar_x1) * pct / 100))
                draw.rounded_rectangle([bar_x1, y + 14, fill_x2, y + 28], radius=7, fill=color_rgb)

            # Raqamlar
            draw.text((705, y + 11), f"{done}/{days_in_month} ({pct}%)", fill=(203, 213, 225), font=font_small)
            y += row_h

    draw.text((46, height - 34), "Habit Tracker Pro • Doimiy progress hisoboti", fill=(100, 116, 139), font=font_small)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


async def send_monthly_report_to_user(bot, user_id: int, year: int, month: int, extra_note: str = "", habits: list | None = None):
    if habits is None:
        habits = await asyncio.to_thread(get_user_habits, user_id)
    days_in_month = days_counted(year, month)
    month_prefix = f"{year}-{month:02d}-"

    total_possible = len(habits) * days_in_month
    total_done = sum(
        1 for h in habits for k, v in (h.get("records") or {}).items()
        if v and str(k).startswith(month_prefix)
    )
    pct = round((total_done / total_possible) * 100) if total_possible > 0 else 0

    caption = (
        f"{extra_note}"
        f"📊 *{UZ_MONTHS[month]} {year} — Oylik Progress Hisoboti*\n\n"
        f"✅ Jami bajarilgan: *{total_done} / {total_possible}* (*{pct}%*)\n"
        f"📋 Faol odatlar soni: *{len(habits)}*"
    )

    img_buf = await asyncio.to_thread(generate_monthly_report_image, habits, year, month)
    try:
        if img_buf:
            await bot.send_photo(
                chat_id=user_id,
                photo=img_buf,
                caption=caption,
                parse_mode="Markdown",
                reply_markup=get_webapp_keyboard(),
            )
        else:
            await bot.send_message(
                chat_id=user_id,
                text=caption,
                parse_mode="Markdown",
                reply_markup=get_webapp_keyboard(),
            )
    except Forbidden:
        logger.info(f"Foydalanuvchi {user_id} botni bloklagan — ro'yxatdan o'chirildi.")
        await asyncio.to_thread(remove_user, user_id)
    except Exception as e:
        logger.error(f"Hisobot yuborishda xato ({user_id}): {e}")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Start buyrug'i"""
    user = update.effective_user
    await asyncio.to_thread(save_user, user.id, user.first_name, user.username)
    logger.info(f"/start bosildi: user_id={user.id}, username=@{user.username}")

    # Ism ichidagi _ * ` [ belgilar Markdown'ni buzib, xabar umuman yuborilmasdi
    welcome_text = (
        f"Assalomu alaykum, *{md(user.first_name)}*! 👋\n\n"
        "🎯 *Habit Tracker Pro* ilovasiga xush kelibsiz!\n\n"
        "✅ Barcha odatlaringiz va natijalaringiz doimiy bulutli bazada (Supabase) xavfsiz saqlanadi.\n"
        "⏰ Har kuni *09:00*, *15:00* va *21:00* da shaxsiy eslatmalar yuboraman.\n"
        "📊 Istalgan payt /report yozib oylik rasmli hisobotni olishingiz mumkin!\n\n"
        "Ilovani ochish uchun pastdagi tugmani bosing 👇"
    )

    await update.message.reply_text(
        welcome_text,
        parse_mode="Markdown",
        reply_markup=get_webapp_keyboard()
    )


async def report_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Oylik rasmli progress hisobotini yuboradi"""
    user = update.effective_user
    await asyncio.to_thread(save_user, user.id, user.first_name, user.username)
    now = datetime.datetime.now(TIMEZONE)
    await send_monthly_report_to_user(context.bot, user.id, now.year, now.month)


async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Baza hajmi va bot holatini ko'rsatadi (ADMIN_IDS sozlangan bo'lsa — faqat adminlarga)"""
    user = update.effective_user
    await asyncio.to_thread(save_user, user.id, user.first_name, user.username)
    if not is_admin(user.id):
        await update.message.reply_text("⛔ Bu buyruq faqat administratorlar uchun.")
        return
    db_mb = await asyncio.to_thread(get_db_size_mb)
    users_count = len(await asyncio.to_thread(load_users))
    now_str = datetime.datetime.now(TIMEZONE).strftime("%Y-%m-%d %H:%M")
    db_text = f"*{db_mb} MB* / {int(DB_LIMIT_MB)} MB" if db_mb is not None else "tekshirib bo'lmadi"

    await update.message.reply_text(
        f"⚙️ *Bot va Baza Holati*\n\n"
        f"💾 Baza hajmi: {db_text}\n"
        f"👥 Foydalanuvchilar: *{users_count}*\n"
        f"🕒 Toshkent vaqti: *{now_str}*",
        parse_mode="Markdown",
    )


async def test_reminder_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Sinov eslatmasi"""
    user = update.effective_user
    await asyncio.to_thread(save_user, user.id, user.first_name, user.username)
    habits = await asyncio.to_thread(get_user_habits, user.id)
    now = datetime.datetime.now(TIMEZONE)
    today_key = now.strftime("%Y-%m-%d")
    done_today = sum(1 for h in habits if (h.get("records") or {}).get(today_key))
    await update.message.reply_text(
        f"🔔 *Sinov eslatmasi!*\n\n"
        f"Bugungi progress: *{done_today} / {len(habits)}* odat bajarildi.\n"
        f"Vaqt: *{now.strftime('%Y-%m-%d %H:%M')}*",
        parse_mode="Markdown",
        reply_markup=get_webapp_keyboard()
    )


async def dispatch_reminder(bot, period: str):
    """Har bir foydalanuvchiga shaxsiy eslatma yuboradi"""
    now = datetime.datetime.now(TIMEZONE)
    today_str = now.strftime("%Y-%m-%d")

    if period in load_sent_for_date(today_str):
        return
    # Birinchi await'dan OLDIN belgilaymiz — rejali job va catch-up job bir vaqtda ishlasa ham dublikat bo'lmaydi
    mark_sent(today_str, period)

    users = await asyncio.to_thread(load_users)
    if not users:
        unmark_sent(today_str, period)
        logger.warning(f"Eslatma ({period}) yuborilmadi: foydalanuvchilar ro'yxati bo'sh!")
        return

    # Har bir foydalanuvchi uchun alohida so'rov o'rniga — bitta so'rov
    all_habits = await asyncio.to_thread(get_all_habits) or {}

    title = REMINDER_TITLES.get(period, "⏰ *Eslatma!*")
    body = REMINDER_BODIES.get(period, "Odatlaringizni belgilash vaqti keldi!")
    keyboard = get_webapp_keyboard()

    sent_count = 0
    for user_id in list(users):
        try:
            habits = all_habits.get(user_id, [])
            status_line = ""
            if habits:
                done_today = sum(1 for h in habits if (h.get("records") or {}).get(today_str))
                left = len(habits) - done_today
                if left == 0:
                    status_line = f"\n\n🎉 *Ajoyib!* Bugungi barcha *{len(habits)}* ta odat bajarildi!"
                else:
                    status_line = f"\n\n📌 Bugun *{done_today}/{len(habits)}* bajarildi — yana *{left}* ta odat qoldi!"

            text = f"{title}\n\n{body}{status_line}"
            await bot.send_message(
                chat_id=user_id,
                text=text,
                parse_mode="Markdown",
                reply_markup=keyboard
            )
            sent_count += 1
        except Forbidden:
            logger.info(f"Foydalanuvchi {user_id} botni bloklagan — ro'yxatdan o'chirildi.")
            await asyncio.to_thread(remove_user, user_id)
        except Exception as e:
            logger.error(f"Foydalanuvchiga ({user_id}) xabar yuborib bo'lmadi: {e}")
        await asyncio.sleep(BROADCAST_DELAY_SEC)

    logger.info(f"Eslatma ({period}) {sent_count}/{len(users)} foydalanuvchiga yuborildi.")


async def send_daily_reminder(context: ContextTypes.DEFAULT_TYPE):
    await dispatch_reminder(context.bot, context.job.data)


MAINTENANCE_SLOT = ("maintenance", 9, 5)


async def check_missed_reminders(context: ContextTypes.DEFAULT_TYPE):
    """Render uxlab qolib o'tkazib yuborilgan eslatmalarni 90 daqiqalik oynada tutib yuboradi"""
    now = datetime.datetime.now(TIMEZONE)
    today_str = now.strftime("%Y-%m-%d")
    sent_today = load_sent_for_date(today_str)

    for period, hour, minute in REMINDER_SLOTS + [MAINTENANCE_SLOT]:
        if period in sent_today:
            continue
        slot_dt = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        diff_minutes = (now - slot_dt).total_seconds() / 60.0
        if 0 <= diff_minutes <= 90:
            logger.info(f"O'tkazib yuborilgan '{period}' ({diff_minutes:.1f} daq kechikish), bajarilmoqda...")
            if period == MAINTENANCE_SLOT[0]:
                await run_daily_maintenance(context.bot)
            else:
                await dispatch_reminder(context.bot, period)


async def run_daily_maintenance(bot):
    """(1) oyning 1-kuni bo'lsa oylik hisobot, (2) baza 450MB+ bo'lsa adminlarga ogohlantirish"""
    now = datetime.datetime.now(TIMEZONE)
    today_str = now.strftime("%Y-%m-%d")
    if MAINTENANCE_SLOT[0] in load_sent_for_date(today_str):
        return
    mark_sent(today_str, MAINTENANCE_SLOT[0])

    # 1. Oyning 1-kuni o'tgan oy uchun avtomatik rasm hisobot
    if now.day == 1:
        users = await asyncio.to_thread(load_users)
        all_habits = await asyncio.to_thread(get_all_habits)
        prev_month_last_day = now.replace(day=1) - datetime.timedelta(days=1)
        for uid in list(users):
            await send_monthly_report_to_user(
                bot,
                uid,
                prev_month_last_day.year,
                prev_month_last_day.month,
                extra_note="🗓 *Yangi oy muborak! Mana o'tgan oydagi natijalaringiz:*\n\n",
                habits=all_habits.get(uid, []) if all_habits is not None else None,
            )
            await asyncio.sleep(BROADCAST_DELAY_SEC)

    # 2. Supabase 500MB limitini tekshirish — faqat adminlarga (oldin HAMMA foydalanuvchiga har kuni yuborilardi)
    db_mb = await asyncio.to_thread(get_db_size_mb)
    if db_mb is not None and db_mb >= DB_WARN_MB:
        warn_text = (
            f"⚠️ *DIQQAT: Baza xotirasi to'lib qolmoqda!*\n"
            f"Hozirgi hajm: *{db_mb} MB / {int(DB_LIMIT_MB)} MB*."
        )
        if not ADMIN_IDS:
            logger.warning(f"Baza hajmi {db_mb} MB — ADMIN_IDS sozlanmagan, ogohlantirish faqat logda.")
        for uid in ADMIN_IDS:
            try:
                await bot.send_message(chat_id=uid, text=warn_text, parse_mode="Markdown")
            except Exception as e:
                logger.error(f"Adminga ({uid}) ogohlantirish yuborilmadi: {e}")


async def daily_maintenance_job(context: ContextTypes.DEFAULT_TYPE):
    await run_daily_maintenance(context.bot)


class HealthCheckHandler(BaseHTTPRequestHandler):
    def _write_headers(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()

    def do_GET(self):
        self._write_headers()
        now_str = datetime.datetime.now(TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")
        self.wfile.write(f"Habit Tracker Bot faol ishlamoqda! Vaqt: {now_str}".encode("utf-8"))

    def do_HEAD(self):
        # UptimeRobot kabi monitorlar standart holatda HEAD yuboradi — oldin 501 qaytarardi
        self._write_headers()

    def log_message(self, format, *args):
        pass


def run_health_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
    logger.info(f"Health-check server {port}-portda ishga tushdi...")
    server.serve_forever()


if __name__ == '__main__':
    if TOKEN == "YOUR_TELEGRAM_BOT_TOKEN_HERE" or not TOKEN:
        logger.error("BOT_TOKEN topilmadi!")
        sys.exit(1)

    threading.Thread(target=run_health_server, daemon=True).start()

    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("report", report_cmd))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("test", test_reminder_cmd))

    job_queue = app.job_queue
    job_kwargs = {"misfire_grace_time": 600, "coalesce": True}

    for period, hour, minute in REMINDER_SLOTS:
        job_queue.run_daily(
            send_daily_reminder,
            time=datetime.time(hour=hour, minute=minute, tzinfo=TIMEZONE),
            data=period,
            name=f"{period}_reminder",
            job_kwargs=job_kwargs,
        )

    job_queue.run_daily(
        daily_maintenance_job,
        time=datetime.time(hour=9, minute=5, tzinfo=TIMEZONE),
        name="daily_maintenance",
        job_kwargs=job_kwargs,
    )

    job_queue.run_repeating(
        check_missed_reminders,
        interval=180,
        first=10,
        name="missed_reminders_check",
    )

    logger.info(f"Telegram Bot + Supabase ishga tushdi! Foydalanuvchilar: {len(load_users())}")
    app.run_polling(drop_pending_updates=False)
