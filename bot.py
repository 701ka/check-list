import os
import json
import logging
import datetime
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
from zoneinfo import ZoneInfo
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes

# Logging sozlamalari
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# @BotFather dan olingan BOT TOKEN va WebApp havolangiz:
TOKEN = os.environ.get("BOT_TOKEN", "YOUR_TELEGRAM_BOT_TOKEN_HERE")
WEBAPP_URL = os.environ.get("WEBAPP_URL", "https://your-username.vercel.app/")

# Render restart bo'lganda foydalanuvchilar yo'qolmasligi uchun env dan doimiy ID lar
# Masalan: DEFAULT_USER_IDS="123456789" yoki "123456789,987654321"
DEFAULT_USER_IDS_RAW = os.environ.get("DEFAULT_USER_IDS", "")

# Toshkent vaqt mintaqasi (UTC+5)
TIMEZONE = ZoneInfo("Asia/Tashkent")

# Foydalanuvchilar ID sini va yuborilgan eslatmalarni saqlash fayllari
USERS_FILE = "users.json"
SENT_LOG_FILE = "sent_log.json"

REMINDER_SLOTS = [
    ("morning", 9, 0),
    ("afternoon", 15, 0),
    ("evening", 21, 0),
]

REMINDER_MESSAGES = {
    "morning": (
        "🌅 *Xayrli tong!*\n\n"
        "Yangi kun — yangi imkoniyatlar! Bugungi rejalaringiz va odatlaringizni ko'zdan kechirib, "
        "kunni samarali boshlang. 💪"
    ),
    "afternoon": (
        "☀️ *Kun yarmi o'tdi!*\n\n"
        "Ishlar qanday ketyapti? Bugun bajargan odatlaringizni *Habit Tracker*'ga belgilab qo'yishni unutmang! 📝"
    ),
    "evening": (
        "🌙 *Kun yakunlanmoqda!*\n\n"
        "Bugun o'zingiz uchun nimalar qildingiz? Kech bo'lmasdan qilgan barcha odatlaringizni belgilang "
        "va natijangizni ko'ring! 🔥"
    ),
}

_sent_cache: dict[str, set[str]] = {}


def parse_default_users() -> set[int]:
    ids = set()
    for part in DEFAULT_USER_IDS_RAW.replace(";", ",").split(","):
        part = part.strip()
        if part.isdigit():
            ids.add(int(part))
    return ids


def load_users() -> set[int]:
    """Env va users.json dan barcha foydalanuvchilar ID larini yuklaydi"""
    users = parse_default_users()
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                for uid in data:
                    users.add(int(uid))
        except Exception as e:
            logger.error(f"Foydalanuvchilarni yuklashda xatolik: {e}")
    return users


def save_user(user_id: int):
    """Yangi foydalanuvchi ID sini saqlaydi"""
    users = load_users()
    users.add(int(user_id))
    try:
        with open(USERS_FILE, "w", encoding="utf-8") as f:
            json.dump(list(users), f)
    except Exception as e:
        logger.error(f"Foydalanuvchini saqlashda xatolik: {e}")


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
        except Exception as e:
            logger.warning(f"Sent log o'qishda xatolik: {e}")
    _sent_cache[date_str] = set()
    return _sent_cache[date_str]


def mark_sent(date_str: str, period: str):
    sent = load_sent_for_date(date_str)
    sent.add(period)
    _sent_cache[date_str] = sent
    try:
        with open(SENT_LOG_FILE, "w", encoding="utf-8") as f:
            json.dump({date_str: list(sent)}, f)
    except Exception as e:
        logger.warning(f"Sent log yozishda xatolik: {e}")


def get_webapp_keyboard():
    """Mini App ni to'liq ekranda ochuvchi tugma"""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 Habit Tracker-ni ochish", web_app=WebAppInfo(url=WEBAPP_URL))]
    ])


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Start buyrug'i berilganda foydalanuvchini ro'yxatga oladi va Mini App tugmasini yuboradi"""
    user = update.effective_user
    save_user(user.id)
    logger.info(f"/start bosildi: user_id={user.id}, username=@{user.username}")

    welcome_text = (
        f"Assalomu alaykum, *{user.first_name}*! 👋\n\n"
        "🎯 *Habit Tracker Pro* ilovasiga xush kelibsiz!\n\n"
        "✅ Barcha odatlaringiz va natijalaringiz xavfsiz saqlanadi.\n"
        "⏰ Sizga har kuni *09:00*, *15:00* va *21:00* da eslatmalar yuborib turaman!\n"
        f"🆔 Sizning ID: `{user.id}`\n\n"
        "Ilovani ochish uchun pastdagi tugmani bosing 👇"
    )

    await update.message.reply_text(
        welcome_text,
        parse_mode="Markdown",
        reply_markup=get_webapp_keyboard()
    )


async def test_reminder_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Darhol sinov eslatma xabarini yuboradi"""
    user = update.effective_user
    save_user(user.id)
    users = load_users()
    await update.message.reply_text(
        f"🔔 *Sinov eslatmasi!*\n\n"
        f"Bot faol ishlayapti. Ro'yxatdagi foydalanuvchilar soni: *{len(users)}*\n"
        f"Sizning ID: `{user.id}`\n"
        f"Hozirgi Toshkent vaqti: *{datetime.datetime.now(TIMEZONE).strftime('%Y-%m-%d %H:%M')}*",
        parse_mode="Markdown",
        reply_markup=get_webapp_keyboard()
    )


