import os
import re
import sqlite3
import logging
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler, 
    CallbackQueryHandler, ConversationHandler, filters, ContextTypes
)
import pdfplumber
import easyocr

# إعداد محرك OCR
reader = easyocr.Reader(['ar', 'en'], gpu=False)

logging.basicConfig(level=logging.INFO)
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "8999585544:AAEjMxkSHmpwGYuxXIohH6uAQUoIh_u9fNU")

# ----------------- قاعدة البيانات SQLite -----------------
def init_db():
    conn = sqlite3.connect("bankak.db")
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ref_no TEXT UNIQUE,
            trans_date TEXT,
            from_account TEXT,
            amount REAL,
            customer_name TEXT DEFAULT 'غير محدد',
            note TEXT DEFAULT 'لا يوجد',
            file_id TEXT DEFAULT '',
            note_file_id TEXT DEFAULT ''
        )
    ''')
    try:
        cursor.execute("ALTER TABLE transactions ADD COLUMN file_id TEXT DEFAULT ''")
    except sqlite3.OperationalError:
        pass
    try:
        cursor.execute("ALTER TABLE transactions ADD COLUMN note_file_id TEXT DEFAULT ''")
    except sqlite3.OperationalError:
        pass

    conn.commit()
    conn.close()

init_db()

# ----------------- حالات المحادثة -----------------
WAITING_CUSTOMER = 1
WAITING_NOTE = 2
WAITING_SEARCH_ACCOUNT = 3
WAITING_SEARCH_AMOUNT = 4
WAITING_SEARCH_DATE = 5
WAITING_SEARCH_REF = 6

# ----------------- استخراج البيانات -----------------
def parse_bankak_text(text):
    data = {
        'reference': 'غير متوفر',
        'date': 'غير محدد',
        'from_account': 'غير معروف',
        'amount': 0.0
    }

    # 1. التاريخ والزمن
    date_match = re.search(r'(\d{1,2}[-/\s][A-Za-z0-9]{3,4}[-/\s]\d{4}\s+\d{2}:\d{2}:\d{2})', text)
    if not date_match:
        date_match = re.search(r'(\d{1,2}[-/\s]\d{1,2}[-/\s]\d{4}\s+\d{2}:\d{2}:\d{2})', text)
    if not date_match:
        date_match = re.search(r'(\d{1,2}[-/\s][A-Za-z0-9]{3,4}[-/\s]\d{4})', text)
    
    if date_match:
        data['date'] = date_match.group(1).strip()

    # 2. رقم العملية
    ref_match = re.search(r'\b(2\d{8,11})\b', text)
    if ref_match:
        data['reference'] = ref_match.group(1)

    # 3. من حساب
    accounts = re.findall(r'\b\d{4}\s*\d{4}\s*\d{4}\s*\d{4}\b', text)
    if not accounts:
        accounts = re.findall(r'\b\d{16}\b', text)

    if accounts:
        data['from_account'] = re.sub(r'\D', '', accounts[0])

    # 4. المبلغ
    amounts = re.findall(r'[\d,]+\.\d{2}', text)
    if amounts:
        data['amount'] = float(amounts[-1].replace(',', ''))
    else:
        amounts_no_decimal = re.findall(r'\b\d{1,3}(?:,\d{3})+\b', text)
        if amounts_no_decimal:
            data['amount'] = float(amounts_no_decimal[-1].replace(',', ''))

    return data

def save_transaction(data, file_id=""):
    conn = sqlite3.connect("bankak.db")
    cursor = conn.cursor()
    try:
        cursor.execute('''
            INSERT INTO transactions (ref_no, trans_date, from_account, amount, file_id)
            VALUES (?, ?, ?, ?, ?)
        ''', (data['reference'], data['date'], data['from_account'], data['amount'], file_id))
        conn.commit()
    except sqlite3.IntegrityError:
        cursor.execute('UPDATE transactions SET file_id = ? WHERE ref_no = ?', (file_id, data['reference']))
        conn.commit()
    conn.close()

def update_db_field(ref_no, field, value):
    conn = sqlite3.connect("bankak.db")
    cursor = conn.cursor()
    cursor.execute(f'UPDATE transactions SET {field} = ? WHERE ref_no = ?', (value, ref_no))
    conn.commit()
    conn.close()

# ----------------- أوامر البوت -----------------
async def post_init(application):
    commands = [
        BotCommand("start", "الرئيسية وبدء التشغيل"),
        BotCommand("ref", "البحث برقم العملية"),
        BotCommand("search", "البحث برقم الحساب"),
        BotCommand("amount", "البحث بالمبلغ"),
        BotCommand("date", "البحث بالتاريخ")
    ]
    await application.bot.set_my_commands(commands)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    welcome_text = (
        "✨🏦 **أهلاً بك في بوت إشعارات بنكك!** 🏦✨\n\n"
        "📸 أرسل صورة الإشعار أو ملف الـ PDF لقراءته وحفظه تلقائياً.\n\n"
        "🔍 /ref - البحث برقم العملية\n"
        "💳 /search - البحث برقم الحساب\n"
        "💰 /amount - البحث بالمبلغ\n"
        "📅 /date - البحث بتاريخ العملية"
    )
    await update.message.reply_text(welcome_text, parse_mode="Markdown")

async def handle_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = await update.message.reply_text("⏳ جاري تحليل الإشعار وقراءة البيانات...")
    
    try:
        file_id = ""
        if update.message.photo:
            photo = update.message.photo[-1]
            file_id = photo.file_id
            file = await context.bot.get_file(file_id)
            file_path = "temp.jpg"
            await file.download_to_drive(file_path)
            
            results = reader.readtext(file_path, detail=0, paragraph=False)
            parsed_data = parse_bankak_text("\n".join(results))
            
        elif update.message.document:
            doc = update.message.document
            file_id = doc.file_id
            file = await context.bot.get_file(file_id)
            file_path = "temp.pdf"
            await file.download_to_drive(file_path)
            with pdfplumber.open(file_path) as pdf:
                text = "\n".join([page.extract_text() or '' for page in pdf.pages])
            parsed_data = parse_bankak_text(text)
        else:
            await msg.edit_text("❌ يرجى إرسال صورة أو ملف PDF فقط.")
            return

        save_transaction(parsed_data, file_id)
        ref = parsed_data['reference']

        keyboard = [
            [
                InlineKeyboardButton("👤 اسم العميل", callback_data=f"cust_{ref}"),
                InlineKeyboardButton("✏️ إضافة ملاحظة", callback_data=f"note_{ref}")
            ]
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)

        await msg.edit_text(
            f"✅ **تم استخراج وحفظ الإشعار بنجاح!**\n\n"
            f"🔢 **رقم العملية:** `{parsed_data['reference']}`\n"
            f"📅 **التاريخ والزمن:** `{parsed_data['date']}`\n"
            f"👤 **من حساب:** `{parsed_data['from_account']}`\n"
            f"💰 **المبلغ:** {parsed_data['amount']:,.2f} SDG\n"
            f"👤 **العميل:** غير محدد\n"
            f"📝 **ملاحظة:** لا يوجد",
            parse_mode="Markdown",
            reply_markup=reply_markup
        )
    except Exception as e:
        await msg.edit_text(f"❌ حدث خطأ أثناء المعالجة: {e}")

# ----------------- الأزرار والملاحظات -----------------
async def button_click(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    
    data = query.data
    if data.startswith("cust_"):
        ref = data.split("_")[1]
        context.user_data['active_ref'] = ref
        await query.message.reply_text(f"✍️ أرسل **اسم العميل** للعملية رقم `{ref}`:", parse_mode="Markdown")
        return WAITING_CUSTOMER
    elif data.startswith("note_"):
        ref = data.split("_")[1]
        context.user_data['active_ref'] = ref
        await query.message.reply_text(f"✍️ أرسل **الملاحظة** النصية أو **صورة الملاحظة** للعملية رقم `{ref}`:", parse_mode="Markdown")
        return WAITING_NOTE

async def set_customer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    customer = update.message.text
    ref = context.user_data.get('active_ref')
    if ref:
        update_db_field(ref, 'customer_name', customer)
        await update.message.reply_text(f"✅ تم تسجيل اسم العميل: **{customer}** للعملية `{ref}`", parse_mode="Markdown")
    return ConversationHandler.END

async def set_note(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ref = context.user_data.get('active_ref')
    if not ref:
        return ConversationHandler.END

    if update.message.photo:
        photo_id = update.message.photo[-1].file_id
        update_db_field(ref, 'note_file_id', photo_id)
        if update.message.caption:
            update_db_field(ref, 'note', update.message.caption)
        await update.message.reply_text(f"✅ تم حفظ صورة الملاحظة بنجاح للعملية `{ref}`", parse_mode="Markdown")
    elif update.message.text:
        note_text = update.message.text
        update_db_field(ref, 'note', note_text)
        await update.message.reply_text(f"✅ تم إضافة الملاحظة: **{note_text}** للعملية `{ref}`", parse_mode="Markdown")
        
    return ConversationHandler.END

# ----------------- دالة عرض النتائج والإشعارات -----------------
async def send_result_item(update: Update, context: ContextTypes.DEFAULT_TYPE, row):
    ref_no, trans_date, from_account, amount, customer_name, note, file_id, note_file_id = row
    
    caption_text = (
        f"🔢 **رقم العملية:** `{ref_no}`\n"
        f"📅 **التاريخ والزمن:** {trans_date}\n"
        f"👤 **من حساب:** `{from_account}`\n"
        f"💰 **المبلغ:** {amount:,.2f} SDG\n"
        f"👤 **العميل:** {customer_name}\n"
        f"📝 **الملاحظة:** {note}"
    )
    
    if file_id:
        try:
            await context.bot.send_photo(chat_id=update.effective_chat.id, photo=file_id, caption=caption_text, parse_mode="Markdown")
        except Exception:
            try:
                await context.bot.send_document(chat_id=update.effective_chat.id, document=file_id, caption=caption_text, parse_mode="Markdown")
            except Exception:
                await update.message.reply_text(caption_text, parse_mode="Markdown")
    else:
        await update.message.reply_text(caption_text, parse_mode="Markdown")

    if note_file_id:
        await context.bot.send_photo(chat_id=update.effective_chat.id, photo=note_file_id, caption=f"🖼️ **صورة الملاحظة المرفقة للعملية:** `{ref_no}`", parse_mode="Markdown")

# ----------------- أوامر البحث -----------------
# 1. البحث برقم العملية
async def search_ref_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.args:
        await execute_ref_search(update, context, context.args[0])
        return ConversationHandler.END
    else:
        await update.message.reply_text("🔢 **يرجى إرسال رقم العملية للبحث عنها:**", parse_mode="Markdown")
        return WAITING_SEARCH_REF

async def process_ref_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await execute_ref_search(update, context, update.message.text)
    return ConversationHandler.END

async def execute_ref_search(update: Update, context: ContextTypes.DEFAULT_TYPE, ref_str: str):
    ref_query = ref_str.strip()
    conn = sqlite3.connect("bankak.db")
    cursor = conn.cursor()
    cursor.execute('SELECT ref_no, trans_date, from_account, amount, customer_name, note, file_id, note_file_id FROM transactions WHERE ref_no LIKE ?', (f'%{ref_query}%',))
    results = cursor.fetchall()
    conn.close()

    if not results:
        await update.message.reply_text(f"🔍 لم يتم العثور على أية عملية برقم: `{ref_query}`", parse_mode="Markdown")
        return

    for row in results:
        await send_result_item(update, context, row)

# 2. البحث برقم الحساب
async def search_account_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.args:
        await execute_account_search(update, context, context.args[0])
        return ConversationHandler.END
    else:
        await update.message.reply_text("💳 **يرجى إرسال رقم الحساب المراد البحث عنه:**", parse_mode="Markdown")
        return WAITING_SEARCH_ACCOUNT

async def process_account_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await execute_account_search(update, context, update.message.text)
    return ConversationHandler.END

async def execute_account_search(update: Update, context: ContextTypes.DEFAULT_TYPE, account_str: str):
    account_query = account_str.strip()
    conn = sqlite3.connect("bankak.db")
    cursor = conn.cursor()
    cursor.execute('SELECT ref_no, trans_date, from_account, amount, customer_name, note, file_id, note_file_id FROM transactions WHERE from_account LIKE ?', (f'%{account_query}%',))
    results = cursor.fetchall()
    conn.close()

    if not results:
        await update.message.reply_text(f"🔍 لم يتم العثور على أي تحويلات قادمة من الحساب: `{account_query}`", parse_mode="Markdown")
        return

    await update.message.reply_text(f"📂 **تم العثور على {len(results)} عملية للحساب:** `{account_query}`", parse_mode="Markdown")
    for row in results:
        await send_result_item(update, context, row)

# 3. البحث بالمبلغ
async def search_amount_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.args:
        await execute_amount_search(update, context, context.args[0])
        return ConversationHandler.END
    else:
        await update.message.reply_text("💰 **يرجى إرسال المبلغ المراد البحث عنه:**", parse_mode="Markdown")
        return WAITING_SEARCH_AMOUNT

async def process_amount_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await execute_amount_search(update, context, update.message.text)
    return ConversationHandler.END

async def execute_amount_search(update: Update, context: ContextTypes.DEFAULT_TYPE, amt_str: str):
    try:
        amt_query = float(amt_str.replace(',', '').strip())
    except ValueError:
        await update.message.reply_text("❌ يرجى إدخال مبلغ مالي صحيح.")
        return

    conn = sqlite3.connect("bankak.db")
    cursor = conn.cursor()
    cursor.execute('SELECT ref_no, trans_date, from_account, amount, customer_name, note, file_id, note_file_id FROM transactions WHERE amount = ?', (amt_query,))
    results = cursor.fetchall()
    conn.close()

    if not results:
        await update.message.reply_text(f"🔍 لم يتم العثور على عمليات بالمبلغ: `{amt_query:,.2f} SDG`", parse_mode="Markdown")
        return

    await update.message.reply_text(f"💰 **تم العثور على {len(results)} عملية بالمبلغ:** `{amt_query:,.2f} SDG`", parse_mode="Markdown")
    for row in results:
        await send_result_item(update, context, row)

# 4. البحث بالتاريخ
async def search_date_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.args:
        await execute_date_search(update, context, context.args[0])
        return ConversationHandler.END
    else:
        await update.message.reply_text("📅 **يرجى إرسال التاريخ للبحث (مثال: 26-Aug-2026):**", parse_mode="Markdown")
        return WAITING_SEARCH_DATE

async def process_date_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await execute_date_search(update, context, update.message.text)
    return ConversationHandler.END

async def execute_date_search(update: Update, context: ContextTypes.DEFAULT_TYPE, date_str: str):
    date_query = date_str.strip()
    conn = sqlite3.connect("bankak.db")
    cursor = conn.cursor()
    cursor.execute('SELECT ref_no, trans_date, from_account, amount, customer_name, note, file_id, note_file_id FROM transactions WHERE trans_date LIKE ?', (f'%{date_query}%',))
    results = cursor.fetchall()
    conn.close()

    if not results:
        await update.message.reply_text(f"🔍 لم يتم العثور على أي عمليات بتاريخ: `{date_query}`", parse_mode="Markdown")
        return

    await update.message.reply_text(f"📅 **تم العثور على {len(results)} عملية بتاريخ:** `{date_query}`", parse_mode="Markdown")
    for row in results:
        await send_result_item(update, context, row)

# ----------------- تشغيل البوت -----------------
if __name__ == '__main__':
    app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .connect_timeout(30.0)
        .read_timeout(30.0)
        .write_timeout(30.0)
        .get_updates_read_timeout(30.0)
        .build()
    )

    conv_handler = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(button_click),
            CommandHandler("ref", search_ref_cmd),
            CommandHandler("search", search_account_cmd),
            CommandHandler("amount", search_amount_cmd),
            CommandHandler("date", search_date_cmd),
        ],
        states={
            WAITING_CUSTOMER: [MessageHandler(filters.TEXT & ~filters.COMMAND, set_customer)],
            WAITING_NOTE: [MessageHandler((filters.TEXT | filters.PHOTO) & ~filters.COMMAND, set_note)],
            WAITING_SEARCH_REF: [MessageHandler(filters.TEXT & ~filters.COMMAND, process_ref_search)],
            WAITING_SEARCH_ACCOUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, process_account_search)],
            WAITING_SEARCH_AMOUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, process_amount_search)],
            WAITING_SEARCH_DATE: [MessageHandler(filters.TEXT & ~filters.COMMAND, process_date_search)],
        },
        fallbacks=[]
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(conv_handler)
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.ALL, handle_media))
    
    print("🚀 تم تشغيل البوت مع التنسيق الجديد الجذاب!")
    app.run_polling()