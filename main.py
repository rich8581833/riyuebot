import os
import logging
import sqlite3
import re
from datetime import datetime, timedelta
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes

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
    # 账单表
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
    # 群组设置表
    c.execute('''
        CREATE TABLE IF NOT EXISTS group_settings (
            chat_id INTEGER PRIMARY KEY,
            rate REAL DEFAULT 1.0,
            fee REAL DEFAULT 0.0,
            day_cut INTEGER DEFAULT 6,
            is_recording INTEGER DEFAULT 0
        )
    ''')
    # 操作员表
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

# ====== 数据库工具函数 ======
def get_db():
    return sqlite3.connect('accounting.db')

def is_operator(chat_id, user_id):
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT 1 FROM operators WHERE chat_id=? AND user_id=?", (chat_id, user_id))
    result = c.fetchone()
    conn.close()
    return result is not None

def is_admin(update: Update):
    return update.message.from_user.is_chat_admin if update.message.chat.type != 'private' else True

def get_setting(chat_id, key):
    conn = get_db()
    c = conn.cursor()
    c.execute(f"SELECT {key} FROM group_settings WHERE chat_id=?", (chat_id,))
    result = c.fetchone()
    conn.close()
    if result:
        return result[0]
    # 插入默认值
    conn = get_db()
    c = conn.cursor()
    c.execute("INSERT INTO group_settings (chat_id) VALUES (?)", (chat_id,))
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
    """
    解析记账消息，返回 (tx_type, amount, rate, fee, note, target_user)
    tx_type: 'in'(入款) 或 'out'(下发)
    """
    text = text.strip()
    
    # 模式1: +1000 或 +1000u
    m = re.match(r'^\+(\d+(?:\.\d+)?)\s*(u|U)?$', text, re.IGNORECASE)
    if m:
        amount = float(m.group(1))
        is_u = bool(m.group(2))
        return ('in', amount, is_u, None, '')
    
    # 模式2: +1000/7 (单独汇率)
    m = re.match(r'^\+(\d+(?:\.\d+)?)\s*(u|U)?/(\d+(?:\.\d+)?)$', text, re.IGNORECASE)
    if m:
        amount = float(m.group(1))
        is_u = bool(m.group(2))
        rate = float(m.group(3))
        return ('in', amount, is_u, rate, '')
    
    # 模式3: +1000*0.95 (单独费率)
    m = re.match(r'^\+(\d+(?:\.\d+)?)\s*(u|U)?\*(\d+(?:\.\d+)?)$', text, re.IGNORECASE)
    if m:
        amount = float(m.group(1))
        is_u = bool(m.group(2))
        fee = float(m.group(3))
        return ('in', amount, is_u, None, '', fee)
    
    # 模式4: +1000/7*0.95 (组合)
    m = re.match(r'^\+(\d+(?:\.\d+)?)\s*(u|U)?/(\d+(?:\.\d+)?)\*(\d+(?:\.\d+)?)$', text, re.IGNORECASE)
    if m:
        amount = float(m.group(1))
        is_u = bool(m.group(2))
        rate = float(m.group(3))
        fee = float(m.group(4))
        return ('in', amount, is_u, rate, '', fee)
    
    # 模式5: 张三+1000 (指定入账)
    m = re.match(r'^([^\+\-\d][\w\W]*?)\+(\d+(?:\.\d+)?)\s*(u|U)?$', text, re.IGNORECASE)
    if m:
        target = m.group(1).strip()
        amount = float(m.group(2))
        is_u = bool(m.group(3))
        return ('in', amount, is_u, None, '', None, target)
    
    # 模式6: 下发1000 或 下发1000r 或 下发1000u
    m = re.match(r'^下发\s*(\d+(?:\.\d+)?)\s*(r|R|u|U)?$', text, re.IGNORECASE)
    if m:
        amount = float(m.group(1))
        currency = m.group(2)
        is_u = currency and currency.lower() == 'u'
        return ('out', amount, is_u, None, '', None)
    
    # 模式7: 下发1000/7.3
    m = re.match(r'^下发\s*(\d+(?:\.\d+)?)\s*(r|R|u|U)?/(\d+(?:\.\d+)?)$', text, re.IGNORECASE)
    if m:
        amount = float(m.group(1))
        currency = m.group(2)
        is_u = currency and currency.lower() == 'u'
        rate = float(m.group(3))
        return ('out', amount, is_u, rate, '', None)
    
    return None

