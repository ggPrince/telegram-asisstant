import re

def clean_telegram_markdown(text: str) -> str:
    """
    Telegramda shrift buzilishi, *** belgilar va nosoz Markdown
    elementlarini yo'qotuvchi universal tozalagich.
    """
    if not text:
        return ""

    # 1. 3 yoki undan ortiq yulduzchalar: ***matn*** -> **matn**
    text = re.sub(r'\*{3,}([^*]+)\*{3,}', r'**\1**', text)

    # 2. Ortiqcha qolgan *** yulduzchalarni to'g'rilash
    text = re.sub(r'\*{3,}', '**', text)

    # 3. Markdown sarlavha belgilari: ### Sarlavha -> **Sarlavha**
    text = re.sub(r'^#{1,6}\s*(.+)$', r'**\1**', text, flags=re.MULTILINE)

    # 4. Qator boshidagi yulduzchali punktlar: * band -> • band
    text = re.sub(r'^\*\s+', '• ', text, flags=re.MULTILINE)

    # 5. Ketma-ket 4 ta yulduzcha: **** -> **
    text = re.sub(r'\*{4,}', '**', text)

    # 6. Agar qalin matn (**) jufti toq bo'lsa, xatolik bermasligi uchun oxirini yopish
    if text.count('**') % 2 != 0:
        text += '**'

    return text.strip()
