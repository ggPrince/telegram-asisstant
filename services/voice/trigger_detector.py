import re
import config

# Config orqali boshqariladigan parametrlar (Asosiy trigger: Hey bot)
AI_TRIGGER_PHRASE = getattr(config, "AI_TRIGGER_PHRASE", "Hey bot")

TRIGGER_PATTERNS = [
    # 1. Asosiy: Hey bot / Ey bot / Xey bot / He bot
    r'^(?:hey|xey|ey|he)[\s\,\.\!\?\:\;]+bot\b[\s\,\.\!\?\:\;]*',
    r'^(?:heybot|xeybot|eybot)\b[\s\,\.\!\?\:\;]*',
    # 2. Muqobil: Salom bot / Assalomu alaykum bot
    r'^(?:assalomu\s+al[ae]ykum|assalom\s+al[ae]ykum|salom)[\s\,\.\!\?\:\;]+bot\b[\s\,\.\!\?\:\;]*',
    r'^(?:salom\s+bot|salombot)\b[\s\,\.\!\?\:\;]*',
    # 3. Xalqaro: Hello bot / Привет бот
    r'^(?:привет\s+бот|hello\s+bot)\b[\s\,\.\!\?\:\;]*',
]

COMBINED_TRIGGER_REGEX = re.compile('|'.join(TRIGGER_PATTERNS), re.IGNORECASE)


def is_ai_trigger(text: str) -> tuple[bool, str]:
    """
    Matn 'Hey bot', 'Salom bot', 'Assalomu alaykum bot' kabi triggerlar bilan boshlanganini aniqlaydi.
    
    Qoidalar:
    - Case-insensitive (Hey bot, HEY BOT, ey bot, salom bot)
    - So'z chegarasi qat'iy tekshiriladi
    - Tinish belgilari (, . ! ? : ;) e'tiborsiz qoldiriladi
    - Qaytadi: (is_triggered: bool, clean_command: str)
    """
    if not text or not isinstance(text, str):
        return False, ""

    stripped = text.strip()
    match = COMBINED_TRIGGER_REGEX.match(stripped)
    if not match:
        return False, ""

    # Triggerni qirqib olib, faqat haqiqiy buyruqni qoldirish
    command_part = stripped[match.end():].strip()
    return True, command_part


def check_voice_trigger(text: str) -> tuple[bool, str, str]:
    """Ovozli xabarlar uchun moslik."""
    triggered, cmd = is_ai_trigger(text)
    return triggered, cmd, "hey bot" if triggered else ""
