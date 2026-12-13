#
from config import API_KEY, API_SECRET, TELEGRAM_TOKEN
from html import escape
from db import get_client
from telegram.error import RetryAfter, TelegramError
import requests
import time
import hmac
import hashlib
import asyncio
from urllib.parse import urlencode
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, filters, ContextTypes
)
#
from db import (
    init_db, get_balance, add_balance, deduct_balance,
    is_order_used, save_order,
    set_pending, get_pending, clear_pending,
    add_insta_account, get_insta_accounts,
    get_insta_account_by_id, delete_insta_account
)

# ============================================================
# الإعدادات
# ============================================================






ADMIN_ID = 8993088092
BINANCE_PAY_ID = '1124632840'

BASE_URL = "https://api.binance.com"
TIME_WINDOW = 3 * 24 * 60 * 60 * 1000

processing_lock = asyncio.Lock()

# ============================================================
# دوال Binance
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
    url = BASE_URL + "/sapi/v1/pay/transactions?" + query_string + "&signature=" + signature
    headers = {"X-MBX-APIKEY": API_KEY}

    try:
        response = requests.get(url, headers=headers, timeout=20)
        result = response.json()
        if not result.get("success"):
            error_msg = result.get("message", result.get("msg", "خطأ غير معروف"))
            return None, f"Binance: {error_msg}"
        transactions = result.get("data", [])
        for transaction in transactions:
            transaction_order_id = str(transaction.get("orderId", "")).strip()
            if transaction_order_id == order_id:
                tx_time = transaction.get("timestamp", 0)
                if tx_time and (int(time.time() * 1000) - tx_time) > TIME_WINDOW:
                    return None, "المعاملة قديمة (أكثر من 3 أيام)"
                return transaction, None
        return None, "لم يتم العثور على المعاملة"
    except Exception as e:
        return None, f"حدث خطأ: {str(e)}"

# ============================================================
# القوائم
# ============================================================

def main_menu(user_id):
    rows = [[InlineKeyboardButton("Deposit", callback_data="pay_binance")]]
    if user_id == ADMIN_ID:
        rows.append([InlineKeyboardButton("الأدمن", callback_data="admin_panel")])
    return InlineKeyboardMarkup(rows)

def register_user(user_id):
    client = get_client()
    try:
        client.execute("INSERT OR IGNORE INTO users (user_id, balance) VALUES (?, 0)", [user_id])
    finally:
        client.close()

