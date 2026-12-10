import logging
from database.connection import get_db

logger = logging.getLogger("AIMemory")

CREATE_MEMORY_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS ai_memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
"""


async def init_memory_db():
    try:
        db = await get_db()
        await db.execute(CREATE_MEMORY_TABLE_SQL)
        await db.commit()
        await db.close()
    except Exception as e:
        logger.error(f"AI Memory DB init xatosi: {e}")


async def save_memory(user_id: int, role: str, content: str):
    if not content or not content.strip():
        return
    try:
        db = await get_db()
        await db.execute(
            "INSERT INTO ai_memory (user_id, role, content) VALUES (?, ?, ?)",
            (user_id, role, content.strip()),
        )
        await db.commit()
        await db.close()
    except Exception as e:
        logger.error(f"save_memory xatosi: {e}")


async def get_recent_memory(user_id: int, limit: int = 6):
    try:
        db = await get_db()
        async with db.execute(
            "SELECT role, content FROM ai_memory WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ) as cursor:
            rows = await cursor.fetchall()
        await db.close()

        # Teskari tartibda, ya'ni xronologik (eski -> yangi)
        history = []
        for r in reversed(rows):
            history.append({"role": r["role"], "content": r["content"]})
        return history
    except Exception as e:
        logger.error(f"get_recent_memory xatosi: {e}")
        return []


async def clear_memory(user_id: int):
    try:
        db = await get_db()
        await db.execute("DELETE FROM ai_memory WHERE user_id = ?", (user_id,))
        await db.commit()
        await db.close()
        return True
    except Exception as e:
        logger.error(f"clear_memory xatosi: {e}")
        return False
