import config
from services.ai_memory import save_memory, get_recent_memory
from services.text_utils import clean_telegram_markdown
import os
import json
import logging
import asyncio
from groq import Groq
import google.generativeai as genai
from google.api_core import exceptions
from services import ai_tools
from services.key_manager import key_pool

logger = logging.getLogger("AIAgent")

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()

AGENT_MODELS = [
    "gemini-3.6-flash",
    "gemini-3.7-flash",
    "gemini-flash-latest"
]

GROQ_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_chat_history",
            "description": "Foydalanuvchi yoki guruh chatidagi oxirgi xabarlar tarixini olib keladi.",
            "parameters": {
                "type": "object",
                "properties": {
                    "chat_query": {
                        "type": "string",
                        "description": "Chat nomi, foydalanuvchi ismi yoki username."
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Olinadigan xabarlar soni (standart: 15)."
                    }
                },
                "required": ["chat_query"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_unread_chats",
            "description": "O'qilmagan xabarlari bor chatlar ro'yxatini oladi.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Soni"},
                    "chat_type": {"type": "string", "description": "'user', 'group', 'all'"}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_recent_notifications",
            "description": "Telegram orqali kelgan eng so'nggi xabarlar ro'yxatini oladi.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Soni"}
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "prepare_message_to_send",
            "description": "Foydalanuvchiga Telegram orqali xabar yuborish uchun qoralama tayyorlaydi.",
            "parameters": {
                "type": "object",
                "properties": {
                    "recipient": {"type": "string", "description": "Kimga"},
                    "message_text": {"type": "string", "description": "Xabar matni"}
                },
                "required": ["recipient", "message_text"]
            }
        }
    }
]

SYSTEM_INSTRUCTION = """
Siz Telegram User Client uchun shaxsiy aqlli yordamchisiz.
Qoidalar:
1. Shaxsiy chatlar so'ralsa get_unread_chats(chat_type='user') ishlating.
2. Xabar yozish buyurilsa prepare_message_to_send ishlating.
3. Foydalanuvchi qaysi tilda gapirsa (o'zbek, rus, ingliz), aynan shu tilda lo'nda, aniq va xushmuomala javob bering.
"""

async def execute_tool_call(client, tool_name: str, tool_args: dict) -> dict:
    logger.info(f"Tool chaqirilmoqda: {tool_name}")
    if tool_name == "get_chat_history":
        return await ai_tools.get_chat_history(
            client,
            chat_query=tool_args.get("chat_query", ""),
            limit=int(tool_args.get("limit", 15))
        )
    elif tool_name == "get_unread_chats":
        return await ai_tools.get_unread_chats(
            client,
            limit=int(tool_args.get("limit", 5)),
            chat_type=tool_args.get("chat_type", "user")
        )
    elif tool_name == "get_recent_notifications":
        return await ai_tools.get_recent_notifications(
            client,
            limit=int(tool_args.get("limit", 5))
        )
    elif tool_name == "prepare_message_to_send":
        return {
            "status": "pending_confirmation",
            "recipient": tool_args.get("recipient"),
            "message_text": tool_args.get("message_text")
        }
    return {"error": f"Noma'lum vosita: {tool_name}"}


async def process_with_groq(client, user_prompt: str, source: str = "text") -> str:
    """Groq Llama 3.3 70B orqali tezkor va intellektual vositalar bilan ishlash."""
    if not GROQ_API_KEY:
        raise ValueError("GROQ_API_KEY topilmadi")

    groq_client = Groq(api_key=GROQ_API_KEY)
    messages = [
        {"role": "system", "content": SYSTEM_INSTRUCTION},
        {"role": "user", "content": user_prompt}
    ]

    response = await asyncio.to_thread(
        groq_client.chat.completions.create,
        model="openai/gpt-oss-120b",
        messages=messages,
        tools=GROQ_TOOLS,
        tool_choice="auto",
        temperature=0.3
    )

    response_message = response.choices[0].message

    if response_message.tool_calls:
        for tool_call in response_message.tool_calls:
            fn_name = tool_call.function.name
            fn_args = json.loads(tool_call.function.arguments)

            if fn_name == "prepare_message_to_send":
                rec = fn_args.get("recipient")
                txt = fn_args.get("message_text")
                if source == "voice":
                    return f"__ACTION_SEND_MESSAGE__:{json.dumps({'recipient': rec, 'message_text': txt}, ensure_ascii=False)}"
                return (
                    f"⚠️ **Xabar yuborilsinmi?**\n\n"
                    f"👤 **Qabul qiluvchi:** `{rec}`\n"
                    f"💬 **Xabar:**\n_{txt}_\n\n"
                    f"Tasdiqlash uchun quyidagicha yozing:\n"
                    f"`/send {rec} | {txt}`"
                )

            tool_output = await execute_tool_call(client, fn_name, fn_args)
            messages.append(response_message)
            messages.append({
                "role": "tool",
                "tool_call_id": tool_call.id,
                "name": fn_name,
                "content": json.dumps(tool_output, ensure_ascii=False)
            })

            second_resp = await asyncio.to_thread(
                groq_client.chat.completions.create,
                model="openai/gpt-oss-120b",
                messages=messages
            )
            return second_resp.choices[0].message.content

    return response_message.content or "Tushundim."