# ====== 命令处理 ======
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.message.from_user
    chat_type = update.message.chat.type
    
    if chat_type == 'private':
        await update.message.reply_text(
            f"👋 你好 {user.first_name}！\n\n"
            "这是一个记账机器人，请在群组中使用。\n"
            "邀请我进群并设置为管理员后，即可使用全部功能。"
        )
    else:
        await update.message.reply_text(
            "👋 记账机器人已就绪！\n\n"
            "💡 核心命令：\n"
            "📥 入款：`+1000` 或 `+1000u` 或 `+1000/7`\n"
            "📤 下发：`下发1000` 或 `下发1000u`\n"
            "📊 显示账单：`显示账单`\n"
            "⚙️ 设置汇率：`设置汇率7`\n"
            "⚙️ 设置费率：`设置费率3`\n\n"
            "管理员请使用 /help 查看完整帮助。"
        )

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    help_text = (
        "📖 **记账机器人使用帮助**\n\n"
        "**💰 记账命令**\n"
        "• `+1000` — 入款1000元\n"
        "• `+1000u` — 入款1000U\n"
        "• `+1000/7` — 入款1000，汇率7\n"
        "• `+1000*0.95` — 入款1000，费率95%\n"
        "• `+1000/7*0.95` — 组合\n"
        "• `张三+1000` — 指定张三入账\n"
        "• `下发1000` — 下发1000元\n"
        "• `下发1000u` — 下发1000U\n\n"
        "**📊 账单命令**\n"
        "• `显示账单` — 查看今日账单\n"
        "• `删除账单` — 清除今日账单\n"
        "• `撤销入款` — 撤销最后一笔入款\n"
        "• `撤销下发` — 撤销最后一笔下发\n\n"
        "**⚙️ 设置命令**\n"
        "• `设置汇率X` — 设置全局汇率\n"
        "• `设置费率X` — 设置全局费率(X%)\n"
        "• `开始记账` — 激活记账\n"
        "• `停止记账` — 暂停记账\n"
        "• `上课` — 全员开放发言\n"
        "• `下课` — 仅管理可发言\n\n"
        "**👥 操作员命令**\n"
        "• `添加操作员 @user1 @user2`\n"
        "• `删除操作员 @user1`"
    )
    await update.message.reply_text(help_text, parse_mode='Markdown')

