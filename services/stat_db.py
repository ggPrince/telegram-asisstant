import os
import sqlite3
import logging
from datetime import datetime

logger = logging.getLogger("StatDB")

DB_DIR = os.path.expanduser("~/mybot/data")
DB_PATH = os.path.join(DB_DIR, "activity.db")

def get_connection():
    os.makedirs(DB_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=20.0)
    conn.row_factory = sqlite3.Row
    return conn

def init_stat_db():
    """Jadvallarni yaratish."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS message_activity (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                sender_id INTEGER NOT NULL,
                chat_name TEXT,
                is_outgoing INTEGER NOT NULL,
                timestamp INTEGER NOT NULL,
                UNIQUE(chat_id, message_id)
            );
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_activity_time 
            ON message_activity(timestamp, chat_id, is_outgoing);
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS online_heartbeats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp INTEGER NOT NULL
            );
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_heartbeats_time 
            ON online_heartbeats(timestamp);
        """)
        conn.commit()
    logger.info("Statistika ma'lumotlar bazasi tayyor.")

def record_message(message_id: int, chat_id: int, sender_id: int, chat_name: str, is_outgoing: bool, timestamp: int):
    """Bitta xabar statistikasini bazaga qo'shish."""
    try:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT OR IGNORE INTO message_activity 
                (message_id, chat_id, sender_id, chat_name, is_outgoing, timestamp)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (message_id, chat_id, sender_id, chat_name, 1 if is_outgoing else 0, timestamp))
            
            # Har qanday xabar faolligi online vaqtini ham yangilaydi
            cursor.execute("INSERT INTO online_heartbeats (timestamp) VALUES (?)", (timestamp,))
            conn.commit()
    except Exception as e:
        logger.error(f"Xabarni qayd qilishda xatolik: {e}")

def record_heartbeat(timestamp: int):
    """User Client ishlab turganini tasdiqlovchi heartbeat yozish."""
    try:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("INSERT INTO online_heartbeats (timestamp) VALUES (?)", (timestamp,))
            conn.commit()
    except Exception as e:
        logger.error(f"Heartbeat yozishda xatolik: {e}")

def get_today_messages(start_ts: int, end_ts: int):
    """Bugungi kun oralig'idagi barcha shaxsiy xabarlarni olish."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT message_id, chat_id, sender_id, chat_name, is_outgoing, timestamp
            FROM message_activity
            WHERE timestamp >= ? AND timestamp <= ?
            ORDER BY timestamp ASC
        """, (start_ts, end_ts))
        return [dict(row) for row in cursor.fetchall()]

def get_today_heartbeats(start_ts: int, end_ts: int):
    """Bugungi kun faollik vaqt belgilarini olish."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT timestamp FROM online_heartbeats
            WHERE timestamp >= ? AND timestamp <= ?
            ORDER BY timestamp ASC
        """, (start_ts, end_ts))
        return [row["timestamp"] for row in cursor.fetchall()]
