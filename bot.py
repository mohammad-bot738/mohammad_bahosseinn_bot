import os
import sqlite3
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime, timezone

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup
)
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, ContextTypes, filters
)

# Secrets/settings are read from environment variables, not hard-coded.
BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_ID = int(os.environ.get("ADMIN_ID", "738330425"))
CARD_NUMBER = os.environ.get("CARD_NUMBER", "6219861314716027")
CARDHOLDER = os.environ.get("CARDHOLDER", "محمدحسین جعفرزاده")

PACKAGES = {
    "15": ("۱۵ گیگ", 120000),
    "30": ("۳۰ گیگ", 250000),
    "45": ("۴۵ گیگ", 380000),
    "60": ("۶۰ گیگ", 500000),
    "75": ("۷۵ گیگ", 650000),
}

DB_PATH = os.environ.get("DB_PATH", "orders.sqlite3")
logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO
)
log = logging.getLogger(__name__)


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT,
                package_key TEXT NOT NULL,
                package_name TEXT NOT NULL,
                price INTEGER NOT NULL,
                receipt_file_id TEXT,
                status TEXT NOT NULL DEFAULT 'awaiting_receipt',
                created_at TEXT NOT NULL
            )
        """)


def money(n):
    return f"{n:,}".replace(",", "٬") + " تومان"


def is_admin(user_id):
    return user_id == ADMIN_ID


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [
        [InlineKeyboardButton("🛒 خرید کانفیگ", callback_data="buy")],
        [InlineKeyboardButton("📦 پیگیری سفارش", callback_data="track")]
    ]
    await update.message.reply_text(
        "سلام! به فروشگاه کانفیگ خوش آمدی.\n"
        "برای ثبت سفارش، روی «خرید کانفیگ» بزن.",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def show_packages(query):
    rows = []
    for key, (name, price) in PACKAGES.items():
        rows.append([InlineKeyboardButton(
            f"{name} — {money(price)}", callback_data=f"pkg:{key}"
        )])
    await query.edit_message_text(
        "حجم موردنظرت را انتخاب کن:",
        reply_markup=InlineKeyboardMarkup(rows)
    )


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user_id = query.from_user.id
    data = query.data

    if data == "buy":
        await show_packages(query)
        return

    if data == "track":
        with db() as conn:
            orders = conn.execute(
                "SELECT id, package_name, status, created_at FROM orders "
                "WHERE user_id=? ORDER BY id DESC LIMIT 5", (user_id,)
            ).fetchall()
        if not orders:
            await query.edit_message_text("هنوز سفارشی ثبت نکرده‌ای.")
            return
        status_names = {
            "awaiting_receipt": "در انتظار رسید پرداخت",
            "receipt_sent": "رسید ارسال شده؛ در انتظار بررسی مدیر",
            "paid": "پرداخت تأیید شده؛ در انتظار ارسال کانفیگ",
            "completed": "کانفیگ ارسال شده",
            "rejected": "رسید تأیید نشد؛ با پشتیبانی تماس بگیر",
        }
        text = "آخرین سفارش‌های تو:\n\n" + "\n".join(
            f"سفارش #{o['id']} — {o['package_name']}\n"
            f"وضعیت: {status_names.get(o['status'], o['status'])}"
            for o in orders
        )
        await query.edit_message_text(text)
        return

    if data.startswith("pkg:"):
        key = data.split(":", 1)[1]
        if key not in PACKAGES:
            await query.edit_message_text("این گزینه معتبر نیست.")
            return
        name, price = PACKAGES[key]
        username = query.from_user.username or ""
        with db() as conn:
            cur = conn.execute(
                "INSERT INTO orders (user_id, username, package_key, package_name, "
                "price, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, username, key, name, price, "awaiting_receipt",
                 datetime.now(timezone.utc).isoformat())
            )
            order_id = cur.lastrowid

        await query.edit_message_text(
            f"سفارش #{order_id} ثبت شد.\n\n"
            f"بسته: {name}\nمبلغ: {money(price)}\n\n"
            f"لطفاً مبلغ را به کارت زیر واریز کن:\n"
            f"شماره کارت: {CARD_NUMBER}\n"
            f"به نام: {CARDHOLDER}\n\n"
            "بعد از پرداخت، عکس رسید را همین‌جا به صورت عکس ارسال کن.\n"
            "تا زمان تأیید مدیر، سفارش در انتظار بررسی می‌ماند."
        )
        return

    if data.startswith("approve:") or data.startswith("reject:") or data.startswith("config:"):
        if not is_admin(user_id):
            await query.edit_message_reply_markup(reply_markup=None)
            return
        action, order_id_text = data.split(":", 1)
        order_id = int(order_id_text)
        with db() as conn:
            order = conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
            if not order:
                await query.message.reply_text("سفارش پیدا نشد.")
                return
            if action == "approve":
                conn.execute("UPDATE orders SET status='paid' WHERE id=?", (order_id,))
                await context.bot.send_message(
                    order["user_id"],
                    f"✅ پرداخت سفارش #{order_id} تأیید شد.\n"
                    "کانفیگت در حال آماده‌سازی است؛ لطفاً منتظر بمان."
                )
                await query.message.reply_text(
                    f"پرداخت سفارش #{order_id} تأیید شد. برای تحویل کانفیگ، دکمه زیر را بزن.",
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton("📨 ارسال کانفیگ", callback_data=f"config:{order_id}")
                    ]])
                )
            elif action == "reject":
                conn.execute("UPDATE orders SET status='rejected' WHERE id=?", (order_id,))
                await context.bot.send_message(
                    order["user_id"],
                    f"❌ رسید سفارش #{order_id} تأیید نشد. "
                    "لطفاً با پشتیبانی تماس بگیر."
                )
                await query.message.reply_text(f"رسید سفارش #{order_id} رد شد.")
            elif action == "config":
                if order["status"] != "paid":
                    await query.message.reply_text("ابتدا باید پرداخت سفارش تأیید شود.")
                    return
                context.user_data["awaiting_config_order"] = order_id
                await query.message.reply_text(
                    f"حالا لینک یا متن کانفیگ سفارش #{order_id} را در یک پیام بفرست."
                )
        return


async def receipt_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if is_admin(user.id):
        order_id = context.user_data.get("awaiting_config_order")
        if order_id:
            await deliver_config(update, context, order_id)
        return

    if not update.message.photo:
        return

    with db() as conn:
        order = conn.execute(
            "SELECT * FROM orders WHERE user_id=? AND status='awaiting_receipt' "
            "ORDER BY id DESC LIMIT 1", (user.id,)
        ).fetchone()
        if not order:
            await update.message.reply_text(
                "سفارش بازی که منتظر رسید باشد پیدا نشد. ابتدا «خرید کانفیگ» را انتخاب کن."
            )
            return
        file_id = update.message.photo[-1].file_id
        conn.execute(
            "UPDATE orders SET receipt_file_id=?, status='receipt_sent' WHERE id=?",
            (file_id, order["id"])
        )

    username = f"@{user.username}" if user.username else "ندارد"
    admin_text = (
        f"🧾 رسید پرداخت جدید\n"
        f"سفارش: #{order['id']}\n"
        f"مشتری: {user.full_name}\n"
        f"آیدی عددی: {user.id}\n"
        f"نام کاربری: {username}\n"
        f"بسته: {order['package_name']}\n"
        f"مبلغ: {money(order['price'])}"
    )
    buttons = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ تأیید پرداخت", callback_data=f"approve:{order['id']}"),
        InlineKeyboardButton("❌ رد رسید", callback_data=f"reject:{order['id']}")
    ]])
    await context.bot.send_photo(
        chat_id=ADMIN_ID,
        photo=file_id,
        caption=admin_text,
        reply_markup=buttons
    )
    await update.message.reply_text(
        f"رسید سفارش #{order['id']} دریافت شد. پس از بررسی مدیر، نتیجه به تو اعلام می‌شود."
    )


async def deliver_config(update, context, order_id):
    if not is_admin(update.effective_user.id):
        return
    if not update.message.text:
        await update.message.reply_text("لطفاً کانفیگ را به صورت متن یا لینک ارسال کن.")
        return
    config_text = update.message.text.strip()
    with db() as conn:
        order = conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        if not order or order["status"] != "paid":
            await update.message.reply_text("این سفارش وجود ندارد یا پرداخت آن تأیید نشده است.")
            context.user_data.pop("awaiting_config_order", None)
            return
        conn.execute("UPDATE orders SET status='completed' WHERE id=?", (order_id,))

    try:
        await context.bot.send_message(
            chat_id=order["user_id"],
            text=f"🎉 کانفیگ سفارش #{order_id} آماده است:\n\n{config_text}\n\n"
                 "برای واردکردن، لینک را در برنامه سازگار خود وارد یا کپی کن."
        )
        await update.message.reply_text(f"✅ کانفیگ سفارش #{order_id} برای مشتری ارسال شد.")
    except Exception:
        with db() as conn:
            conn.execute("UPDATE orders SET status='paid' WHERE id=?", (order_id,))
        await update.message.reply_text(
            "ارسال به مشتری ناموفق بود. احتمالاً مشتری هنوز ربات را Start نکرده است. "
            "از او بخواه ربات را باز کند و /start بزند؛ سپس دوباره تلاش کن."
        )
    context.user_data.pop("awaiting_config_order", None)


async def admin_orders(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    with db() as conn:
        orders = conn.execute(
            "SELECT id, user_id, package_name, price, status FROM orders "
            "ORDER BY id DESC LIMIT 15"
        ).fetchall()
    if not orders:
        await update.message.reply_text("هنوز سفارشی ثبت نشده است.")
        return
    text = "آخرین سفارش‌ها:\n\n" + "\n".join(
        f"#{o['id']} | کاربر {o['user_id']} | {o['package_name']} | "
        f"{money(o['price'])} | {o['status']}" for o in orders
    )
    await update.message.reply_text(text)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "برای خرید از دکمه «خرید کانفیگ» استفاده کن.\n"
        "برای دیدن وضعیت سفارش، «پیگیری سفارش» را بزن."
    )


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.exception("Unhandled exception", exc_info=context.error)


def start_health_server():
    """Tiny HTTP server so Render Web Service can check that the process is alive."""
    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path in ("/", "/health"):
                body = b"Bot is running"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format, *args):
            return

    port = int(os.environ.get("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("Health server listening on port %s", port)


def main():
    init_db()
    start_health_server()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("orders", admin_orders))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.PHOTO, receipt_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receipt_handler))
    app.add_error_handler(error_handler)
    log.info("Bot started")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