def registered_users():
    client = get_client()
    try:
        return [row[0] for row in client.execute("SELECT user_id FROM users").rows]
    finally:
        client.close()

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if update.effective_chat.type != 'private':
        return
    register_user(user.id)
    context.user_data.pop('broadcast_wait', None)
    context.user_data.pop('broadcast_text', None)
    context.user_data.pop('awaiting_amount', None)
    await update.message.reply_text(
        f"أهلاً بك {escape(user.first_name)} في المتجر\n\nبيانات حسابك:\nالآيدي: {user.id}\nالرصيد: {get_balance(user.id):.2f} USDT\n\nنوفرلكم خدمات تلقائيه او يدويه ل جميع الاشتراكات والخدمات\nهدفنا هو راحتكم🤍\n\nاختر الخدمة المطلوبة من القائمة أدناه:",
        parse_mode="HTML",
        reply_markup=main_menu(user.id)
    )

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if query.data.startswith("admin_"):
        if query.from_user.id != ADMIN_ID or query.message.chat.type != "private":
            return
        if query.data == "admin_panel":
            context.user_data.pop("broadcast_wait", None)
            context.user_data.pop("broadcast_text", None)
            await query.message.reply_text(f"لوحة الأدمن\n\nعدد المستخدمين: {len(registered_users())}", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("رسالة جماعية", callback_data="admin_broadcast")]]))
        elif query.data == "admin_broadcast":
            context.user_data.pop("awaiting_amount", None)
            context.user_data.pop("broadcast_text", None)
            context.user_data["broadcast_wait"] = True
            await query.message.reply_text("أرسل نص الرسالة الجماعية.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("إلغاء", callback_data="admin_cancel")]]))
        elif query.data == "admin_cancel":
            context.user_data.pop("broadcast_wait", None)
            context.user_data.pop("broadcast_text", None)
            await query.message.reply_text("تم الإلغاء.")
        elif query.data == "admin_send":
            message = context.user_data.pop("broadcast_text", None)
            if not message:
                return
            recipients = registered_users()
            await query.message.reply_text("جاري الإرسال...")
            sent = failed = 0
            for uid in recipients:
                try:
                    try:
                        await context.bot.send_message(chat_id=uid, text=message)
                    except RetryAfter as e:
                        delay = e.retry_after
                        await asyncio.sleep((delay.total_seconds() if hasattr(delay, "total_seconds") else float(delay)) + 1)
                        await context.bot.send_message(chat_id=uid, text=message)
                    sent += 1
                except TelegramError:
                    failed += 1
                await asyncio.sleep(0.06)
            await query.message.reply_text(f"تم الإرسال: {sent}\nفشل الإرسال: {failed}")
        return
    if query.data == "pay_binance":
        context.user_data['awaiting_amount'] = True
        await query.message.reply_text("أرسل المبلغ الذي تريد شحنه (بالأرقام فقط).")
    else:
        await query.message.edit_reply_markup(reply_markup=main_menu(query.from_user.id))

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if update.effective_chat.type != 'private':
        return
    register_user(user_id)
    text = update.message.text.strip()
    if user_id == ADMIN_ID and context.user_data.pop('broadcast_wait', False):
        context.user_data['broadcast_text'] = text
        await update.message.reply_text('معاينة الرسالة:\n\n' + text[:3900], reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton('تأكيد الإرسال', callback_data='admin_send'), InlineKeyboardButton('إلغاء', callback_data='admin_cancel')]]))
        return

    # ============================================================
    # انتظار مبلغ الشحن
    # ============================================================
    if context.user_data.get('awaiting_amount'):
        try:
            amount = float(text)
            if amount <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("⚠️ أرسل مبلغاً صحيحاً (أرقام فقط).")
            return
        set_pending(user_id, amount)
        context.user_data['awaiting_amount'] = False
        await update.message.reply_text(
            f"✅ تم تسجيل المبلغ: `{amount} USDT`\n\n"
            f"⏳ **في انتظار التحويل**\n\n"
            f"حوّل المبلغ إلى حساب Binance Pay التالي:\n"
            f"🆔 `{BINANCE_PAY_ID}`\n\n"
            f"بعد التحويل، أرسل **رقم المعاملة (Order ID)** هنا.",
            parse_mode="Markdown"
        )
        return

    # ============================================================
    # التحقق من رقم المعاملة
    # ============================================================
    if text.isdigit():
        async with processing_lock:
            pending_amount = get_pending(user_id)
            if pending_amount is None:
                await update.message.reply_text("⚠️ لم تحدد مبلغاً بعد. اضغط على زر Deposit أولاً.")
                return

            msg = await update.message.reply_text("🔍 جاري التحقق...")
            if is_order_used(text):
                await msg.edit_text("❌ رقم الأوردر مستخدم من قبل.")
                return

            transaction, error = find_transaction(text)
            if error:
                await msg.edit_text(f"❌ {error}")
                return

            tx_amount = float(transaction.get("amount", 0))
            tx_currency = transaction.get("currency", "USDT")
            save_order(text, user_id, tx_amount)

            if abs(tx_amount - pending_amount) < 0.001:
                add_balance(user_id, pending_amount)
                clear_pending(user_id)
                new_balance = get_balance(user_id)
                await msg.edit_text(
                    f"✅ **تم شحن رصيدك بنجاح**\n\n"
                    f"💰 المبلغ: `{tx_amount} {tx_currency}`\n"
                    f"💳 رصيدك الجديد: `{new_balance} USDT`",
                    parse_mode="Markdown"
                )
                try:
                    await context.bot.send_message(
                        chat_id=ADMIN_ID,
                        text=f"✅ شحن ناجح\nالمستخدم: `{user_id}`\nالمبلغ: `{tx_amount}`\nرقم: `{text}`",
                        parse_mode="Markdown"
                    )
                except Exception as e:
                    print(f"فشل إشعار الأدمن: {e}")
            else:
                await msg.edit_text(
                    f"❌ **المبلغ غير مطابق**\n\n"
                    f"المطلوب: `{pending_amount} USDT`\n"
                    f"المدفوع: `{tx_amount} {tx_currency}`\n\n"
                    f"⚠️ لم يتم شحن رصيدك.",
                    parse_mode="Markdown"
                )
                try:
                    await context.bot.send_message(
                        chat_id=ADMIN_ID,
                        text=f"⚠️ مبلغ غير مطابق\nالمستخدم: `{user_id}`\nالمطلوب: `{pending_amount}`\nالمدفوع: `{tx_amount}`\nرقم: `{text}`",
                        parse_mode="Markdown"
                    )
                except Exception as e:
                    print(f"فشل إشعار الأدمن: {e}")

# ============================================================
# تشغيل البوت
# ============================================================

def main():
    init_db()
    app = Application.builder().token(TELEGRAM_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    print("🤖 البوت يعمل...")
    app.run_polling()

if __name__ == "__main__":
    main()