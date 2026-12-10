import datetime
from telethon import utils
from telethon.tl.types import User, Channel, Chat

async def find_chat(client, query: str):
    """
    Foydalanuvchi yoki chatni nomi, username yoki ID bo'yicha qidiradi.
    Agar bir nechta mos keluvchi topilsa, ro'yxat qaytaradi.
    """
    query_lower = query.lower().strip().lstrip('@')
    dialogs = await client.get_dialogs()
    matches = []

    for dialog in dialogs:
        entity = dialog.entity
        name = dialog.name or ""
        username = getattr(entity, 'username', '') or ""
        entity_id = str(dialog.id)

        if (query_lower in name.lower()) or (query_lower == username.lower()) or (query_lower == entity_id):
            matches.append({
                "id": dialog.id,
                "name": name,
                "username": f"@{username}" if username else "Mavjud emas",
                "is_user": isinstance(entity, User)
            })

    return matches


async def get_chat_history(client, chat_query: str, limit: int = 15):
    """
    Ma'lum bir chatdagi oxirgi N ta xabarni oladi.
    """
    matches = await find_chat(client, chat_query)
    if not matches:
        return {"error": f"'{chat_query}' nomli chat topilmadi."}
    
    if len(matches) > 1:
        return {
            "warning": "Bir nechta chat topildi, iltimos aniqlashtiring:",
            "candidates": matches[:5]
        }

    target = matches[0]
    limit = min(max(1, limit), 50)  # Cheklov: 1 dan 50 tagacha
    messages = []

    async for msg in client.iter_messages(target["id"], limit=limit):
        if not msg.text and not msg.media:
            continue

        sender = "Men" if msg.out else target["name"]
        date_str = msg.date.strftime("%Y-%m-%d %H:%M")
        content = msg.text or "[Media/Fayl]"

        messages.append({
            "id": msg.id,
            "sender": sender,
            "date": date_str,
            "text": content
        })

    # Xronologik tartibga keltirish (eskidan yangiga)
    messages.reverse()
    return {
        "chat_name": target["name"],
        "chat_id": target["id"],
        "messages_count": len(messages),
        "messages": messages
    }


async def search_messages(client, query: str, chat_query: str = None, limit: int = 10):
    """
    Telegram xabarlari ichidan kalit so'z bo'yicha qidiradi.
    """
    limit = min(max(1, limit), 30)
    target_entity = None
    chat_label = "Barcha chatlar"

    if chat_query:
        matches = await find_chat(client, chat_query)
        if not matches:
            return {"error": f"Qidiruv uchun '{chat_query}' chati topilmadi."}
        if len(matches) > 1:
            return {
                "warning": "Bir nechta chat topildi, qaysi birida qidirish kerak?",
                "candidates": matches[:5]
            }
        target_entity = matches[0]["id"]
        chat_label = matches[0]["name"]

    found = []
    async for msg in client.iter_messages(target_entity, search=query, limit=limit):
        if not msg.text:
            continue

        chat_title = chat_label
        if not target_entity:
            chat_entity = await msg.get_chat()
            chat_title = utils.get_display_name(chat_entity)

        found.append({
            "chat": chat_title,
            "date": msg.date.strftime("%Y-%m-%d %H:%M"),
            "text": msg.text[:200]  # Kontekstni ixcham saqlash
        })

    return {
        "search_query": query,
        "results_count": len(found),
        "results": found
    }


async def get_unread_chats(client, limit: int = 10, chat_type: str = "user"):
    """
    O'qilmagan chatlarni turiga ko'ra filtrlab qaytaradi.
    chat_type parametrlari:
      - 'user': Faqat shaxsiy yozishmalar (odamlar)
      - 'group': Faqat guruhlar
      - 'channel': Faqat kanallar
      - 'all': Hammasi
    """
    limit = min(max(1, limit), 20)
    dialogs = await client.get_dialogs()
    unread = []

    for dialog in dialogs:
        if dialog.unread_count <= 0:
            continue

        entity = dialog.entity
        is_user = isinstance(entity, User) and not getattr(entity, 'bot', False)
        is_group = dialog.is_group
        is_channel = dialog.is_channel and not dialog.is_group

        # Filtrlash
        if chat_type == "user" and not is_user:
            continue
        elif chat_type == "group" and not is_group:
            continue
        elif chat_type == "channel" and not is_channel:
            continue

        unread.append({
            "chat_name": dialog.name,
            "chat_id": dialog.id,
            "unread_count": dialog.unread_count,
            "type": "shaxsiy" if is_user else ("guruh" if is_group else "kanal"),
            "last_message": (dialog.message.text or "[Media/Fayl]")[:100] if dialog.message else ""
        })

        if len(unread) >= limit:
            break

    return {
        "chat_type_filter": chat_type,
        "unread_count_found": len(unread),
        "chats": unread
    }

async def search_saved_messages(client, query: str, limit: int = 10):
    """
    Faqat 'Saved Messages' (Saqlangan xabarlar) ichidan qidiradi.
    """
    limit = min(max(1, limit), 30)
    results = []

    async for msg in client.iter_messages("me", search=query, limit=limit):
        if not msg.text:
            continue
        results.append({
            "id": msg.id,
            "date": msg.date.strftime("%Y-%m-%d %H:%M"),
            "text": msg.text[:300]
        })

    return {
        "query": query,
        "found_count": len(results),
        "messages": results
    }


async def get_recent_notifications(client, limit: int = 5):
    """
    Oxirgi kelgan faol xabarlar/yangiliklarni (oxirgi suhbatlarni) oladi.
    """
    limit = min(max(1, limit), 15)
    dialogs = await client.get_dialogs(limit=limit)
    recent = []

    for d in dialogs:
        msg = d.message
        if not msg:
            continue
        recent.append({
            "chat": d.name,
            "date": msg.date.strftime("%Y-%m-%d %H:%M"),
            "sender": "Men" if msg.out else d.name,
            "preview": (msg.text or "[Media/Fayl]")[:150]
        })

    return {
        "recent_activities_count": len(recent),
        "activities": recent
    }
