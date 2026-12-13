import os
from threading import Thread
from http.server import HTTPServer, BaseHTTPRequestHandler
from telegram.error import BadRequest

from config import API_KEY, API_SECRET, TELEGRAM_TOKEN
from html import escape

import requests
import time
import hmac
import hashlib
import asyncio
import math

from urllib.parse import urlencode

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup
)

from telegram.error import TelegramError, RetryAfter

from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    filters,
    ContextTypes
)

from db import (
    init_db,
    get_client,
    get_balance,
    add_balance,
    is_order_used,
    save_order,
    set_pending,
    get_pending,
    clear_pending
)


# ============================================================
# CONFIGURATION
# ============================================================

ADMIN_ID = 8993088092
BINANCE_PAY_ID = "1124632840"

BASE_URL = "https://api.binance.com"

TIME_WINDOW = 3 * 24 * 60 * 60 * 1000

USD_TO_JOD = 0.65

processing_lock = asyncio.Lock()


# ============================================================
# DATABASE
# ============================================================

def init_preferences():
    client = get_client()

    try:
        client.execute("""
            CREATE TABLE IF NOT EXISTS user_preferences (
                user_id INTEGER PRIMARY KEY,
                lang TEXT DEFAULT 'ar',
                currency TEXT DEFAULT 'USD'
            )
        """)
    finally:
        client.close()


def register_user(user_id):
    client = get_client()

    try:
        client.execute("""
            INSERT OR IGNORE INTO users
            (user_id, balance)
            VALUES (?, 0)
        """, [user_id])
    finally:
        client.close()


def registered_users():
    client = get_client()

    try:
        result = client.execute(
            "SELECT user_id FROM users"
        )

        return [row[0] for row in result.rows]

    finally:
        client.close()


def get_preferences(user_id):
    client = get_client()

    try:
        result = client.execute("""
            SELECT lang, currency
            FROM user_preferences
            WHERE user_id = ?
        """, [user_id])

        if result.rows:
            return tuple(result.rows[0])

        return "ar", "USD"

    finally:
        client.close()


def save_preferences(user_id, lang, currency):
    client = get_client()

    try:
        client.execute("""
            INSERT INTO user_preferences
            (user_id, lang, currency)
            VALUES (?, ?, ?)

            ON CONFLICT(user_id) DO UPDATE SET
                lang = excluded.lang,
                currency = excluded.currency

        """, [user_id, lang, currency])

    finally:
        client.close()


# ============================================================
# LANGUAGE AND CURRENCY
# ============================================================

def tr(user_id, ar, en):
    lang, _ = get_preferences(user_id)

    return en if lang == "en" else ar


def display_amount(user_id, amount):
    _, currency = get_preferences(user_id)

    amount = float(amount)

    if currency == "JOD":
        jod = amount * USD_TO_JOD

        return f"{jod:.2f} JOD"

    return f"{amount:.2f} USD"


def display_balance(user_id):
    return display_amount(
        user_id,
        get_balance(user_id)
    )


def display_price(user_id, price_usd):
    return display_amount(user_id, price_usd)


# ============================================================
# BINANCE
# ============================================================