async def record_transaction(update: Update, text: str):
    chat = update.message.chat
    chat_id = chat.id
    user = update.message.from_user
    user_id = user.id
    user_name = user.first_name + (f" {user.last_name}" if user.last_name else "")
    
    # 检查是否在群组中
    if chat.type == 'private':
        await update.message.reply_text("记账功能仅限群组使用！")
        return
    
    # 检查是否开启了记账
    is_recording = get_setting(chat_id, 'is_recording')
    if not is_recording:
        await update.message.reply_text("⚠️ 尚未开启记账！请先发送 `开始记账` 激活。", parse_mode='Markdown')
        return
    
    # 检查权限：只有管理员或操作员可以记账
    if not (is_operator(chat_id, user_id) or is_admin(update)):
        await update.message.reply_text("⚠️ 无权限！只有管理员或操作员可以记账。")
        return
    
    # 解析消息
    parsed = parse_transaction(text)
    if not parsed:
        return  # 不是记账消息，跳过
    
    # 获取群组默认设置
    default_rate = get_setting(chat_id, 'rate')
    default_fee = get_setting(chat_id, 'fee')
    
    tx_type = parsed[0]
    amount = parsed[1]
    is_u = parsed[2]
    
    # 根据解析结果获取 rate, fee, target
    if len(parsed) == 5:
        rate, fee, note, target_user = parsed[3] or default_rate, parsed[4] or default_fee, '', ''
    elif len(parsed) == 6:
        rate, fee, note = parsed[3] or default_rate, parsed[4] or default_fee, ''
        target_user = parsed[5] if len(parsed) > 5 else ''
    else:
        rate = default_rate
        fee = default_fee
        target_user = parsed[5] if len(parsed) > 5 else ''
        note = ''
    
    # 处理 U 币标记
    note = "USDT" if is_u else ""
    
    # 存入数据库
    tx_id = add_transaction(
        chat_id, user_id, user_name,
        '入款' if tx_type == 'in' else '下发',
        amount, rate, fee, note, target_user
    )
    
    # 计算实际金额
    actual = amount * rate * fee
    
    # 回复确认
    type_emoji = "📥" if tx_type == 'in' else "📤"
    type_name = "入款" if tx_type == 'in' else "下发"
    
    msg = f"{type_emoji} {type_name}记录成功！\n"
    msg += f"金额：{amount}{'U' if is_u else '元'}\n"
    msg += f"汇率：{rate} | 费率：{fee*100:.1f}%\n"
    
    if target_user:
        msg += f"指定入账：{target_user}\n"
    if actual != amount:
        msg += f"实际折合：{actual:.2f} 元\n"
    msg += f"编号：#{tx_id}"
    
    await update.message.reply_text(msg)

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    if not text:
        return
    
    chat_id = update.message.chat.id
    user_id = update.message.from_user.id
    
    # === 开始/停止记账 ===
    if text == '开始记账' or text == '开始':
        set_setting(chat_id, 'is_recording', 1)
        await update.message.reply_text("✅ 记账已开启！现在开始记录所有账目。")
        return
    
    if text == '停止记账' or text == '停止':
        set_setting(chat_id, 'is_recording', 0)
        await update.message.reply_text("⏸️ 记账已暂停。")
        return
    
    # === 设置汇率 ===
    m = re.match(r'^设置汇率\s*(\d+(?:\.\d+)?)$', text)
    if m:
        rate = float(m.group(1))
        set_setting(chat_id, 'rate', rate)
        await update.message.reply_text(f"✅ 汇率已设置为：{rate}")
        return
    
    # === 设置费率 ===
    m = re.match(r'^设置费率\s*(\d+(?:\.\d+)?)\s*%?$', text)
    if m:
        fee = float(m.group(1)) / 100.0
        set_setting(chat_id, 'fee', fee)
        await update.message.reply_text(f"✅ 费率已设置为：{m.group(1)}%")
        return
    
    # === 显示账单 ===
    if text == '显示账单':
        txs = get_today_transactions(chat_id)
        if not txs:
            await update.message.reply_text("📭 今日暂无账单记录。")
            return
        
        msg = "📊 **今日账单**\n"
        msg += "─" * 30 + "\n"
        
        total_in = 0
        total_out = 0
        
        for tx in txs:
            tx_id, _, _, user_name, tx_type, amount, rate, fee, note, target_user, ts = tx
            symbol = "+" if tx_type == "入款" else "-"
            msg += f"{symbol} {tx_type} {amount} | @{user_name}"
            if target_user:
                msg += f" → {target_user}"
            msg += "\n"
            
            if tx_type == "入款":
                total_in += amount * rate * fee
            else:
                total_out += amount * rate * fee
        
        msg += "─" * 30 + "\n"
        msg += f"总计入款：{total_in:.2f} 元\n"
        msg += f"总计下发：{total_out:.2f} 元\n"
        msg += f"净结余：{total_in - total_out:.2f} 元"
        
        await update.message.reply_text(msg, parse_mode='Markdown')
        return
    
    # === 删除账单 ===
    if text == '删除账单':
        conn = get_db()
        c = conn.cursor()
        day_cut = get_setting(chat_id, 'day_cut')
        now = datetime.now()
        if now.hour < day_cut:
            start = now - timedelta(days=1)
            start = start.replace(hour=day_cut, minute=0, second=0, microsecond=0)
        else:
            start = now.replace(hour=day_cut, minute=0, second=0, microsecond=0)
        c.execute("DELETE FROM transactions WHERE chat_id=? AND timestamp >= ?", (chat_id, start.strftime('%Y-%m-%d %H:%M:%S')))
        count = c.rowcount
        conn.commit()
        conn.close()
        await update.message.reply_text(f"🗑️ 已删除 {count} 条今日账单记录。")
        return
    
    # === 撤销入款 ===
    if text == '撤销入款':
        if undo_last_tx(chat_id, '入款'):
            await update.message.reply_text("✅ 已撤销最后一笔入款。")
        else:
            await update.message.reply_text("⚠️ 未找到入款记录。")
        return
    
    # === 撤销下发 ===
    if text == '撤销下发':
        if undo_last_tx(chat_id, '下发'):
            await update.message.reply_text("✅ 已撤销最后一笔下发。")
        else:
            await update.message.reply_text("⚠️ 未找到下发记录。")
        return
    
    # === 上课（开放全员发言）===
    if text == '上课':
        await update.message.chat.unpin_all_messages()  # 测试权限
        try:
            await context.bot.set_chat_permissions(
                chat_id=chat_id,
                permissions=update.message.chat.permissions.__dict__ if update.message.chat.permissions else {}
            )
            # 开放所有权限
            from telegram import ChatPermissions
            await context.bot.set_chat_permissions(
                chat_id=chat_id,
                permissions=ChatPermissions(
                    can_send_messages=True,
                    can_send_media_messages=True,
                    can_send_polls=True,
                    can_send_other_messages=True,
                    can_add_web_page_previews=True,
                    can_change_info=False,
                    can_invite_users=True,
                    can_pin_messages=False
                )
            )
            await update.message.reply_text("🔓 已上课，全员可发言。")
        except Exception as e:
            await update.message.reply_text(f"⚠️ 操作失败，请确保机器人是管理员。\n错误：{e}")
        return
    
    # === 下课（禁言全员）===
    if text == '下课':
        try:
            from telegram import ChatPermissions
            await context.bot.set_chat_permissions(
                chat_id=chat_id,
                permissions=ChatPermissions(
                    can_send_messages=False,
                    can_send_media_messages=False,
                    can_send_polls=False,
                    can_send_other_messages=False,
                    can_add_web_page_previews=False,
                    can_change_info=False,
                    can_invite_users=False,
                    can_pin_messages=False
                )
            )
            await update.message.reply_text("🔒 已下课，仅管理员可发言。")
        except Exception as e:
            await update.message.reply_text(f"⚠️ 操作失败，请确保机器人是管理员。\n错误：{e}")
        return
    
    # === 添加操作员 ===
    if text.startswith('添加操作员'):
        if not is_admin(update):
            await update.message.reply_text("⚠️ 仅管理员可以添加操作员。")
            return
        
        # 提取 @用户名
        mentions = re.findall(r'@(\w+)', text)
        added = []
        for mention in mentions:
            # 根据 username 查找用户（这里简化处理，实际需要API调用）
            # 先存一个标记，等用户发消息时再绑定
            c = get_db().cursor()
            # 简单方式：记录 username
            conn = get_db()
            c = conn.cursor()
            c.execute("INSERT OR IGNORE INTO operators (chat_id, user_id, user_name) VALUES (?, ?, ?)",
                     (chat_id, -1, f"@{mention}"))
            conn.commit()
            conn.close()
            added.append(f"@{mention}")
        
        if added:
            await update.message.reply_text(f"✅ 已添加操作员：{', '.join(added)}\n（待验证：被添加者需发送一条消息完成绑定）")
        else:
            await update.message.reply_text("⚠️ 请提供有效的用户名，如：添加操作员 @user1")
        return
    
    # === 删除操作员 ===
    if text.startswith('删除操作员'):
        if not is_admin(update):
            await update.message.reply_text("⚠️ 仅管理员可以删除操作员。")
            return
        
        mentions = re.findall(r'@(\w+)', text)
        conn = get_db()
        c = conn.cursor()
        for mention in mentions:
            c.execute("DELETE FROM operators WHERE chat_id=? AND user_name=?", (chat_id, f"@{mention}"))
        conn.commit()
        conn.close()
        await update.message.reply_text(f"✅ 已删除操作员。")
        return
    
    # === 管理员查询 ===
    if text == '管理员' or text == '权限人' or text == '显示操作员':
        conn = get_db()
        c = conn.cursor()
        c.execute("SELECT user_name FROM operators WHERE chat_id=?", (chat_id,))
        ops = c.fetchall()
        conn.close()
        
        if ops:
            msg = "👥 当前操作员：\n" + "\n".join([f"• {op[0]}" for op in ops])
            await update.message.reply_text(msg)
        else:
            await update.message.reply_text("暂无操作员。")
        return
    
    # === 配置查询 ===
    if text == '配置':
        rate = get_setting(chat_id, 'rate')
        fee = get_setting(chat_id, 'fee')
        day_cut = get_setting(chat_id, 'day_cut')
        is_rec = get_setting(chat_id, 'is_recording')
        
        msg = "⚙️ 当前群组配置：\n"
        msg += f"汇率：{rate}\n"
        msg += f"费率：{fee*100:.1f}%\n"
        msg += f"日切时间：{day_cut}:00\n"
        msg += f"记账状态：{'开启' if is_rec else '关闭'}"
        await update.message.reply_text(msg)
        return
    
    # === 尝试解析为记账消息 ===
    await record_transaction(update, text)

