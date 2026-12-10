import re
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import config

logger = logging.getLogger("IntentRouter")
try:
    TZ = ZoneInfo(getattr(config, "TIMEZONE", "Asia/Tashkent"))
except Exception:
    from datetime import timezone
    TZ = timezone(timedelta(hours=5))



def clean_extracted_title(raw: str, default: str) -> str:
    """Sarlavhadan keraksiz bo'shliqlar, tinish belgilari va yordamchi so'zlarni tozalaydi."""
    text = re.sub(r'[\.\,\!\?\"\']', '', raw)
    text = re.sub(r'^(?:uchun|ga|da)\s+', '', text.strip(), flags=re.IGNORECASE)
    text = re.sub(r'\s+(?:uchun|deb)$', '', text.strip(), flags=re.IGNORECASE)
    text = re.sub(r'\s+', ' ', text).strip()
    return text.capitalize() if text else default


def clean_recipient_name(raw: str) -> str:
    """Qabul qiluvchi nomidan qo'shimchalar va belgilarni tozalaydi."""
    if not raw:
        return ""
    cleaned = raw.strip().lstrip('@')
    # Kelishik qo'shimchalarini tozalash: -ga, -ya, -ka, -ning
    cleaned = re.sub(r'[\-\'\`](?:ga|ya|ka|ning)$', '', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'(?:ga|ya|ka|ning)$', '', cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def parse_voice_intent_sync(cmd: str) -> dict:
    if not cmd:
        return {"intent": "AI_CHAT", "data": {}}

    c = cmd.lower().strip()
    now = datetime.now(TZ)

    # 1. MESSAGE_SEND (O'zbek tili nutqi grammatikasiga to'liq moslangan)
    send_patterns = [
        # 1a. Ahmadjonga salom deb yoz / xabar yubor / jo'nat / ayt / sms yoz / yubor
        r'^(?:@?([\w\.\_]+)|([a-zA-Zа-яА-Яo‘g‘O‘G‘\']+))\s*(?:ga|ya|ning)?\s+(.+?)\s+(?:deb\s+yoz|deb\s+xabar\s+yubor|deb\s+jo\'nat|deb\s+jonat|deb\s+sms\s+yoz|deb\s+ayt|deb\s+yubor)$',
        # 1b. Ahmadjonga yoz / xabar yubor / jo'nat: salom
        r'^(?:@?([\w\.\_]+)|([a-zA-Zа-яА-Яo‘g‘O‘G‘\']+))\s*(?:ga|ya)?\s+(?:deb\s+yoz|yoz|xabar\s+yubor|xabar\s+jo\'nat|jo\'nat|jonat)[\s\:\,]+(.+)$',
        # 1c. Xabar yubor / yoz Ahmadjonga: salom
        r'^(?:xabar\s+yubor|xabar\s+jo\'nat|yoz|sms\s+yoz)\s+(?:@?([\w\.\_]+)|([a-zA-Zа-яА-Яo‘g‘O‘G‘\']+))\s*(?:ga|ya)?[\s\:\,]+(.+)$'
    ]

    for sp in send_patterns:
        send_m = re.search(sp, cmd, re.IGNORECASE)
        if send_m:
            raw_recipient = send_m.group(1) or send_m.group(2)
            cleaned_recipient = clean_recipient_name(raw_recipient)
            message_body = send_m.group(3).strip()
            message_body = re.sub(r'\s+deb$', '', message_body, flags=re.IGNORECASE)
            return {
                "intent": "MESSAGE_SEND",
                "data": {
                    "recipient": cleaned_recipient or raw_recipient,
                    "raw_recipient": raw_recipient,
                    "message_text": message_body
                }
            }

    # Kalit so'z guruhlari (fonetik xatolarni hisobga olgan holda)
    is_deadline = bool(re.search(r'\b(deadline|dedlayn|dedline|topshiriq|vazifa)\b', c))
    is_reminder = bool(re.search(r'\b(reminder|remaynder|eslatma|eslat|budilnik)\b', c))
    is_note = bool(re.search(r'\b(note|not|qayd|qayt|zametka)\b', c))

    delete_action = bool(re.search(r'\b(o\'chir|ochir|bekor\s*qil|bekor|delete|udalit|olib\s*tashla)\b', c))

    # POMODORO INTENTLARI
    is_pomo = bool(re.search(r'\b(?:pomodoro|pomadoro|pamadoro|fokus\s*rejimi)', c))
    if is_pomo:
        if delete_action or any(w in c for w in ["to'xtat", "toxtat", "stop", "tugat"]):
            return {"intent": "POMODORO_STOP", "data": {}}

        pomo_m = re.search(r'(\d{1,3})\s*(?:ga|\/|\s)\s*(\d{1,3})', c)
        work_m = int(pomo_m.group(1)) if pomo_m else 25
        break_m = int(pomo_m.group(2)) if pomo_m else 5

        rnd_m = re.search(r'(\d{1,2})\s*(?:ta\s*)?raund', c)
        rounds = int(rnd_m.group(1)) if rnd_m else 4

        return {
            "intent": "POMODORO_START",
            "data": {
                "work": work_m,
                "break": break_m,
                "rounds": rounds
            }
        }


    # 2. DEADLINE DELETE
    if is_deadline and delete_action:
        q = re.sub(r'\b(deadline|dedlayn|dedline|topshiriq|vazifa|ni|i|o\'chir|ochir|bekor\s*qil|bekor|delete|udalit)\b', '', c).strip()
        return {"intent": "DEADLINE_DELETE", "data": {"target_query": q}}

    # 3. DEADLINE CREATE
    if is_deadline:
        target_date = now.strftime("%Y-%m-%d")
        if "ertaga" in c:
            target_date = (now + timedelta(days=1)).strftime("%Y-%m-%d")
        elif "indin" in c:
            target_date = (now + timedelta(days=2)).strftime("%Y-%m-%d")

        time_m = re.search(r'(\d{1,2})[\:\.](\d{2})', c)
        if time_m:
            target_time = f"{int(time_m.group(1)):02d}:{time_m.group(2)}:00"
        else:
            h_m = re.search(r'(?:soat\s*)?(\d{1,2})\s*(?:da|ga|soat)', c)
            target_time = f"{int(h_m.group(1)):02d}:00:00" if h_m else "18:00:00"

        clean_raw = re.sub(
            r'\b(deadline|dedlayn|dedline|topshiriq|vazifa|qo\'sh|qosh|qo\'y|qoy|yarat|belgila|ertaga|bugun|indin|soat|\d{1,2}[\:\.]\d{2}|\d{1,2}\s*(?:da|ga))\b',
            '', c
        )
        return {
            "intent": "DEADLINE_CREATE",
            "data": {
                "title": clean_extracted_title(clean_raw, "Loyiha ishi"),
                "subject": "Umumiy",
                "date": target_date,
                "time": target_time
            }
        }

    # 4. REMINDER DELETE
    if is_reminder and delete_action:
        q = re.sub(r'\b(reminder|remaynder|eslatma|eslatmani|ni|i|o\'chir|ochir|bekor\s*qil|delete)\b', '', c).strip()
        return {"intent": "REMINDER_DELETE", "data": {"target_query": q}}

    # 5. REMINDER CREATE
    if is_reminder:
        target_date = now.strftime("%Y-%m-%d")
        if "ertaga" in c:
            target_date = (now + timedelta(days=1)).strftime("%Y-%m-%d")
        elif "indin" in c:
            target_date = (now + timedelta(days=2)).strftime("%Y-%m-%d")

        t_m = re.search(r'(\d{1,2})[\:\.](\d{2})', c)
        if t_m:
            target_time = f"{int(t_m.group(1)):02d}:{t_m.group(2)}:00"
        else:
            h_m = re.search(r'(?:soat\s*)?(\d{1,2})\s*(?:da|ga|soat)', c)
            target_time = f"{int(h_m.group(1)):02d}:00:00" if h_m else "20:00:00"

        clean_raw = re.sub(
            r'\b(reminder|remaynder|eslatma|eslat|menga|qo\'sh|qosh|qo\'y|qoy|bugun|ertaga|indin|soat|\d{1,2}[\:\.]\d{2}|\d{1,2}\s*(?:da|ga))\b',
            '', c
        )
        return {
            "intent": "REMINDER_CREATE",
            "data": {
                "title": clean_extracted_title(clean_raw, "Eslatma"),
                "date": target_date,
                "time": target_time
            }
        }

    # 6. NOTE DELETE
    if is_note and delete_action:
        q = re.sub(r'\b(note|noteni|qayd|qaydni|qayt|zametka|o\'chir|ochir|delete)\b', '', c).strip()
        return {"intent": "NOTE_DELETE", "data": {"target_query": q}}

    # 7. NOTE CREATE ("qayd et", "qayt et", "note qil", "zametka yoz")
    if is_note or "qayt" in c or "qayd" in c:
        content = re.sub(
            r'^(?:note\s+qil|note\s+yoz|note|qayd\s+et|qayt\s+et|qayd|qayt|zametka)[\:\s]+',
            '', c
        ).strip()
        content = re.sub(
            r'\s+(?:qayd\s+et|qayt\s+et|deb\s+yoz|deb\s+saqla|qilib\s+qo\'y|qo\'sh|saqla)$',
            '', content
        ).strip()
        return {
            "intent": "NOTE_CREATE",
            "data": {"title": clean_extracted_title(content, "Qayd")}
        }

    # 8. Boshqa holatlar -> AI_CHAT
    return {
        "intent": "AI_CHAT",
        "data": {"query": cmd}
    }


async def parse_voice_intent(command_text: str) -> dict:
    return parse_voice_intent_sync(command_text)