def create_signature(params):
    query_string = urlencode(params)

    signature = hmac.new(
        API_SECRET.encode("utf-8"),
        query_string.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()

    return query_string, signature


def find_transaction(order_id):
    order_id = str(order_id).strip()

    params = {
        "timestamp": int(time.time() * 1000),
        "recvWindow": 5000,
        "limit": 100
    }

    query_string, signature = create_signature(params)

    url = (
        BASE_URL
        + "/sapi/v1/pay/transactions?"
        + query_string
        + "&signature="
        + signature
    )

    headers = {
        "X-MBX-APIKEY": API_KEY
    }

    try:
        response = requests.get(
            url,
            headers=headers,
            timeout=20
        )

        result = response.json()

        if not result.get("success"):
            return None, "api_error"

        transactions = result.get("data", [])

        for transaction in transactions:

            transaction_order_id = str(
                transaction.get("orderId", "")
            ).strip()

            if transaction_order_id != order_id:
                continue

            tx_time = int(
                transaction.get("transactionTime")
                or transaction.get("timestamp")
                or 0
            )

            if not tx_time:
                return None, "invalid"

            if int(time.time() * 1000) - tx_time > TIME_WINDOW:
                return None, "expired"

            return transaction, None

        return None, "not_found"

    except Exception:
        return None, "api_error"


# ============================================================
# MAIN MENU
# ============================================================

def main_menu(user_id):

    rows = [
        [
            InlineKeyboardButton(
                tr(user_id, "شحن الرصيد", "Deposit"),
                callback_data="pay_binance"
            )
        ],
        [
            InlineKeyboardButton(
                tr(user_id, "الإعدادات", "Settings"),
                callback_data="settings"
            )
        ]
    ]

    rows.insert(1, [
        InlineKeyboardButton(
            tr(user_id, "حسابات ميديا", "Social Media Accounts"),
            callback_data="media_accounts"
        )
    ])

    if user_id == ADMIN_ID:

        rows.append([
            InlineKeyboardButton(
                tr(user_id, "الأدمن", "Admin"),
                callback_data="admin_panel"
            )
        ])

    return InlineKeyboardMarkup(rows)


def profile_text(user):

    uid = user.id

    name = escape(user.first_name or "User")

    balance = display_balance(uid)

    return tr(
        uid,

        f"أهلاً بك {name} في المتجر\n\n"
        f"بيانات حسابك:\n"
        f"الآيدي: <code>{uid}</code>\n"
        f"الرصيد: {balance}\n\n"
        f"نوفرلكم خدمات تلقائيه او يدويه "
        f"ل جميع الاشتراكات والخدمات\n"
        f"هدفنا هو راحتكم🤍\n\n"
        f"اختر الخدمة المطلوبة من القائمة أدناه:",

        f"Welcome {name} to the store\n\n"
        f"Account Information:\n"
        f"User ID: <code>{uid}</code>\n"
        f"Balance: {balance}\n\n"
        f"We provide automatic and manual "
        f"subscription services.\n"
        f"Your convenience is our goal 🤍\n\n"
        f"Choose a service from the menu below:"
    )


async def start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if update.effective_chat.type != "private":
        return

    user = update.effective_user

    register_user(user.id)

    context.user_data.pop("awaiting_amount", None)
    context.user_data.pop("broadcast_wait", None)
    context.user_data.pop("broadcast_text", None)

    await update.message.reply_text(
        profile_text(user),
        parse_mode="HTML",
        reply_markup=main_menu(user.id)
    )


# ============================================================
# SETTINGS
# ============================================================

def settings_menu(user_id):

    lang, currency = get_preferences(user_id)

    language_name = (
        "العربية" if lang == "ar" else "English"
    )

    currency_name = tr(
        user_id,
        "الدولار الأمريكي" if currency == "USD"
        else "الدينار الأردني",
        "US Dollar" if currency == "USD"
        else "Jordanian Dinar"
    )

    text = tr(
        user_id,

        f"الإعدادات\n\n"
        f"اللغة الحالية: {language_name}\n\n"
        f"العملة الحالية: {currency_name}",

        f"Settings\n\n"
        f"Current Language: {language_name}\n\n"
        f"Current Currency: {currency_name}"
    )

    keyboard = InlineKeyboardMarkup([

        [
            InlineKeyboardButton(
                tr(
                    user_id,
                    "تغيير اللغة",
                    "Change Language"
                ),
                callback_data="settings_lang"
            )
        ],

        [
            InlineKeyboardButton(
                tr(
                    user_id,
                    "تغيير العملة",
                    "Change Currency"
                ),
                callback_data="settings_currency"
            )
        ],

        [
            InlineKeyboardButton(
                tr(user_id, "رجوع", "Back"),
                callback_data="main_back"
            )
        ]

    ])

    return text, keyboard


async def handle_settings(query):

    uid = query.from_user.id
    data = query.data

    lang, currency = get_preferences(uid)

    if data == "settings_lang":

        keyboard = InlineKeyboardMarkup([

            [
                InlineKeyboardButton(
                    "العربية" + (" ✓" if lang == "ar" else ""),
                    callback_data="settings_ar"
                )
            ],

            [
                InlineKeyboardButton(
                    "English" + (" ✓" if lang == "en" else ""),
                    callback_data="settings_en"
                )
            ],

            [
                InlineKeyboardButton(
                    tr(uid, "رجوع", "Back"),
                    callback_data="settings"
                )
            ]

        ])

        await query.message.edit_text(
            tr(uid, "اختر اللغة المطلوبة", "Choose your language"),
            reply_markup=keyboard
        )

        return

    if data == "settings_currency":

        keyboard = InlineKeyboardMarkup([

            [
                InlineKeyboardButton(
                    tr(uid, "الدولار USD", "US Dollar USD")
                    + (" ✓" if currency == "USD" else ""),
                    callback_data="settings_USD"
                )
            ],

            [
                InlineKeyboardButton(
                    tr(uid, "الدينار JOD", "Jordanian Dinar JOD")
                    + (" ✓" if currency == "JOD" else ""),
                    callback_data="settings_JOD"
                )
            ],

            [
                InlineKeyboardButton(
                    tr(uid, "رجوع", "Back"),
                    callback_data="settings"
                )
            ]

        ])

        await query.message.edit_text(
            tr(uid, "اختر العملة المطلوبة", "Choose your currency"),
            reply_markup=keyboard
        )

        return

    if data == "settings_ar":
        save_preferences(uid, "ar", currency)

    elif data == "settings_en":
        save_preferences(uid, "en", currency)

    elif data == "settings_USD":
        save_preferences(uid, lang, "USD")

    elif data == "settings_JOD":
        save_preferences(uid, lang, "JOD")

    text, keyboard = settings_menu(uid)

    await query.message.edit_text(
        text,
        reply_markup=keyboard
    )


# ============================================================
# ADMIN PANEL
# ============================================================

def admin_menu(uid):

    count = len(registered_users())

    text = tr(
        uid,
        f"لوحة الأدمن\n\nعدد المستخدمين: {count}",
        f"Admin Panel\n\nTotal Users: {count}"
    )

    keyboard = InlineKeyboardMarkup([

        [
            InlineKeyboardButton(
                tr(uid, "رسالة جماعية", "Broadcast"),
                callback_data="admin_broadcast"
            )
        ],

        [
            InlineKeyboardButton(
                tr(uid, "رجوع", "Back"),
                callback_data="main_back"
            )
        ]

    ])

    return text, keyboard


async def handle_admin(query, context):

    uid = query.from_user.id

    if uid != ADMIN_ID:
        return

    data = query.data

    if data == "admin_panel":

        context.user_data.pop("broadcast_wait", None)
        context.user_data.pop("broadcast_text", None)

        text, keyboard = admin_menu(uid)

        await query.message.edit_text(
            text,
            reply_markup=keyboard
        )

    elif data == "admin_broadcast":

        context.user_data.pop("awaiting_amount", None)
        context.user_data.pop("broadcast_text", None)

        context.user_data["broadcast_wait"] = True

        await query.message.edit_text(

            tr(
                uid,
                "أرسل نص الرسالة الجماعية.",
                "Send the broadcast message."
            ),

            reply_markup=InlineKeyboardMarkup([

                [
                    InlineKeyboardButton(
                        tr(uid, "إلغاء", "Cancel"),
                        callback_data="admin_cancel"
                    )
                ]

            ])
        )

    elif data == "admin_cancel":

        context.user_data.pop("broadcast_wait", None)
        context.user_data.pop("broadcast_text", None)

        text, keyboard = admin_menu(uid)

        await query.message.edit_text(
            text,
            reply_markup=keyboard
        )

    elif data == "admin_send":

        message = context.user_data.pop(
            "broadcast_text", None
        )

        if not message:
            return

        recipients = registered_users()

        status = await query.message.edit_text(
            tr(uid, "جاري الإرسال...", "Sending...")
        )

        sent = 0
        failed = 0

        for recipient in recipients:

            try:

                try:
                    await context.bot.send_message(
                        chat_id=recipient,
                        text=message
                    )

                except RetryAfter as error:

                    delay = error.retry_after

                    if hasattr(delay, "total_seconds"):
                        delay = delay.total_seconds()

                    await asyncio.sleep(float(delay) + 1)

                    await context.bot.send_message(
                        chat_id=recipient,
                        text=message
                    )

                sent += 1

            except TelegramError:
                failed += 1

            await asyncio.sleep(0.06)

        await status.edit_text(

            tr(
                uid,

                f"انتهى الإرسال\n\n"
                f"عدد المستخدمين: {len(recipients)}\n"
                f"تم الإرسال: {sent}\n"
                f"فشل الإرسال: {failed}",

                f"Broadcast Completed\n\n"
                f"Total Users: {len(recipients)}\n"
                f"Sent: {sent}\n"
                f"Failed: {failed}"
            ),

            reply_markup=InlineKeyboardMarkup([

                [
                    InlineKeyboardButton(
                        tr(uid, "رجوع", "Back"),
                        callback_data="admin_panel"
                    )
                ]

            ])
        )


# ============================================================
# BUTTON HANDLER
# ============================================================

async def button_handler(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    query = update.callback_query

    await query.answer()

    if update.effective_chat.type != "private":
        return

    uid = query.from_user.id

    register_user(uid)

    data = query.data

    if data == "main_back":

        context.user_data.pop("awaiting_amount", None)
        context.user_data.pop("broadcast_wait", None)
        context.user_data.pop("broadcast_text", None)

        await query.message.edit_text(
            profile_text(query.from_user),
            parse_mode="HTML",
            reply_markup=main_menu(uid)
        )

        return

    if data == "media_accounts":
        context.user_data.pop("awaiting_amount", None)
        await query.message.edit_text(
            tr(uid, "حسابات ميديا", "Social Media Accounts"),
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(tr(uid, "واتس", "WhatsApp"), callback_data="media_whatsapp")],
                [InlineKeyboardButton(tr(uid, "انستا", "Instagram"), callback_data="media_instagram")],
                [InlineKeyboardButton(tr(uid, "تويتر", "Twitter"), callback_data="media_twitter")],
                [InlineKeyboardButton(tr(uid, "رجوع", "Back"), callback_data="main_back")]
            ])
        )
        return

    if data in ("media_whatsapp", "media_instagram", "media_twitter"):
        names = {
            "media_whatsapp": ("واتس", "WhatsApp"),
            "media_instagram": ("انستا", "Instagram"),
            "media_twitter": ("تويتر", "Twitter")
        }
        await query.message.edit_text(
            tr(uid, *names[data]) + "\n\n" + tr(uid, "قريباً", "Coming soon"),
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(tr(uid, "رجوع", "Back"), callback_data="media_accounts")]
            ])
        )
        return

    if data.startswith("settings"):

        context.user_data.pop("awaiting_amount", None)

        await handle_settings(query)

        return

    if data.startswith("admin_"):

        await handle_admin(query, context)

        return

    if data == "pay_binance":

        context.user_data.pop("broadcast_wait", None)
        context.user_data.pop("broadcast_text", None)

        context.user_data["awaiting_amount"] = True

        await query.message.reply_text(

            tr(
                uid,

                "أرسل المبلغ الذي تريد شحنه "
                "بالدولار USDT.",

                "Enter the amount you want "
                "to deposit in USDT."
            ),

            reply_markup=InlineKeyboardMarkup([

                [
                    InlineKeyboardButton(
                        tr(uid, "إلغاء", "Cancel"),
                        callback_data="main_back"
                    )
                ]

            ])
        )