# ====== 处理用户消息（绑定操作员）=====
async def bind_operator(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat.id
    user_id = update.message.from_user.id
    user_name = f"@{update.message.from_user.username}" if update.message.from_user.username else update.message.from_user.first_name
    
    conn = get_db()
    c = conn.cursor()
    # 检查是否有待绑定的操作员记录
    c.execute("SELECT 1 FROM operators WHERE chat_id=? AND user_id=-1 AND user_name LIKE ?", 
              (chat_id, f"@{update.message.from_user.username}%" if update.message.from_user.username else f"%{user_name}%"))
    if c.fetchone():
        c.execute("UPDATE operators SET user_id=? WHERE chat_id=? AND user_id=-1 AND user_name LIKE ?",
                 (user_id, chat_id, f"@{update.message.from_user.username}%" if update.message.from_user.username else f"%{user_name}%"))
        conn.commit()
        await update.message.reply_text(f"✅ @{update.message.from_user.username or update.message.from_user.first_name} 已验证为操作员！")
    conn.close()

def main():
    logger.info("🚀 启动 riyuebot 记账机器人...")
    
    app = Application.builder().token(BOT_TOKEN).build()
    
    # 命令处理
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    
    # 消息处理（先处理操作员绑定，再处理记账）
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, bind_operator))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    
    logger.info("✅ 机器人启动成功！")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == '__main__':
    main()