import os
import io
import sys
import hmac
import json
import re
import time
import signal
import asyncio
import hashlib
import calendar
import logging
import datetime
import threading
import urllib.request
import urllib.error
import urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from zoneinfo import ZoneInfo
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo, MenuButtonWebApp, BotCommand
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
# Server uchun maxfiy kalit (service_role / sb_secret_...). Faqat Render env'da saqlanadi, hech qachon frontendga bermang.
# Sozlansa — bot va API RLS'ni chetlab o'tadi, shunda jadvallarni anon kirishdan yopish mumkin bo'ladi.
def _clean_key(raw: str) -> str:
    """Render'ga nusxalashda tez-tez qo'shilib qoladigan bo'sh joy, qo'shtirnoq va "Bearer " ni olib tashlaydi"""
    key = (raw or "").strip().strip('"').strip("'").strip()
    if key.lower().startswith("bearer "):
        key = key[7:].strip()
    # Kalitda bo'sh joy bo'lmaydi: nusxalashda o'rtasiga tushib qolgan qator tashlanishi/bo'shliqni olib tashlaymiz
    return "".join(key.split())


SUPABASE_SERVICE_KEY = _clean_key(os.environ.get("SUPABASE_SERVICE_KEY", ""))
SUPABASE_KEY = _clean_key(SUPABASE_KEY)
DB_LIMIT_MB = 500.0
DB_WARN_MB = 450.0

#ixtiyoriy: zaxira ID lar
DEFAULT_USER_IDS_RAW = os.environ.get("DEFAULT_USER_IDS", "")

# Admin ID lar (vergul bilan): /status va baza ogohlantirishlari faqat ularga
ADMIN_IDS_RAW = os.environ.get("ADMIN_IDS", "1866463815")