# ============================================================
# MESSAGE HANDLER
# ============================================================

async def handle_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if update.effective_chat.type != "private":
        return

    uid = update.effective_user.id

    register_user(uid)

    text = update.message.text.strip()

    # ========================================================
    # BROADCAST MESSAGE
    # ========================================================

    if uid == ADMIN_ID and context.user_data.get("broadcast_wait"):

        if not text:
            return

        context.user_data["broadcast_wait"] = False

        context.user_data["broadcast_text"] = text

        await update.message.reply_text(

            tr(
                uid,
                "معاينة الرسالة:\n\n",
                "Message Preview:\n\n"
            ) + text[:3900],

            reply_markup=InlineKeyboardMarkup([

                [
                    InlineKeyboardButton(
                        tr(
                            uid,
                            "تأكيد الإرسال",
                            "Confirm Broadcast"
                        ),
                        callback_data="admin_send"
                    )
                ],

                [
                    InlineKeyboardButton(
                        tr(uid, "إلغاء", "Cancel"),
                        callback_data="admin_cancel"
                    )
                ]

            ])
        )

        return

    # ========================================================
    # DEPOSIT AMOUNT
    # ========================================================

    if context.user_data.get("awaiting_amount"):

        try:

            amount = float(text)

            if not math.isfinite(amount) or amount <= 0:
                raise ValueError

        except ValueError:

            await update.message.reply_text(
                tr(
                    uid,
                    "أرسل مبلغاً صحيحاً.",
                    "Enter a valid amount."
                )
            )

            return

        set_pending(uid, amount)

        context.user_data["awaiting_amount"] = False

        amount_display = display_amount(uid, amount)

        await update.message.reply_text(

            tr(
                uid,

                f"<b>في انتظار التحويل</b>\n\n"
                f"المبلغ: {amount_display}\n"
                f"المبلغ المطلوب للتحويل: {amount} USDT\n\n"
                f"Binance Pay ID:\n"
                f"<code>{BINANCE_PAY_ID}</code>\n\n"
                f"بعد التحويل أرسل رقم المعاملة Order ID.",

                f"<b>Waiting for Payment</b>\n\n"
                f"Amount: {amount_display}\n"
                f"Required transfer: {amount} USDT\n\n"
                f"Binance Pay ID:\n"
                f"<code>{BINANCE_PAY_ID}</code>\n\n"
                f"After payment, send the Order ID."
            ),

            parse_mode="HTML"
        )

        return

    # ========================================================
    # ORDER VERIFICATION
    # ========================================================

    if text.isdigit():

        async with processing_lock:

            pending_amount = get_pending(uid)

            if pending_amount is None:

                await update.message.reply_text(

                    tr(
                        uid,
                        "حدد مبلغ الشحن أولاً.",
                        "Select a deposit amount first."
                    )
                )

                return

            msg = await update.message.reply_text(
                tr(uid, "جاري التحقق...", "Verifying...")
            )

            if is_order_used(text):

                await msg.edit_text(

                    tr(
                        uid,
                        "رقم المعاملة مستخدم سابقاً.",
                        "This Order ID has already been used."
                    )
                )

                return

            transaction, error = await asyncio.to_thread(
                find_transaction,
                text
            )

            if error:

                errors = {

                    "expired": (
                        "المعاملة قديمة.",
                        "The transaction has expired."
                    ),

                    "not_found": (
                        "لم يتم العثور على المعاملة.",
                        "Transaction not found."
                    ),

                    "invalid": (
                        "بيانات المعاملة غير مكتملة.",
                        "Incomplete transaction data."
                    ),

                    "api_error": (
                        "تعذر الاتصال بـ Binance.",
                        "Unable to connect to Binance."
                    )
                }

                ar, en = errors.get(
                    error,
                    ("حدث خطأ.", "An error occurred.")
                )

                await msg.edit_text(tr(uid, ar, en))

                return

            tx_amount = float(
                transaction.get("amount", 0)
            )

            tx_currency = str(
                transaction.get("currency", "")
            ).upper()

            # Accept positive USDT amounts only.
            if (
                tx_currency != "USDT"
                or not math.isfinite(tx_amount)
                or tx_amount <= 0
            ):

                await msg.edit_text(

                    tr(
                        uid,
                        "المعاملة ليست دفعة USDT صالحة.",
                        "This is not a valid USDT payment."
                    )
                )

                return

            if abs(tx_amount - pending_amount) >= 0.001:

                await msg.edit_text(

                    tr(
                        uid,

                        f"المبلغ غير مطابق\n\n"
                        f"المطلوب: {pending_amount} USDT\n"
                        f"المدفوع: {tx_amount} USDT",

                        f"Amount Mismatch\n\n"
                        f"Required: {pending_amount} USDT\n"
                        f"Paid: {tx_amount} USDT"
                    )
                )

                return

            # Save and credit together in a database batch.
            client = get_client()

            try:

                client.batch([

                    (
                        """
                        INSERT INTO used_orders
                        (order_id, user_id, amount, used_at)
                        VALUES (?, ?, ?, ?)
                        """,

                        [
                            text,
                            uid,
                            tx_amount,
                            int(time.time() * 1000)
                        ]
                    ),

                    (
                        """
                        INSERT INTO users (user_id, balance)
                        VALUES (?, ?)
                        ON CONFLICT(user_id)
                        DO UPDATE SET balance = balance + ?
                        """,

                        [uid, tx_amount, tx_amount]
                    ),

                    (
                        """
                        DELETE FROM pending_payments
                        WHERE user_id = ?
                        """,

                        [uid]
                    )

                ])

            except Exception:

                await msg.edit_text(

                    tr(
                        uid,
                        "تعذر تسجيل الدفعة. تواصل مع الأدمن.",
                        "Unable to record payment. Contact admin."
                    )
                )

                return

            finally:
                client.close()

            balance = display_balance(uid)

            amount_display = display_amount(uid, tx_amount)

            await msg.edit_text(

                tr(
                    uid,

                    f"<b>تم شحن رصيدك بنجاح</b>\n\n"
                    f"المبلغ: {amount_display}\n\n"
                    f"رصيدك الجديد: {balance}",

                    f"<b>Deposit Successful</b>\n\n"
                    f"Amount: {amount_display}\n\n"
                    f"New Balance: {balance}"
                ),

                parse_mode="HTML",

                reply_markup=InlineKeyboardMarkup([

                    [
                        InlineKeyboardButton(
                            tr(uid, "رجوع", "Back"),
                            callback_data="main_back"
                        )
                    ]

                ])
            )

            try:

                await context.bot.send_message(

                    chat_id=ADMIN_ID,

                    text=tr(
                        ADMIN_ID,

                        f"عملية شحن جديدة\n\n"
                        f"المستخدم: {uid}\n"
                        f"المبلغ: {tx_amount} USDT\n"
                        f"رقم المعاملة: {text}",

                        f"New Deposit\n\n"
                        f"User ID: {uid}\n"
                        f"Amount: {tx_amount} USDT\n"
                        f"Order ID: {text}"
                    )
                )

            except TelegramError:
                pass

        return


# ============================================================
# RUN BOT
# ============================================================

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        pass

def run_server():
    HTTPServer(("0.0.0.0", int(os.environ.get("PORT", "10000"))), HealthHandler).serve_forever()

async def error_handler(update, context):
    if isinstance(context.error, BadRequest) and "message is not modified" in str(context.error).lower():
        return
    import logging
    logging.getLogger(__name__).error("Update failed", exc_info=context.error)

def main():

    init_db()
    init_preferences()

    app = (
        Application.builder()
        .token(TELEGRAM_TOKEN)
        .build()
    )

    app.add_handler(
        CommandHandler("start", start)
    )

    app.add_handler(
        CallbackQueryHandler(button_handler)
    )

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_message
        )
    )

    print("Bot is running...")

    app.add_error_handler(error_handler)
    Thread(target=run_server, daemon=True).start()
    app.run_polling()


if __name__ == "__main__":
    main()
