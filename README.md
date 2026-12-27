# Habit Tracker Pro

Telegram Mini App (`index.html`, Vercel) + Telegram bot (`bot.py`, Render/Docker) + Supabase.

## Render muhit o'zgaruvchilari

| O'zgaruvchi | Majburiy | Tavsif |
|---|---|---|
| `BOT_TOKEN` | ha | BotFather tokeni |
| `WEBAPP_URL` | ha | Vercel'dagi sahifa manzili |
| `SUPABASE_SERVICE_KEY` | tavsiya | Supabase **secret** kaliti. Faqat Render'da saqlang, hech qachon `index.html` ga qo'ymang |
| `ADMIN_IDS` | yo'q | Standart: `1866463815`. `/status` va baza ogohlantirishlari faqat shularga |
| `USE_WEBHOOK` | yo'q | `1` bo'lsa polling o'rniga webhook (uxlab qolgan Render'ni Telegram uyg'otadi) |
| `PUBLIC_URL` | yo'q | Bot manzili. Render'da `RENDER_EXTERNAL_URL` avtomatik ishlatiladi |
| `SUPABASE_URL`, `SUPABASE_KEY` | yo'q | Standart qiymatlar kodda |

## Xavfsizlikni yoqish tartibi

1. Render'da `SUPABASE_SERVICE_KEY` ni qo'shing va deploy tugashini kuting.
2. Botga `/status` yozing: **Service key: bor**, **WebApp API: yoqilgan** chiqishi kerak.
3. Botdagi tugma orqali ilovani oching, belgi qo'ying: yuqorida yashil **Saqlandi** chiqadi.
4. Shundan keyingina Supabase → SQL Editor'da `supabase/secure_rls.sql` ni ishga tushiring.

## Ma'lumot xavfsizligi (sinxronlash qoidalari)

- Har bir o'zgarish darhol telefonda (localStorage) saqlanadi.
- Server holati yuklanmaguncha serverga hech narsa yozilmaydi.
- Ikki tomonda o'zgarish bo'lsa birlashtiriladi: belgilangan kunlar o'chmaydi.
- Serverga yetib bormagan o'zgarish keyingi ochilishda ham saqlanib qoladi.

## CSS

Tailwind oldindan build qilinib `index.html` ichiga joylangan. Yangi Tailwind klass qo'shsangiz:

```
python tools/build_css.py <tailwind-v3-standalone-cli>
```