# Botning tashqi manzili (Render avtomatik RENDER_EXTERNAL_URL beradi). WebApp API va webhook uchun.
PUBLIC_URL = (os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")

# Webhook rejimi (ixtiyoriy): USE_WEBHOOK=1 bo'lsa Telegram xabarlarni o'zi yuboradi va uxlab qolgan Render'ni uyg'otadi
USE_WEBHOOK = os.environ.get("USE_WEBHOOK", "").strip().lower() in ("1", "true", "yes", "on")
WEBHOOK_PATH = "/telegram/webhook"
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET") or hashlib.sha256(f"webhook:{TOKEN}".encode()).hexdigest()[:48]

# WebApp initData qancha vaqt amal qiladi (ilova uzoq ochiq tursa ham saqlash ishlashi uchun 7 kun)
INIT_DATA_MAX_AGE_SEC = 7 * 24 * 3600
API_MAX_BODY_BYTES = 2 * 1024 * 1024

# Yuborilgan eslatmalar jurnali Supabase'da shu qatorda saqlanadi (Render qayta ishga tushsa ham yo'qolmaydi)
BOT_STATE_ROW = "sys_bot_state"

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


# Oxirgi Supabase xatosi — /status da ko'rsatish uchun (kalitning o'zi hech qachon yozilmaydi)
SUPABASE_LAST_ERROR = {"text": "", "at": ""}
# Service key rad etilsa (401) — publishable kalitga qaytamiz, shunda bot ishlashda davom etadi
_service_key_rejected = False


def key_kind(key: str) -> str:
    if not key:
        return "yo'q"
    if key.startswith("sb_secret_"):
        return "sb_secret"
    if key.startswith("sb_publishable_"):
        return "sb_publishable (XATO: bu secret emas!)"
    if key.startswith("eyJ"):
        return "JWT (service_role yoki anon)"
    return "noma'lum format"


def _supabase_once(key: str, method: str, path: str, data, extra_headers):
    headers = {
        "apikey": key,
        "Content-Type": "application/json",
        # Standart "Python-urllib" User-Agent'ini ba'zi himoya qatlamlari bloklaydi
        "User-Agent": "habit-tracker-bot/1.0",
    }
    if key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {key}"
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(f"{SUPABASE_URL}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else True


def redact_secrets(text: str) -> str:
    """Xato matnidan kalitlarni olib tashlaydi (masalan "Invalid header value b'sb_secret_...'")"""
    text = str(text)
    for k in (SUPABASE_SERVICE_KEY, SUPABASE_KEY, TOKEN):
        if k and len(k) > 8:
            text = text.replace(k, "***")
    text = re.sub(r"sb_(secret|publishable)_[A-Za-z0-9_\-]*", r"sb_\1_***", text)
    text = re.sub(r"eyJ[A-Za-z0-9_\-\.]+", "eyJ***", text)
    text = re.sub(r"Invalid header value .*", "Invalid header value (kalitda noto'g'ri belgi bor)", text)
    return text


def _remember_error(text: str):
    SUPABASE_LAST_ERROR["text"] = redact_secrets(text)[:300]
    SUPABASE_LAST_ERROR["at"] = datetime.datetime.now(TIMEZONE).strftime("%Y-%m-%d %H:%M")


def supabase_request(method: str, path: str, payload=None, extra_headers=None):
    """Supabase REST API ga HTTP so'rov yuboradi. Xato bo'lsa None."""
    global _service_key_rejected
    use_service = bool(SUPABASE_SERVICE_KEY) and not _service_key_rejected
    key = SUPABASE_SERVICE_KEY if use_service else SUPABASE_KEY
    if not SUPABASE_URL or not key:
        return None
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    try:
        return _supabase_once(key, method, path, data, extra_headers)
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        logger.warning(f"Supabase HTTP {e.code} ({path}): {redact_secrets(err_body)}")
        _remember_error(f"HTTP {e.code} ({path.split('?')[0]}): {err_body}")
        if e.code == 401 and use_service and SUPABASE_KEY:
            # Service key noto'g'ri (boshqa loyihaniki yoki noto'liq nusxa) — publishable bilan davom etamiz
            _service_key_rejected = True
            logger.error("SUPABASE_SERVICE_KEY rad etildi (401) — publishable kalitga o'tildi. Kalitni tekshiring!")
            return supabase_request(method, path, payload, extra_headers)
    except Exception as e:
        logger.warning(f"Supabase request error ({path}): {redact_secrets(e)}")
        _remember_error(f"{type(e).__name__} ({path.split('?')[0]}): {e}")
        if isinstance(e, ValueError) and use_service and SUPABASE_KEY:
            # Kalit HTTP sarlavhaga yaroqsiz — publishable bilan davom etamiz
            _service_key_rejected = True
            logger.error("SUPABASE_SERVICE_KEY yaroqsiz — publishable kalitga o'tildi. Kalitni tekshiring!")
            return supabase_request(method, path, payload, extra_headers)
    return None


def supabase_diagnose(user_id: int) -> dict:
    """/status uchun: ulanish, foydalanuvchi qatori va kalit holati"""
    ref = urllib.parse.urlsplit(SUPABASE_URL).hostname or SUPABASE_URL
    q = urllib.parse.quote(f"tg_{user_id}")
    rows = supabase_request("GET", f"/rest/v1/habit_progress?user_id=eq.{q}&select=user_id,habits")
    if rows is None:
        row_text = "tekshirib bo'lmadi"
    elif isinstance(rows, list) and rows:
        habits = rows[0].get("habits")
        row_text = f"topildi ({len(habits) if isinstance(habits, list) else 0} ta odat)"
    else:
        row_text = "topilmadi"
    return {
        "project": ref.split(".")[0],
        "key_kind": key_kind(SUPABASE_SERVICE_KEY),
        "service_rejected": _service_key_rejected,
        "connected": rows is not None,
        "row": row_text,
        "last_error": SUPABASE_LAST_ERROR["text"],
        "last_error_at": SUPABASE_LAST_ERROR["at"],
    }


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


def get_user_habits(user_id: int) -> list | None:
    """Supabase dan foydalanuvchining odatlarini oladi.
    Qator yo'q bo'lsa — [], Supabase xatosi bo'lsa — None (bo'sh hisobot chizmaslik uchun)."""
    q = urllib.parse.quote(f"tg_{user_id}")
    rows = supabase_request("GET", f"/rest/v1/habit_progress?user_id=eq.{q}&select=habits")
    if rows is None:
        return None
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


_sent_remote_checked: set[str] = set()


def load_sent_for_date(date_str: str) -> set[str]:
    """Kesh/fayldan o'qiydi (tarmoqsiz, tez). Supabase'dagi nusxa ensure_sent_loaded() orqali qo'shiladi."""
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


def fetch_remote_sent(date_str: str) -> set[str]:
    rows = supabase_request("GET", f"/rest/v1/habit_progress?user_id=eq.{BOT_STATE_ROW}&select=theme")
    if isinstance(rows, list) and rows:
        sent = (rows[0].get("theme") or {}).get("sent") or {}
        if isinstance(sent, dict) and sent.get("date") == date_str and isinstance(sent.get("periods"), list):
            return set(str(p) for p in sent["periods"])
    return set()


_sent_save_lock = threading.Lock()


def save_remote_sent(date_str: str):
    # Lock bilan ketma-ket yozamiz va har doim eng so'nggi holatni yuboramiz (eski yozuv yangisini bosmasin)
    with _sent_save_lock:
        periods = set(load_sent_for_date(date_str))
        supabase_request(
        "POST",
        "/rest/v1/habit_progress?on_conflict=user_id",
            payload={
                "user_id": BOT_STATE_ROW,
                "habits": [],
                "theme": {"sent": {"date": date_str, "periods": sorted(periods)}},
                "updated_at": int(time.time() * 1000),
            },
            extra_headers={"Prefer": "resolution=merge-duplicates"},
        )


async def ensure_sent_loaded(date_str: str):
    """Kunning birinchi tekshiruvida Supabase'dagi jurnalni qo'shib oladi (konteyner qayta ishga tushganda dublikat bo'lmasin)"""
    if date_str in _sent_remote_checked:
        return
    remote = await asyncio.to_thread(fetch_remote_sent, date_str)
    _sent_remote_checked.add(date_str)
    load_sent_for_date(date_str).update(remote)


def mark_sent(date_str: str, period: str):
    sent = load_sent_for_date(date_str)
    sent.add(period)
    _sent_cache[date_str] = sent
    try:
        with open(SENT_LOG_FILE, "w", encoding="utf-8") as f:
            json.dump({date_str: list(sent)}, f)
    except Exception:
        pass
    # Supabase'ga fonda yozamiz (event loop'ni to'xtatmaslik uchun)
    threading.Thread(target=save_remote_sent, args=(date_str,), daemon=True).start()


def unmark_sent(date_str: str, period: str):
    load_sent_for_date(date_str).discard(period)
    threading.Thread(target=save_remote_sent, args=(date_str,), daemon=True).start()


def days_counted(year: int, month: int) -> int:
    """Foiz hisoblash uchun kunlar soni: joriy oyda — bugungacha, o'tgan oylarda — butun oy"""
    now = datetime.datetime.now(TIMEZONE)
    if (year, month) == (now.year, now.month):
        return now.day
    return calendar.monthrange(year, month)[1]


def month_day_extremes(habit_lists: list, year: int, month: int):
    """Oy bo'yicha eng ko'p va eng kam belgi qo'yilgan kunlar.
    habit_lists — bir yoki bir nechta foydalanuvchining odatlar ro'yxatlari.
    Natija: (best, worst), har biri (kun, belgilar_soni, teng_kunlar_soni) yoki None.
    Joriy oyda bugun hali tugamagani uchun "eng kam" hisobiga kirmaydi."""
    now = datetime.datetime.now(TIMEZONE)
    is_current = (year, month) == (now.year, now.month)
    last_day = days_counted(year, month)
    if (year, month) > (now.year, now.month):
        return None, None
    prefix = f"{year}-{month:02d}-"
    counts = {d: 0 for d in range(1, last_day + 1)}
    for habits in habit_lists:
        for h in habits or []:
            for k, v in (h.get("records") or {}).items():
                k = str(k)
                if v and k.startswith(prefix):
                    try:
                        d = int(k[len(prefix):])
                    except ValueError:
                        continue
                    if d in counts:
                        counts[d] += 1

    def pick(days, better):
        best_day = None
        for d in days:  # teng bo'lsa — eng oxirgi kun
            if best_day is None or not better(counts[best_day], counts[d]):
                best_day = d
        if best_day is None:
            return None
        ties = sum(1 for d in days if counts[d] == counts[best_day]) - 1
        return best_day, counts[best_day], ties

    days = list(counts)
    best = pick(days, lambda cur, new: cur > new)
    if best and best[1] == 0:
        best = None  # oyda umuman belgi yo'q
    worst_days = [d for d in days if not (is_current and d == now.day)]
    worst = pick(worst_days, lambda cur, new: cur < new)
    return best, worst


def format_day_extreme(item, month: int, total: int | None = None) -> str:
    if not item:
        return "—"
    day, count, ties = item
    value = f"{count}/{total}" if total else f"{count} ta belgi"
    extra = f" (+{ties} kun)" if ties else ""
    return f"*{day}-{UZ_MONTHS[month].lower()}* — {value}{extra}"


def build_webapp_url() -> str:
    """WebApp URL'iga bot server manzilini (?api=...) qo'shadi — webapp xavfsiz API orqali saqlashi uchun"""
    if not PUBLIC_URL:
        return WEBAPP_URL
    parts = urllib.parse.urlsplit(WEBAPP_URL)
    query = dict(urllib.parse.parse_qsl(parts.query))
    query["api"] = PUBLIC_URL
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def get_webapp_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📊 Habit Tracker-ni ochish", web_app=WebAppInfo(url=build_webapp_url()))]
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


LOAD_FAIL_TEXT = (
    "⚠️ Ma'lumotlaringizni hozir bazadan o'qib bo'lmadi.\n"
    "Progressingiz joyida — bu vaqtinchalik ulanish xatosi. Birozdan keyin qayta urinib ko'ring."
)


async def send_monthly_report_to_user(bot, user_id: int, year: int, month: int, extra_note: str = "", habits: list | None = None):
    if habits is None:
        habits = await asyncio.to_thread(get_user_habits, user_id)
    if habits is None:
        # Supabase xatosi — "odat yo'q" degan noto'g'ri bo'sh hisobot yubormaymiz
        try:
            await bot.send_message(chat_id=user_id, text=LOAD_FAIL_TEXT)
        except Exception as e:
            logger.error(f"Xato xabarini yuborib bo'lmadi ({user_id}): {e}")
        return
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
    best, worst = month_day_extremes([habits], year, month)
    if best or worst:
        caption += (
            f"\n🏆 Eng ko'p: {format_day_extreme(best, month, len(habits))}"
            f"\n📉 Eng kam: {format_day_extreme(worst, month, len(habits))}"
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
        "📊 Istalgan payt /report yozib oylik rasmli hisobotni olishingiz mumkin!\n"
        "📈 /stats — bu oydagi eng ko'p va eng kam belgi qo'yilgan kunlaringiz.\n\n"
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


def build_personal_stats_text(habits: list, now: datetime.datetime) -> str:
    """Foydalanuvchining joriy oy statistikasi (/stats va /status uchun)"""
    total = len(habits)
    days = days_counted(now.year, now.month)
    prefix = f"{now.year}-{now.month:02d}-"
    today_key = now.strftime("%Y-%m-%d")
    done = sum(1 for h in habits for k, v in (h.get("records") or {}).items() if v and str(k).startswith(prefix))
    done_today = sum(1 for h in habits if (h.get("records") or {}).get(today_key))
    possible = total * days
    pct = round(done / possible * 100) if possible else 0
    best, worst = month_day_extremes([habits], now.year, now.month)
    return (
        f"📅 *{UZ_MONTHS[now.month]} {now.year} — sizning statistikangiz*\n\n"
        f"✅ Bu oy: *{done} / {possible}* (*{pct}%*)\n"
        f"📌 Bugun: *{done_today} / {total}*\n"
        f"🏆 Eng ko'p: {format_day_extreme(best, now.month, total)}\n"
        f"📉 Eng kam: {format_day_extreme(worst, now.month, total)}"
    )


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Hamma uchun: joriy oy statistikasi — eng ko'p va eng kam belgi qo'yilgan kunlar"""
    user = update.effective_user
    await asyncio.to_thread(save_user, user.id, user.first_name, user.username)
    habits = await asyncio.to_thread(get_user_habits, user.id)
    if habits is None:
        await update.message.reply_text(LOAD_FAIL_TEXT)
        return
    if not habits:
        await update.message.reply_text(
            "Hozircha odatlaringiz yo'q. Ilovani ochib odat qo'shing 👇",
            reply_markup=get_webapp_keyboard(),
        )
        return
    now = datetime.datetime.now(TIMEZONE)
    await update.message.reply_text(
        build_personal_stats_text(habits, now),
        parse_mode="Markdown",
        reply_markup=get_webapp_keyboard(),
    )


async def status_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin uchun: baza va bot holati, Supabase diagnostikasi, barcha foydalanuvchilar statistikasi"""
    user = update.effective_user
    await asyncio.to_thread(save_user, user.id, user.first_name, user.username)
    if not is_admin(user.id):
        # Oddiy foydalanuvchiga — o'z statistikasi
        await stats_cmd(update, context)
        return
    diag = await asyncio.to_thread(supabase_diagnose, user.id)
    db_mb = await asyncio.to_thread(get_db_size_mb)
    users_count = len(await asyncio.to_thread(load_users))
    now = datetime.datetime.now(TIMEZONE)
    db_text = f"*{db_mb} MB* / {int(DB_LIMIT_MB)} MB" if db_mb is not None else "tekshirib bo'lmadi"

    if diag["service_rejected"]:
        key_text = f"*RAD ETILDI* — {md(diag['key_kind'])}, publishable bilan ishlayapti"
    elif SUPABASE_SERVICE_KEY:
        key_text = f"*bor* ({md(diag['key_kind'])})"
    else:
        key_text = "*yo'q*"

    api_text = "yoqilgan" if PUBLIC_URL else "yoq (PUBLIC\\_URL topilmadi)"
    lines = [
        "⚙️ *Bot va Baza Holati*\n",
        f"🗄 Supabase loyiha: `{diag['project']}`",
        f"🔌 Ulanish: *{'OK' if diag['connected'] else 'XATO'}*",
        f"🙋 Sizning qatoringiz (tg\\_{user.id}): *{md(diag['row'])}*",
        f"💾 Baza hajmi: {db_text}",
        f"👥 Foydalanuvchilar: *{users_count}*",
        f"🕒 Toshkent vaqti: *{now.strftime('%Y-%m-%d %H:%M')}*",
        "",
        f"🔐 Service key: {key_text}",
        f"🌐 WebApp API: *{api_text}*",
        f"📡 Rejim: *{'webhook' if (USE_WEBHOOK and PUBLIC_URL) else 'polling'}*",
    ]
    if diag["last_error"]:
        lines.append(f"\n⚠️ Oxirgi Supabase xatosi ({diag['last_error_at']}):\n{md(diag['last_error'])}")

    my_habits = await asyncio.to_thread(get_user_habits, user.id)
    if my_habits:
        lines.append("\n" + build_personal_stats_text(my_habits, now))
    all_habits = await asyncio.to_thread(get_all_habits)
    if all_habits:
        all_best, all_worst = month_day_extremes(list(all_habits.values()), now.year, now.month)
        lines.append(
            f"\n👥 *Barcha foydalanuvchilar ({len(all_habits)} ta)*\n"
            f"🏆 Eng ko'p: {format_day_extreme(all_best, now.month)}\n"
            f"📉 Eng kam: {format_day_extreme(all_worst, now.month)}"
        )

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def test_reminder_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Sinov eslatmasi"""
    user = update.effective_user
    await asyncio.to_thread(save_user, user.id, user.first_name, user.username)
    habits = await asyncio.to_thread(get_user_habits, user.id) or []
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

    await ensure_sent_loaded(today_str)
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
    await ensure_sent_loaded(today_str)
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
    await ensure_sent_loaded(today_str)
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


# ---------------------------------------------------------------------------
# WebApp API: Telegram initData imzosi tekshiriladi → foydalanuvchi faqat O'Z ma'lumotini o'qiy/yoza oladi
# ---------------------------------------------------------------------------

def validate_init_data(init_data: str) -> dict | None:
    """Telegram WebApp initData'ni bot tokeni bilan tekshiradi. To'g'ri bo'lsa user dict, aks holda None.
    https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app"""
    if not init_data or not TOKEN:
        return None
    try:
        pairs = urllib.parse.parse_qsl(init_data, keep_blank_values=True)
    except Exception:
        return None
    data = dict(pairs)
    received_hash = data.pop("hash", None)
    if not received_hash:
        return None
    check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    calc_hash = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc_hash, received_hash):
        return None
    try:
        auth_date = int(data.get("auth_date", "0"))
    except ValueError:
        return None
    if time.time() - auth_date > INIT_DATA_MAX_AGE_SEC:
        return None
    try:
        user = json.loads(data.get("user", "{}"))
    except Exception:
        return None
    if not isinstance(user, dict) or not str(user.get("id", "")).isdigit():
        return None
    return user


def api_get_progress(tg_id: int):
    q = urllib.parse.quote(f"tg_{tg_id}")
    return supabase_request("GET", f"/rest/v1/habit_progress?user_id=eq.{q}&select=habits,theme,updated_at")


def api_save_progress(tg_id: int, body: dict) -> bool:
    habits = body.get("habits")
    theme = body.get("theme")
    updated_at = body.get("updated_at")
    if not isinstance(habits, list):
        return False
    if theme is not None and not isinstance(theme, dict):
        return False
    if not isinstance(updated_at, (int, float)) or isinstance(updated_at, bool):
        updated_at = int(time.time() * 1000)
    res = supabase_request(
        "POST",
        "/rest/v1/habit_progress?on_conflict=user_id",
        payload={"user_id": f"tg_{tg_id}", "habits": habits, "theme": theme, "updated_at": int(updated_at)},
        extra_headers={"Prefer": "resolution=merge-duplicates"},
    )
    return res is not None


_APP = None   # telegram Application (webhook uchun)
_LOOP = None  # asosiy asyncio loop


class BotHTTPHandler(BaseHTTPRequestHandler):
    server_version = "HabitTracker/1.0"

    # --- yordamchilar ---
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Telegram-Init-Data")
        self.send_header("Access-Control-Max-Age", "86400")

    def _send(self, code: int, body: bytes = b"", content_type: str = "text/plain; charset=utf-8", cors: bool = False):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if cors:
            self._cors()
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", cors=True)

    def _read_body(self) -> bytes | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if length <= 0 or length > API_MAX_BODY_BYTES:
            return None
        return self.rfile.read(length)

    def _path(self) -> str:
        return urllib.parse.urlsplit(self.path).path.rstrip("/") or "/"

    def _auth_user(self) -> dict | None:
        return validate_init_data(self.headers.get("X-Telegram-Init-Data", ""))

    # --- metodlar ---
    def do_HEAD(self):
        # UptimeRobot kabi monitorlar standart holatda HEAD yuboradi
        self._send(200)

    def do_OPTIONS(self):
        self._send(204, cors=True)

    def do_GET(self):
        path = self._path()
        if path == "/api/progress":
            user = self._auth_user()
            if not user:
                return self._json(401, {"error": "invalid init data"})
            rows = api_get_progress(int(user["id"]))
            if not isinstance(rows, list):
                return self._json(502, {"error": "storage unavailable"})
            return self._json(200, rows)
        now_str = datetime.datetime.now(TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")
        self._send(200, f"Habit Tracker Bot faol ishlamoqda! Vaqt: {now_str}".encode("utf-8"))

    def do_POST(self):
        path = self._path()
        if path == "/api/progress":
            user = self._auth_user()
            if not user:
                return self._json(401, {"error": "invalid init data"})
            raw = self._read_body()
            try:
                body = json.loads(raw.decode("utf-8")) if raw else None
            except Exception:
                body = None
            if not isinstance(body, dict) or not isinstance(body.get("habits"), list):
                return self._json(400, {"error": "bad body"})
            if not api_save_progress(int(user["id"]), body):
                return self._json(502, {"error": "save failed"})
            return self._json(200, {"ok": True})

        if path == WEBHOOK_PATH and USE_WEBHOOK:
            if not hmac.compare_digest(self.headers.get("X-Telegram-Bot-Api-Secret-Token", ""), WEBHOOK_SECRET):
                return self._send(403)
            raw = self._read_body()
            try:
                data = json.loads(raw.decode("utf-8")) if raw else None
            except Exception:
                data = None
            if not isinstance(data, dict) or _APP is None or _LOOP is None:
                return self._send(400)
            update = Update.de_json(data, _APP.bot)
            asyncio.run_coroutine_threadsafe(_APP.update_queue.put(update), _LOOP)
            return self._send(200)

        self._send(404)

    def log_message(self, format, *args):
        pass


def run_http_server():
    port = int(os.environ.get("PORT", 10000))
    server = ThreadingHTTPServer(("0.0.0.0", port), BotHTTPHandler)
    server.daemon_threads = True
    logger.info(f"HTTP server (health + API{' + webhook' if USE_WEBHOOK else ''}) {port}-portda ishga tushdi...")
    server.serve_forever()


def build_application():
    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("report", report_cmd))
    app.add_handler(CommandHandler("status", status_cmd))
    app.add_handler(CommandHandler("stats", stats_cmd))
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
        time=datetime.time(hour=MAINTENANCE_SLOT[1], minute=MAINTENANCE_SLOT[2], tzinfo=TIMEZONE),
        name="daily_maintenance",
        job_kwargs=job_kwargs,
    )

    job_queue.run_repeating(
        check_missed_reminders,
        interval=180,
        first=10,
        name="missed_reminders_check",
    )
    return app


async def main():
    global _APP, _LOOP
    # Port darhol ochilishi kerak (Render health-check), shuning uchun HTTP server birinchi
    threading.Thread(target=run_http_server, daemon=True).start()

    app = build_application()
    _APP = app
    _LOOP = asyncio.get_running_loop()

    stop_event = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            _LOOP.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, RuntimeError, ValueError):
            pass  # Windows

    async with app:
        await app.start()

        if PUBLIC_URL:
            # Menyu tugmasi ham API manzili bilan ochilsin (ma'lumot xavfsiz API orqali saqlanadi)
            try:
                await app.bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(text="📊 Habit Tracker", web_app=WebAppInfo(url=build_webapp_url()))
                )
            except Exception as e:
                logger.warning(f"Menyu tugmasini sozlab bo'lmadi: {e}")

        # "/" menyusida buyruqlar ro'yxati ko'rinsin
        try:
            await app.bot.set_my_commands([
                BotCommand("start", "Ilovani ochish"),
                BotCommand("stats", "Bu oy: eng ko'p va eng kam kunlar"),
                BotCommand("report", "Oylik rasmli hisobot"),
            ])
        except Exception as e:
            logger.warning(f"Buyruqlar ro'yxatini sozlab bo'lmadi: {e}")

        if USE_WEBHOOK and PUBLIC_URL:
            await app.bot.set_webhook(
                url=f"{PUBLIC_URL}{WEBHOOK_PATH}",
                secret_token=WEBHOOK_SECRET,
                allowed_updates=Update.ALL_TYPES,
                drop_pending_updates=False,
            )
            mode = "webhook"
        else:
            if USE_WEBHOOK:
                logger.warning("USE_WEBHOOK yoqilgan, lekin PUBLIC_URL/RENDER_EXTERNAL_URL yo'q — polling ishlatiladi.")
            # start_polling avval o'rnatilgan webhook'ni o'zi o'chiradi
            await app.updater.start_polling(drop_pending_updates=False)
            mode = "polling"

        users_count = len(await asyncio.to_thread(load_users))
        logger.info(
            f"Telegram Bot + Supabase ishga tushdi! Rejim: {mode}. Foydalanuvchilar: {users_count}. "
            f"Service key: {'bor' if SUPABASE_SERVICE_KEY else 'yoq'}. API: {PUBLIC_URL or 'yoq'}"
        )

        try:
            await stop_event.wait()
        finally:
            if app.updater and app.updater.running:
                await app.updater.stop()
            await app.stop()


if __name__ == '__main__':
    if TOKEN == "YOUR_TELEGRAM_BOT_TOKEN_HERE" or not TOKEN:
        logger.error("BOT_TOKEN topilmadi!")
        sys.exit(1)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