async def dispatch_reminder(bot, period: str):
    """Barcha foydalanuvchilarga berilgan period bo'yicha eslatma yuboradi"""
    now = datetime.datetime.now(TIMEZONE)
    today_str = now.strftime("%Y-%m-%d")

    if period in load_sent_for_date(today_str):
        return

    users = load_users()
    if not users:
        logger.warning(f"Eslatma ({period}) yuborilmadi: foydalanuvchilar ro'yxati bo'sh! DEFAULT_USER_IDS ni sozlang.")
        return

    # Qayta yuborilishini oldini olish uchun oldindan belgilaymiz
    mark_sent(today_str, period)

    text = REMINDER_MESSAGES.get(period, "⏰ Odatlaringizni belgilash vaqti keldi!")
    keyboard = get_webapp_keyboard()

    sent_count = 0
    for user_id in list(users):
        try:
            await bot.send_message(
                chat_id=user_id,
                text=text,
                parse_mode="Markdown",
                reply_markup=keyboard
            )
            sent_count += 1
        except Exception as e:
            logger.error(f"Foydalanuvchiga ({user_id}) xabar yuborib bo'lmadi: {e}")

    logger.info(f"Eslatma ({period}) {sent_count}/{len(users)} foydalanuvchiga yuborildi.")


async def send_daily_reminder(context: ContextTypes.DEFAULT_TYPE):
    """Belgilangan vaqtlarda barcha foydalanuvchilarga eslatma yuboradi"""
    period = context.job.data
    await dispatch_reminder(context.bot, period)


async def check_missed_reminders(context: ContextTypes.DEFAULT_TYPE):
    """Render uxlab qolib o'tkazib yuborilgan eslatmalarni 90 daqiqalik oynada tutib yuboradi"""
    now = datetime.datetime.now(TIMEZONE)
    today_str = now.strftime("%Y-%m-%d")
    sent_today = load_sent_for_date(today_str)

    for period, hour, minute in REMINDER_SLOTS:
        if period in sent_today:
            continue
        slot_dt = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        diff_minutes = (now - slot_dt).total_seconds() / 60.0
        # Agar eslatma vaqti o'tganiga 0..90 daqiqa bo'lgan bo'lsa, darhol yuboramiz
        if 0 <= diff_minutes <= 90:
            logger.info(f"O'tkazib yuborilgan '{period}' eslatmasi topildi ({diff_minutes:.1f} daq kechikish), yuborilmoqda...")
            await dispatch_reminder(context.bot, period)


# Render Web Service uxlab qolmasligi uchun oddiy HTTP server
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        now_str = datetime.datetime.now(TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")
        users_count = len(load_users())
        self.wfile.write(
            f"Habit Tracker Bot faol ishlamoqda! Vaqt: {now_str} | Users: {users_count}".encode("utf-8")
        )

    def log_message(self, format, *args):
        pass


def run_health_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
    logger.info(f"Health-check server {port}-portda ishga tushdi...")
    server.serve_forever()


if __name__ == '__main__':
    if TOKEN == "YOUR_TELEGRAM_BOT_TOKEN_HERE" or not TOKEN:
        logger.error("BOT_TOKEN topilmadi! Render Environment Variables ga BOT_TOKEN qo'shing.")

    # Render uchun fon rejimida mini web-serverni ishga tushirish
    threading.Thread(target=run_health_server, daemon=True).start()

    # Bot ilovasini yaratish
    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("test", test_reminder_cmd))

    # Har kunlik avtomatik eslatmalarni sozlash (Toshkent vaqti bilan)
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

    # Har 3 daqiqada o'tkazib yuborilgan eslatmalarni tekshirish
    job_queue.run_repeating(
        check_missed_reminders,
        interval=180,
        first=10,
        name="missed_reminders_check",
    )

    logger.info(f"Telegram Bot ishga tushdi! Yuklangan foydalanuvchilar: {len(load_users())}")
    app.run_polling(drop_pending_updates=True)
