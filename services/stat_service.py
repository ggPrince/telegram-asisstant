import os
import json
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from collections import defaultdict
from services.key_manager import key_pool
from services import stat_db

logger = logging.getLogger("StatService")

def get_period_bounds(period: str = "today"):
    """Berilgan davr bo'yicha boshlanish va tugash vaqtini aniqlash."""
    tz_name = os.getenv("TIMEZONE", "Asia/Tashkent")
    tz = ZoneInfo(tz_name)
    now_local = datetime.now(tz)
    
    period = (period or "today").lower().strip()
    
    if period == "yesterday":
        target = now_local - timedelta(days=1)
        start = target.replace(hour=0, minute=0, second=0, microsecond=0)
        end = target.replace(hour=23, minute=59, second=59, microsecond=999999)
        title = "KECHAGI TELEGRAM STATISTIKA"
        date_label = start.strftime("%d.%m.%Y")
    elif period == "week":
        start_target = now_local - timedelta(days=6)
        start = start_target.replace(hour=0, minute=0, second=0, microsecond=0)
        end = now_local.replace(hour=23, minute=59, second=59, microsecond=999999)
        title = "HAFTALIK TELEGRAM STATISTIKA (7 KUN)"
        date_label = f"{start.strftime('%d.%m')} – {now_local.strftime('%d.%m.%Y')}"
    else:  # today
        start = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
        end = now_local.replace(hour=23, minute=59, second=59, microsecond=999999)
        title = "BUGUNGI TELEGRAM STATISTIKA"
        date_label = now_local.strftime("%d.%m.%Y")
        
    return int(start.timestamp()), int(end.timestamp()), tz, now_local, title, date_label

def get_local_day_bounds():
    """Eski modullar bilan muvofiqlik uchun."""
    start_ts, end_ts, tz, now_local, _, _ = get_period_bounds("today")
    return start_ts, end_ts, tz, now_local

def calculate_online_time(heartbeats, max_gap_seconds=300):
    """5 daqiqalik intervallar darchasi bo'yicha online vaqtni yig'ish."""
    if not heartbeats:
        return 0
    
    sorted_hb = sorted(list(set(heartbeats)))
    total_seconds = 0
    session_start = sorted_hb[0]
    last_point = sorted_hb[0]

    for pt in sorted_hb[1:]:
        if pt - last_point <= max_gap_seconds:
            last_point = pt
        else:
            total_seconds += max(60, last_point - session_start)
            session_start = pt
            last_point = pt
            
    total_seconds += max(60, last_point - session_start)
    return total_seconds

def calculate_avg_response_time(messages):
    """Javob berish tezligini hisoblash."""
    chat_groups = defaultdict(list)
    for m in messages:
        chat_groups[m["chat_id"]].append(m)

    response_deltas = []
    for chat_id, msgs in chat_groups.items():
        waiting_for_reply = False
        incoming_time = 0
        for m in msgs:
            if not m["is_outgoing"]:
                if not waiting_for_reply:
                    waiting_for_reply = True
                    incoming_time = m["timestamp"]
            else:
                if waiting_for_reply:
                    delta = m["timestamp"] - incoming_time
                    if 0 < delta <= 43200:
                        response_deltas.append(delta)
                    waiting_for_reply = False

    if not response_deltas:
        return None
    
    avg_sec = sum(response_deltas) / len(response_deltas)
    return round(avg_sec / 60)