async def process_with_gemini(client, user_prompt: str, source: str = "text") -> str:
    """Tezkor Gemini chaqiruvi (3.5s timeout bilan)."""
    current_key = key_pool.get_key()
    if not current_key:
        return await process_with_groq(client, user_prompt, source=source)

    genai.configure(api_key=current_key)

    async def _call_gemini():
        model = genai.GenerativeModel(
            model_name="gemini-flash-latest",
            system_instruction=SYSTEM_INSTRUCTION
        )
        res = await asyncio.to_thread(model.generate_content, user_prompt)
        return res.text.strip() if res and res.text else None

    try:
        answer = await asyncio.wait_for(_call_gemini(), timeout=3.5)
        if answer:
            return answer
    except asyncio.TimeoutError:
        logger.warning("Gemini 3.5 soniyada ulgurmadi. Tezkor Groq'ga uzatilmoqda...")
    except exceptions.ResourceExhausted:
        key_pool.report_rate_limit(current_key, cooldown_seconds=60)
        logger.warning("Gemini 429 berdi. Groq'ga uzatilmoqda...")
    except Exception as e:
        logger.warning(f"Gemini xatosi ({e}). Groq'ga uzatilmoqda...")

    return await process_with_groq(client, user_prompt, source=source)


async def process_ai_query(client, user_prompt: str, source: str = "text") -> str:
    """
    source == "text": FAQAT Google Gemini orqali javob beradi.
    source == "voice": Tezkor muqobil (Groq) orqali ishlaydi.
    AI Memory integratsiyalangan.
    """
    owner_id = int(getattr(config, 'OWNER_ID', 0) or getattr(config, 'ADMIN_USER_ID', 0))
    full_prompt = user_prompt
    try:
        recent_mem = await get_recent_memory(owner_id, limit=4)
        if recent_mem:
            context_str = "Oldingi suhbat konteksti:\n"
            for m in recent_mem:
                speaker = "Foydalanuvchi" if m["role"] == "user" else "AI"
                context_str += f"{speaker}: {m['content']}\n"
            full_prompt = f"{context_str}\nHozirgi yangi savol: {user_prompt}"
    except Exception as e:
        logger.warning(f"Memory context yuklashda xatolik: {e}")

    reply = None
    if source == "text":
        reply = await process_with_gemini(client, full_prompt, source=source)
    else:
        try:
            if GROQ_API_KEY:
                reply = await process_with_groq(client, full_prompt, source=source)
            else:
                reply = await process_with_gemini(client, full_prompt, source=source)
        except Exception as e:
            logger.warning(f"Groq LLM xatosi: {e}")
            reply = await process_with_gemini(client, full_prompt, source=source)

    # Maxsus harakatlar uchun to'g'ridan-to'g'ri qaytarish
    if reply and reply.startswith("__ACTION_SEND_MESSAGE__:"):
        return reply

    # Xotiraga saqlash
    if reply and not reply.startswith("⚠️"):
        try:
            asyncio.create_task(save_memory(owner_id, "user", user_prompt))
            asyncio.create_task(save_memory(owner_id, "assistant", reply[:600]))
        except Exception:
            pass

    return clean_telegram_markdown(reply) if reply else ""


async def process_with_gemini_fallback(client, user_prompt: str) -> str:
    """Gemini zaxira modeli."""
    current_key = key_pool.get_key()
    if not current_key:
        return "⚠️ API kalit topilmadi."

    genai.configure(api_key=current_key)
    for model_name in AGENT_MODELS:
        try:
            model = genai.GenerativeModel(model_name=model_name, system_instruction=SYSTEM_INSTRUCTION)
            chat = model.start_chat(enable_automatic_function_calling=False)
            resp = await asyncio.to_thread(chat.send_message, user_prompt)
            return resp.text.strip() if resp and resp.text else "Bajarildi."
        except Exception as e:
            logger.warning(f"Gemini fallback xatosi ({model_name}): {e}")
            continue

    return "Hozircha AI serverlar band. Iltimos, bir ozdan so'ng qayta urining."
