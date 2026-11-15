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

# @BotFather dan olingan BOT TOKEN va Vercel havolangiz:
TOKEN = os.environ.get("BOT_TOKEN", "YOUR_TELEGRAM_BOT_TOKEN_HERE")
WEBAPP_URL = os.environ.get("WEBAPP_URL", "https://your-username.vercel.app/")

# Toshkent vaqt mintaqasi (UTC+5)
TIMEZONE = ZoneInfo("Asia/Tashkent")

# Foydalanuvchilar ID sini saqlash fayli
USERS_FILE = "users.json"

def load_users() -> set:
    """Ro'yxatdan o'tgan foydalanuvchilar IDlarini yuklaydi"""
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception as e:
            logger.error(f"Foydalanuvchilarni yuklashda xatolik: {e}")
    return set()

def save_user(user_id: int):
    """Yangi foydalanuvchi ID sini saqlaydi"""
    users = load_users()
    if user_id not in users:
        users.add(user_id)
        try:
            with open(USERS_FILE, "w", encoding="utf-8") as f:
                json.dump(list(users), f)
        except Exception as e:
            logger.error(f"Foydalanuvchini saqlashda xatolik: {e}")

def get_webapp_keyboard():
    """Mini App ni to'liq ekranda ochuvchi tugma"""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 Habit Tracker-ni ochish", web_app=WebAppInfo(url=WEBAPP_URL))]
    ])

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Start buyrug'i berilganda foydalanuvchini ro'yxatga oladi va Mini App tugmasini yuboradi"""
    user = update.effective_user
    save_user(user.id)

    welcome_text = (
        f"Assalomu alaykum, *{user.first_name}*! 👋\n\n"
        "🎯 *Habit Tracker Pro* ilovasiga xush kelibsiz!\n\n"
        "✅ Barcha odatlaringiz va natijalaringiz Telegram bulutida xavfsiz saqlanadi.\n"
        "⏰ Endi sizga har kuni *09:00*, *15:00* va *21:00* da odatlaringizni belgilash uchun eslatmalar yuborib turaman!\n\n"
        "Ilovani ochish uchun pastdagi tugmani bosing 👇"
    )

    await update.message.reply_text(
        welcome_text,
        parse_mode="Markdown",
        reply_markup=get_webapp_keyboard()
    )

async def send_daily_reminder(context: ContextTypes.DEFAULT_TYPE):
    """Belgilangan vaqtlarda barcha foydalanuvchilarga eslatma yuboradi"""
    users = load_users()
    if not users:
        return

    period = context.job.data
    messages = {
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
        )
    }

    text = messages.get(period, "⏰ Odatlaringizni belgilash vaqti keldi!")
    keyboard = get_webapp_keyboard()

    for user_id in list(users):
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text=text,
                parse_mode="Markdown",
                reply_markup=keyboard
            )
        except Exception as e:
            logger.warning(f"Foydalanuvchiga ({user_id}) xabar yuborib bo'lmadi: {e}")

# Render Web Service uxlab qolmasligi uchun oddiy HTTP server
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write("Habit Tracker Bot faol ishlamoqda!".encode("utf-8"))

    def log_message(self, format, *args):
        # Keraksiz HTTP loglarni yashirish
        pass

def run_health_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
    logger.info(f"Health-check server {port}-portda ishga tushdi...")
    server.serve_forever()

if __name__ == '__main__':
    # Render uchun fon rejimida mini web-serverni ishga tushirish
    threading.Thread(target=run_health_server, daemon=True).start()

    # Bot ilovasini yaratish
    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))

    # Har kunlik avtomatik eslatmalarni sozlash (Toshkent vaqti bilan)
    job_queue = app.job_queue
    job_queue.run_daily(
        send_daily_reminder,
        time=datetime.time(hour=9, minute=0, tzinfo=TIMEZONE),
        data="morning",
        name="morning_reminder"
    )
    job_queue.run_daily(
        send_daily_reminder,
        time=datetime.time(hour=15, minute=0, tzinfo=TIMEZONE),
        data="afternoon",
        name="afternoon_reminder"
    )
    job_queue.run_daily(
        send_daily_reminder,
        time=datetime.time(hour=21, minute=0, tzinfo=TIMEZONE),
        data="evening",
        name="evening_reminder"
    )

    logger.info("Telegram Bot va kunlik eslatmalar tizimi ishga tushdi...")
    app.run_polling()