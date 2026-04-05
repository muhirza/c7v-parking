# parking_bot.py
import os
import logging
import asyncio
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import aiosqlite
from typing import Optional

from telegram import (
    Update,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

DB_PATH = "parking.db"
JAKARTA = ZoneInfo("Asia/Jakarta")
BOT_TOKEN = os.getenv("TELEGRAM_TOKEN")

# -------------------------
# DATABASE HELPERS
# -------------------------
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            CREATE TABLE IF NOT EXISTS parking (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username TEXT,
                location TEXT,
                ts_utc TEXT
            )
            """
        )
        await db.commit()


async def insert_parking(user_id: int, username: str, location: str):
    ts = datetime.now(timezone.utc).isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO parking (user_id, username, location, ts_utc) VALUES (?, ?, ?, ?)",
            (user_id, username, location, ts),
        )
        await db.commit()


async def get_latest_by_user(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT location, ts_utc FROM parking WHERE user_id = ? ORDER BY ts_utc DESC LIMIT 1",
            (user_id,),
        )
        row = await cur.fetchone()
        await cur.close()
    return row  # None or (location, ts)


async def get_global_latest():
    """Return latest parking record overall (location, ts, username, user_id) or None"""
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT location, ts_utc, username, user_id FROM parking ORDER BY ts_utc DESC LIMIT 1"
        )
        row = await cur.fetchone()
        await cur.close()
    return row  # None or (location, ts_utc, username, user_id)


async def get_history(user_id: int, limit=10):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT location, ts_utc FROM parking WHERE user_id = ? ORDER BY ts_utc DESC LIMIT ?",
            (user_id, limit),
        )
        rows = await cur.fetchall()
        await cur.close()
    return rows


# -------------------------
# Keyboards (dynamic)
# -------------------------
def main_menu_kb(username: Optional[str]):
    """
    Build main menu keyboard:
    - Parkir
    - Refresh
    - History (only for username == 'muhirza')
    """
    buttons = [
        [InlineKeyboardButton("🅿 Parkir", callback_data="menu|park")],
        [InlineKeyboardButton("🔄 Refresh", callback_data="menu|refresh")],
    ]

    if username and username.lower() == "muhirza":
        buttons.append([InlineKeyboardButton("📜 History", callback_data="menu|history")])

    return InlineKeyboardMarkup(buttons)


def back_to_menu_kb(username: Optional[str]):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⬅️ Kembali ke Menu Utama", callback_data="menu|main")]
    ])


# -------------------------
# Helper: format latest texts
# -------------------------
async def build_global_latest_text():
    row = await get_global_latest()
    if not row:
        return "📍 Lokasi terakhir (global): (belum ada data)."
    location, ts, username, user_id = row
    try:
        dt = datetime.fromisoformat(ts).astimezone(JAKARTA)
        ts_str = dt.strftime("%Y-%m-%d %H:%M:%S (%Z)")
    except Exception:
        ts_str = ts
    who = username or f"user_{user_id}"
    return f"📍 Lokasi terakhir (global): {location}\n👤 {who}\n⏰ {ts_str}"


# -------------------------
# /start -> show latest global + actions
# -------------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    username = user.username if user else None

    text = await build_global_latest_text()
    keyboard = main_menu_kb(username)
    await update.message.reply_text(text, reply_markup=keyboard)


# -------------------------
# Menu callback (main menu routing)
# -------------------------
async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    parts = query.data.split("|", 1)
    if len(parts) != 2:
        await query.answer("Format callback invalid", show_alert=True)
        return
    action = parts[1]

    # Return to main menu -> show latest global + actions
    if action == "main" or action == "refresh":
        user = query.from_user
        username = user.username if user else None
        text = await build_global_latest_text()
        # if action == "refresh" we explicitly show "Refreshed" prefix (optional)
        if action == "refresh":
            text = "🔄 Refresh berhasil\n\n" + text
        return await query.message.reply_text(text, reply_markup=main_menu_kb(username))

    # Menu Parkir -> show location choices
    if action == "park":
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("Lobby", callback_data="park|Lobby")],
            [InlineKeyboardButton("Lobby Jauh", callback_data="park|Lobby Jauh")],
            [InlineKeyboardButton("B1", callback_data="park|B1")],
            [InlineKeyboardButton("B2", callback_data="park|B2")],
        ])
        return await query.message.reply_text("Pilih lokasi parkir:", reply_markup=kb)

    # History -> restricted access (menu hides it for others, but check again)
    if action == "history":
        user = query.from_user
        username = user.username if user else None
        # restrict history access to a specific user id (safer than username)
        if not user or user.id != 1191669231:
            return await query.message.reply_text(
                "Maaf, akses riwayat hanya untuk user tertentu.",
                reply_markup=back_to_menu_kb(username),
            )
        # show history
        return await show_history(query, context)


# -------------------------
# Park callback -> store and confirm + back to menu
# -------------------------
async def park_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    parts = query.data.split("|", 1)
    if len(parts) != 2:
        await query.answer("Format callback invalid", show_alert=True)
        return
    location = parts[1]

    user = query.from_user
    user_id = user.id if user else None
    username = user.username or user.full_name or ""

    # save to DB (we still store user_id) with error handling
    try:
        await insert_parking(user_id, username, location)
    except Exception:
        logger.exception("Failed to insert parking record")
        await query.message.reply_text("Terjadi error saat menyimpan lokasi. Coba lagi nanti.", reply_markup=back_to_menu_kb(username))
        return

    text = f"Lokasi parkir berhasil disimpan:\n\n🅿 {location}"
    # show back to menu (refresh will fetch global latest)
    await query.message.reply_text(text, reply_markup=back_to_menu_kb(username))


# -------------------------
# Show history (only for allowed user)
# -------------------------
async def show_history(query, context):
    user = query.from_user
    user_id = user.id if user else None
    username = (user.username or "") if user else ""
    rows = await get_history(user_id)
    if not rows:
        text = "Belum ada riwayat parkir."
    else:
        lines = []
        for i, (loc, ts) in enumerate(rows):
            try:
                dt = datetime.fromisoformat(ts).astimezone(JAKARTA)
                ts_str = dt.strftime("%Y-%m-%d %H:%M")
            except Exception:
                ts_str = ts
            lines.append(f"{i+1}. {loc} — {ts_str}")
        text = "📜 Riwayat Parkir:\n\n" + "\n".join(lines)

    await query.message.reply_text(text, reply_markup=back_to_menu_kb(username))


# -------------------------
# MAIN
# -------------------------
def main():
    # ensure DB exists before starting bot
    asyncio.run(init_db())

    app = ApplicationBuilder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(menu_callback, pattern="^menu\\|"))
    app.add_handler(CallbackQueryHandler(park_callback, pattern="^park\\|"))

    logger.info("Bot starting...")
    app.run_polling()


if __name__ == "__main__":
    main()
