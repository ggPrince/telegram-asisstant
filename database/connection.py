import os
import aiosqlite
import config

DB_PATH = os.path.join(config.DATA_DIR, "assistant.db")


async def get_db():
    """Asinxron SQLite ma'lumotlar bazasiga ulanish."""
    db = await aiosqlite.connect(DB_PATH)
    db.row_factory = aiosqlite.Row
    return db