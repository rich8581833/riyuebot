import os
import logging
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

# 设置日志
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# 从环境变量读取 Token
BOT_TOKEN = os.environ.get("BOT_TOKEN")

if not BOT_TOKEN:
    logger.error("❌ BOT_TOKEN 未设置！")
    exit(1)

# ====== 命令处理器 ======

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 你好！我是 AccountBot。\n\n"
        "可用命令：\n"
        "/query - 查询账号信息\n"
        "/help - 查看帮助"
    )

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📋 可用命令：\n\n"
        "/start - 开始使用\n"
        "/query - 查询账号信息\n"
        "/help - 查看帮助"
    )

async def query(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args
    if not args:
        await update.message.reply_text("请输入查询参数，例如：\n/query 12345")
        return
    
    query_text = " ".join(args)
    # TODO: 在这里添加你的查询逻辑
    await update.message.reply_text(f"🔍 正在查询：{query_text}...\n\n（功能开发中）")

# ====== 主函数 ======

def main():
    logger.info("🚀 正在启动 AccountBot...")
    
    # 创建应用
    application = Application.builder().token(BOT_TOKEN).build()
    
    # 注册命令
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("query", query))
    
    logger.info("✅ Bot 启动成功，正在监听消息...")
    
    # 启动 polling
    application.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == '__main__':
    main()