import os
import logging
import sqlite3
import re
import asyncio
from datetime import datetime, timedelta
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes

# ==================== 猴子补丁：修复 Python 3.14 的 get_event_loop ====================
if not hasattr(asyncio, '_ptb_patched'):
    _orig_get_event_loop = asyncio.get_event_loop
    def _patched_get_event_loop():
        try:
            return _orig_get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            return loop
    asyncio.get_event_loop = _patched_get_event_loop
    asyncio._ptb_patched = True
# =======================================================================================

logging.basicConfig(
    format='%(asctime)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.environ.get("BOT_TOKEN")
if not BOT_TOKEN:
    logger.error("❌ BOT_TOKEN 未找到！")
    exit(1)

# ====== 数据库初始化 ======
def init_db():
    conn = sqlite3.connect('accounting.db')
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER,
            user_id INTEGER,
            user_name TEXT,
            tx_type TEXT,
            amount REAL,
            rate REAL,
            fee REAL,
            note TEXT,
            target_user TEXT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS group_settings (
            chat_id INTEGER PRIMARY KEY,
            rate REAL DEFAULT 1.0,
            fee REAL DEFAULT 0.0,
            day_cut INTEGER DEFAULT 6,
            is_recording INTEGER DEFAULT 0
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS operators (
            chat_id INTEGER,
            user_id INTEGER,
            user_name TEXT,
            PRIMARY KEY (chat_id, user_id)
        )
    ''')
    conn.commit()
    conn.close()
    logger.info("✅ 数据库初始化完成")

init_db()

# ====== 数据库工具 ======
def get_db():
    return sqlite3.connect('accounting.db')

def is_operator(chat_id, user_id):
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT 1 FROM operators WHERE chat_id=? AND user_id=?", (chat_id, user_id))
    result = c.fetchone()
    conn.close()
    return result is not None

async def is_admin(chat, user_id):
    try:
        member = await chat.get_member(user_id)
        return member.status in [member.ADMINISTRATOR, member.OWNER]
    except Exception:
        return False

def get_setting(chat_id, key):
    conn = get_db()
    c = conn.cursor()
    c.execute(f"SELECT {key} FROM group_settings WHERE chat_id=?", (chat_id,))
    result = c.fetchone()
    conn.close()
    if result:
        return result[0]
    conn = get_db()
    c = conn.cursor()
    c.execute("INSERT OR IGNORE INTO group_settings (chat_id) VALUES (?)", (chat_id,))
    conn.commit()
    conn.close()
    return 1.0 if key == 'rate' else (0.0 if key == 'fee' else 6)

def set_setting(chat_id, key, value):
    conn = get_db()
    c = conn.cursor()
    c.execute("INSERT OR IGNORE INTO group_settings (chat_id) VALUES (?)", (chat_id,))
    c.execute(f"UPDATE group_settings SET {key}=? WHERE chat_id=?", (value, chat_id))
    conn.commit()
    conn.close()

def add_transaction(chat_id, user_id, user_name, tx_type, amount, rate, fee, note="", target_user=""):
    conn = get_db()
    c = conn.cursor()
    c.execute('''
        INSERT INTO transactions (chat_id, user_id, user_name, tx_type, amount, rate, fee, note, target_user)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', (chat_id, user_id, user_name, tx_type, amount, rate, fee, note, target_user))
    tx_id = c.lastrowid
    conn.commit()
    conn.close()
    return tx_id

def get_today_transactions(chat_id):
    conn = get_db()
    c = conn.cursor()
    day_cut = get_setting(chat_id, 'day_cut')
    now = datetime.now()
    if now.hour < day_cut:
        start = now - timedelta(days=1)
        start = start.replace(hour=day_cut, minute=0, second=0, microsecond=0)
    else:
        start = now.replace(hour=day_cut, minute=0, second=0, microsecond=0)
    c.execute('''
        SELECT * FROM transactions WHERE chat_id=? AND timestamp >= ? ORDER BY id ASC
    ''', (chat_id, start.strftime('%Y-%m-%d %H:%M:%S')))
    results = c.fetchall()
    conn.close()
    return results

def undo_last_tx(chat_id, tx_type):
    conn = get_db()
    c = conn.cursor()
    c.execute('''
        SELECT id FROM transactions WHERE chat_id=? AND tx_type=? ORDER BY id DESC LIMIT 1
    ''', (chat_id, tx_type))
    result = c.fetchone()
    if result:
        c.execute("DELETE FROM transactions WHERE id=?", (result[0],))
        conn.commit()
    conn.close()
    return result is not None

# ====== 记账消息解析 ======
def parse_transaction(text):
    text = text.strip()
    
    m = re.match(r'^\+(\d+(?:\.\d+)?)\s*(u|U)?$', text, re.IGNORECASE)
    if m:
        return ('in', float(m.group(1)), bool(m.group(2)), None, None, '')
    
    m = re.match(r'^\+(\d+(?:\.\d+)?)\s*(u|U)?/(\d+(?:\.\d+)?)$', text, re.IGNORECASE)
    if m:
        return ('in', float(m.group(1)), bool(m.group(2)), float(m.group(3)), None, '')
    
    m = re.match(r'^\+(\d+(?:\.\d+)?)\s*(u|U)?\*(\d+(?:\.\d+)?)$', text, re.IGNORECASE)
    if m:
        return ('in', float(m.group(1)), bool(m.group(2)), None, float(m.group(3)), '')
    
    m = re.match(r'^\+(\d+(?:\.\d+)?)\s*(u|U)?/(\d+(?:\.\d+)?)\*(\d+(?:\.\d+)?)$', text, re.IGNORECASE)
    if m:
        return ('in', float(m.group(1)), bool(m.group(2)), float(m.group(3)), float(m.group(4)), '')
    
    m = re.match(r'^([^\+\-\d][\w\u4e00-\u9fa5]+?)\+(\d+(?:\.\d+)?)\s*(u|U)?$', text, re.IGNORECASE)
    if m:
        return ('in', float(m.group(2)), bool(m.group(3)), None, None, m.group(1).strip())
    
    m = re.match(r'^下发\s*(\d+(?:\.\d+)?)\s*(r|R|u|U)?$', text, re.IGNORECASE)
    if m:
        return ('out', float(m.group(1)), bool(m.group(2) and m.group(2).lower() == 'u'), None, None, '')
    
    m = re.match(r'^下发\s*(\d+(?:\.\d+)?)\s*(r|R|u|U)?/(\d+(?:\.\d+)?)$', text, re.IGNORECASE)
    if m:
        return ('out', float(m.group(1)), bool(m.group(2) and m.group(2).lower() == 'u'), float(m.group(3)), None, '')
    
    return None

# ====== 命令 ======
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.chat.type == 'private':
        await update.message.reply_text(
            "👋 你好！这是记账机器人，请在群组中使用。\n"
            "邀请我进群并设为管理员后，即可使用全部功能。"
        )
    else:
        await update.message.reply_text(
            "👋 记账机器人已就绪！\n\n"
            "💰 核心命令：\n"
            "• `+1000` — 入款\n"
            "• `+1000u` — 入款(USDT)\n"
            "• `+1000/7` — 指定汇率\n"
            "• `下发1000` — 下发\n"
            "• `显示账单` — 查看今日账单\n"
            "• `/help` — 完整帮助"
        )

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📖 **记账机器人使用帮助**\n\n"
        "**💰 记账**\n"
        "• `+1000` — 入款1000元\n"
        "• `+1000u` — 入款1000U\n"
        "• `+1000/7` — 汇率7\n"
        "• `+1000*0.95` — 费率95%\n"
        "• `+1000/7*0.95` — 组合\n"
        "• `张三+1000` — 指定入账\n"
        "• `下发1000` — 下发1000元\n"
        "• `下发1000u/7.3` — 下发U+汇率\n\n"
        "**📊 账单**\n"
        "• `显示账单` — 今日账单\n"
        "• `删除账单` — 清除今日\n"
        "• `撤销入款` / `撤销下发`\n\n"
        "**⚙️ 设置**\n"
        "• `开始记账` / `停止记账`\n"
        "• `设置汇率7` / `设置费率3`\n"
        "• `上课` / `下课`\n"
        "• `添加操作员 @user1`\n"
        "• `配置` — 查看当前设置",
        parse_mode='Markdown'
    )

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    if not text:
        return
    
    chat = update.message.chat
    chat_id = chat.id
    user = update.message.from_user
    user_id = user.id
    user_name = user.first_name + (f" {user.last_name}" if user.last_name else "")
    
    if chat.type == 'private':
        return
    
    # === 开始/停止记账 ===
    if text in ('开始记账', '开始'):
        set_setting(chat_id, 'is_recording', 1)
        await update.message.reply_text("✅ 记账已开启！")
        return
    if text in ('停止记账', '停止'):
        set_setting(chat_id, 'is_recording', 0)
        await update.message.reply_text("⏸️ 记账已暂停。")
        return
    
    # === 设置汇率/费率 ===
    m = re.match(r'^设置汇率\s*(\d+(?:\.\d+)?)$', text)
    if m:
        set_setting(chat_id, 'rate', float(m.group(1)))
        await update.message.reply_text(f"✅ 汇率已设置为：{m.group(1)}")
        return
    m = re.match(r'^设置费率\s*(\d+(?:\.\d+)?)\s*%?$', text)
    if m:
        set_setting(chat_id, 'fee', float(m.group(1)) / 100.0)
        await update.message.reply_text(f"✅ 费率已设置为：{m.group(1)}%")
        return
    
    # === 显示账单 ===
    if text == '显示账单':
        txs = get_today_transactions(chat_id)
        if not txs:
            await update.message.reply_text("📭 今日暂无账单。")
            return
        msg = "📊 **今日账单**\n" + "─" * 30 + "\n"
        total_in = total_out = 0
        for tx in txs:
            _, _, _, uname, tx_type, amount, rate, fee, note, target, ts = tx
            sym = "+" if tx_type == "入款" else "-"
            msg += f"{sym} {tx_type} {amount}"
            if target: msg += f" → {target}"
            msg += f" | {uname}\n"
            val = amount * rate * fee
            if tx_type == "入款": total_in += val
            else: total_out += val
        msg += "─" * 30 + "\n"
        msg += f"入款：{total_in:.2f} | 下发：{total_out:.2f}\n"
        msg += f"净结余：{total_in - total_out:.2f}"
        await update.message.reply_text(msg, parse_mode='Markdown')
        return
    
    # === 删除账单 ===
    if text == '删除账单':
        conn = get_db()
        c = conn.cursor()
        day_cut = get_setting(chat_id, 'day_cut')
        now = datetime.now()
        start = (now - timedelta(days=1) if now.hour < day_cut else now).replace(hour=day_cut, minute=0, second=0, microsecond=0)
        c.execute("DELETE FROM transactions WHERE chat_id=? AND timestamp >= ?", (chat_id, start.strftime('%Y-%m-%d %H:%M:%S')))
        n = c.rowcount
        conn.commit(); conn.close()
        await update.message.reply_text(f"🗑️ 已删除 {n} 条记录。")
        return
    
    # === 撤销 ===
    if text == '撤销入款':
        if undo_last_tx(chat_id, '入款'):
            await update.message.reply_text("✅ 已撤销最后一笔入款。")
        else:
            await update.message.reply_text("⚠️ 未找到记录。")
        return
    if text == '撤销下发':
        if undo_last_tx(chat_id, '下发'):
            await update.message.reply_text("✅ 已撤销最后一笔下发。")
        else:
            await update.message.reply_text("⚠️ 未找到记录。")
        return
    
    # === 上课/下课 ===
    if text == '上课':
        try:
            from telegram import ChatPermissions
            await context.bot.set_chat_permissions(chat_id=chat_id, permissions=ChatPermissions(
                can_send_messages=True, can_send_media_messages=True, can_send_polls=True,
                can_send_other_messages=True, can_add_web_page_previews=True,
                can_invite_users=True, can_change_info=False, can_pin_messages=False
            ))
            await update.message.reply_text("🔓 已上课，全员可发言。")
        except Exception as e:
            await update.message.reply_text(f"⚠️ 请确保机器人是管理员。\n{e}")
        return
    if text == '下课':
        try:
            from telegram import ChatPermissions
            await context.bot.set_chat_permissions(chat_id=chat_id, permissions=ChatPermissions(
                can_send_messages=False, can_send_media_messages=False, can_send_polls=False,
                can_send_other_messages=False, can_add_web_page_previews=False,
                can_invite_users=False, can_change_info=False, can_pin_messages=False
            ))
            await update.message.reply_text("🔒 已下课，仅管理员可发言。")
        except Exception as e:
            await update.message.reply_text(f"⚠️ 请确保机器人是管理员。\n{e}")
        return
    
    # === 添加操作员 ===
    if text.startswith('添加操作员'):
        admin = await is_admin(chat, user_id)
        if not admin:
            await update.message.reply_text("⚠️ 仅管理员可以添加操作员。")
            return
        mentions = re.findall(r'@(\w+)', text)
        if not mentions:
            await update.message.reply_text("⚠️ 请提供用户名，如：添加操作员 @user1")
            return
        conn = get_db()
        c = conn.cursor()
        for m_name in mentions:
            c.execute("INSERT OR IGNORE INTO operators (chat_id, user_id, user_name) VALUES (?, -1, ?)",
                     (chat_id, f"@{m_name}"))
        conn.commit(); conn.close()
        await update.message.reply_text(f"✅ 已添加：{', '.join(['@'+m for m in mentions])}\n（待验证：对方需发一条消息完成绑定）")
        return
    
    # === 删除操作员 ===
    if text.startswith('删除操作员'):
        admin = await is_admin(chat, user_id)
        if not admin:
            await update.message.reply_text("⚠️ 仅管理员可以删除操作员。")
            return
        mentions = re.findall(r'@(\w+)', text)
        conn = get_db()
        c = conn.cursor()
        for m_name in mentions:
            c.execute("DELETE FROM operators WHERE chat_id=? AND user_name=?", (chat_id, f"@{m_name}"))
        conn.commit(); conn.close()
        await update.message.reply_text("✅ 已删除操作员。")
        return
    
    # === 查询操作员 ===
    if text in ('管理员', '权限人', '显示操作员'):
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT user_name FROM operators WHERE chat_id=?", (chat_id,))
        ops = c.fetchall(); conn.close()
        if ops:
            await update.message.reply_text("👥 操作员：\n" + "\n".join(f"• {o[0]}" for o in ops))
        else:
            await update.message.reply_text("暂无操作员。")
        return
    
    # === 配置查询 ===
    if text == '配置':
        rate = get_setting(chat_id, 'rate')
        fee = get_setting(chat_id, 'fee')
        day_cut = get_setting(chat_id, 'day_cut')
        is_rec = get_setting(chat_id, 'is_recording')
        await update.message.reply_text(
            f"⚙️ 配置：\n汇率={rate} | 费率={fee*100:.1f}%\n"
            f"日切={day_cut}:00 | 记账={'开启' if is_rec else '关闭'}"
        )
        return
    
    # === 记账解析 ===
    is_recording = get_setting(chat_id, 'is_recording')
    if not is_recording:
        return  # 未开启记账，不处理
    
    parsed = parse_transaction(text)
    if not parsed:
        return
    
    admin = await is_admin(chat, user_id)
    if not (is_operator(chat_id, user_id) or admin):
        await update.message.reply_text("⚠️ 无权限！只有管理员或操作员可以记账。")
        return
    
    tx_type, amount, is_u, rate, fee, target = parsed
    default_rate = get_setting(chat_id, 'rate')
    default_fee = get_setting(chat_id, 'fee')
    
    final_rate = rate if rate else default_rate
    final_fee = fee if fee else default_fee
    note = "USDT" if is_u else ""
    
    tx_id = add_transaction(chat_id, user_id, user_name,
                           '入款' if tx_type == 'in' else '下发',
                           amount, final_rate, final_fee, note, target or "")
    
    actual = amount * final_rate * final_fee
    emoji = "📥" if tx_type == 'in' else "📤"
    tname = "入款" if tx_type == 'in' else "下发"
    
    msg = f"{emoji} {tname}记录成功！\n金额：{amount}{'U' if is_u else '元'}\n"
    msg += f"汇率：{final_rate} | 费率：{final_fee*100:.1f}%\n"
    if target: msg += f"指定：{target}\n"
    if actual != amount: msg += f"折合：{actual:.2f}元\n"
    msg += f"编号：#{tx_id}"
    
    await update.message.reply_text(msg)

async def bind_operator(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat.id
    user_id = update.message.from_user.id
    uname = f"@{update.message.from_user.username}" if update.message.from_user.username else update.message.from_user.first_name
    
    conn = get_db()
    c = conn.cursor()
    pattern = f"@{update.message.from_user.username}%" if update.message.from_user.username else f"%{uname}%"
    c.execute("SELECT 1 FROM operators WHERE chat_id=? AND user_id=-1 AND user_name LIKE ?", (chat_id, pattern))
    if c.fetchone():
        c.execute("UPDATE operators SET user_id=? WHERE chat_id=? AND user_id=-1 AND user_name LIKE ?",
                 (user_id, chat_id, pattern))
        conn.commit()
        await update.message.reply_text(f"✅ {uname} 已验证为操作员！")
    conn.close()

def main():
    logger.info("🚀 启动 riyuebot 记账机器人...")
    app = Application.builder().token(BOT_TOKEN).build()
    
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, bind_operator))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    
    logger.info("✅ 机器人启动成功！")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == '__main__':
    main()