async def generate_gemini_analysis(stats_summary: dict, title: str) -> str:
    import aiohttp
    gemini_key = key_pool.get_key()
    if not gemini_key:
        return "Gemini API kaliti yo\'qligi sababli AI xulosasi tuzilmadi."

    prompt = (
        f"Foydalanuvchining Telegram shaxsiy chatlari bo\'yicha hisob-kitob natijasi ({title}):\n"
        f"{json.dumps(stats_summary, ensure_ascii=False)}\n\n"
        "Ushbu raqamlarga asoslanib do\'stona, aniq va lo\'nda (2-3 ta gapdan iborat) "
        "tahliliy xulosa yozib bering. Yangi raqamlar to\'qimang."
    )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}]
    }

    models_list = ["gemini-3.6-flash", "gemini-flash-latest"]
    async with aiohttp.ClientSession() as session:
        for model_name in models_list:
            endpoint = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model_name}:generateContent?key={gemini_key}"
            )
            try:
                async with session.post(endpoint, json=payload, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        try:
                            return data["candidates"][0]["content"]["parts"][0]["text"].strip()
                        except (KeyError, IndexError):
                            return "Ushbu davrda muloqot muvozanatli tarzda olib borilgan."
                    elif resp.status == 429:
                        key_pool.report_rate_limit(gemini_key)
                        gemini_key = key_pool.get_key()
                        continue
                    elif resp.status == 404:
                        continue
                    else:
                        logger.warning(f"Gemini API xatosi ({resp.status})")
                        continue
            except Exception as e:
                logger.error(f"Gemini tahlilida xatolik ({model_name}): {e}")
                continue

    return "Ushbu davrda muloqot muvozanatli tarzda olib borilgan."
async def get_statistics_report(period: str = "today"):
    start_ts, end_ts, tz, now_local, title, date_label = get_period_bounds(period)
    messages = stat_db.get_today_messages(start_ts, end_ts)

    if not messages:
        return None, "empty"

    incoming = sum(1 for m in messages if not m["is_outgoing"])
    outgoing = sum(1 for m in messages if m["is_outgoing"])
    total_messages = len(messages)

    chat_counter = defaultdict(int)
    chat_names = {}
    for m in messages:
        cid = m["chat_id"]
        chat_counter[cid] += 1
        if m["chat_name"] and cid not in chat_names:
            chat_names[cid] = m["chat_name"]

    active_chats_count = len(chat_counter)
    top_chat_id = max(chat_counter, key=chat_counter.get)
    top_chat_name = chat_names.get(top_chat_id, f"ID: {top_chat_id}")
    top_chat_msgs = chat_counter[top_chat_id]

    time_periods = {
        "Ertalab": 0,
        "Tushdan keyin": 0,
        "Kechqurun": 0,
        "Tunda": 0
    }
    hourly_counter = defaultdict(int)

    for m in messages:
        dt_local = datetime.fromtimestamp(m["timestamp"], tz)
        hour = dt_local.hour
        hourly_counter[hour] += 1

        if 6 <= hour < 12:
            time_periods["Ertalab"] += 1
        elif 12 <= hour < 18:
            time_periods["Tushdan keyin"] += 1
        elif 18 <= hour < 24:
            time_periods["Kechqurun"] += 1
        else:
            time_periods["Tunda"] += 1

    top_hour = max(hourly_counter, key=hourly_counter.get)
    top_hour_text = f"{top_hour:02d}:00–{(top_hour+1)%24:02d}:00"
    top_hour_count = hourly_counter[top_hour]

    ratio = f"{round(incoming / outgoing, 2)} : 1" if outgoing > 0 else f"{incoming} : 0"
    avg_response = calculate_avg_response_time(messages)

    heartbeats = stat_db.get_today_heartbeats(start_ts, end_ts)
    for m in messages:
        heartbeats.append(m["timestamp"])
    
    online_seconds = calculate_online_time(heartbeats)
    hours = online_seconds // 3600
    minutes = (online_seconds % 3600) // 60
    online_text = f"{hours} soat {minutes} daqiqa" if hours > 0 else f"{minutes} daqiqa"

    stats_data = {
        "davr": date_label,
        "kiruvchi": incoming,
        "chiquvchi": outgoing,
        "aktiv_chatlar": active_chats_count,
        "eng_faol_suhbatdosh": top_chat_name,
        "eng_faol_suhbat_xabarlar": top_chat_msgs,
        "eng_faol_vaqt": top_hour_text,
        "taqsimot": time_periods
    }

    ai_analysis = await generate_gemini_analysis(stats_data, title)
    avg_resp_line = f"⚡ O'rtacha javob vaqti: {avg_response} daqiqa\n" if avg_response else ""

    report = (
        f"📊 **{title}**\n"
        f"📅 **Sana/Davr:** {date_label}\n"
        f"━━━━━━━━━━━━━━\n"
        f"💬 **SHAXSIY CHAT AKTIVLIGI**\n"
        f"📥 Kiruvchi: {incoming}\n"
        f"📤 Chiquvchi: {outgoing}\n"
        f"👥 Aktiv chatlar: {active_chats_count}\n"
        f"💬 Jami xabarlar: {total_messages}\n"
        f"📊 Nisbat: {ratio}\n"
        f"{avg_resp_line}"
        f"━━━━━━━━━━━━━━\n"
        f"🏆 **ENG FAOL CHAT**\n"
        f"👤 {top_chat_name}\n"
        f"💬 {top_chat_msgs} ta xabar\n"
        f"━━━━━━━━━━━━━━\n"
        f"⏰ **AKTIVLIK VAQTI**\n"
        f"🌅 Ertalab (06-12): {time_periods['Ertalab']}\n"
        f"☀️ Tushdan keyin (12-18): {time_periods['Tushdan keyin']}\n"
        f"🌙 Kechqurun (18-00): {time_periods['Kechqurun']}\n"
        f"🌃 Tunda (00-06): {time_periods['Tunda']}\n\n"
        f"🔥 **Eng faol soat:** {top_hour_text} ({top_hour_count} ta xabar)\n"
        f"━━━━━━━━━━━━━━\n"
        f"🟢 **ONLINE**\n"
        f"⏱ Taxminiy online vaqt: {online_text}\n"
        f"━━━━━━━━━━━━━━\n"
        f"📈 **AI TAHLIL**\n"
        f"{ai_analysis}"
    )

    return report, "success"
