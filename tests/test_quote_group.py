from PIL import Image
from telethon.tl.types import MessageEntityBold, MessageEntityCode, MessageEntityMention

from handlers.quote_sticker import (
    STYLE_ACCENT,
    STYLE_BOLD,
    STYLE_CODE,
    STYLE_NORMAL,
    _last_group_chat_ts,
    _last_group_user_ts,
    check_group_quote_cooldown,
    emoji_to_twemoji_codes,
    extract_style_map,
    parse_quote_args,
    render_quote_sticker,
    tokenize_rich_text,
    utf16_span_to_py,
)


def test_parse_quote_args_owner_vs_group():
    assert parse_quote_args("", allow_custom_text=True) == ("dark", "")
    assert parse_quote_args("light", allow_custom_text=True) == ("light", "")
    assert parse_quote_args("blue Salom", allow_custom_text=True) == ("blue", "Salom")
    assert parse_quote_args("Maxsus matn", allow_custom_text=True) == ("dark", "Maxsus matn")

    assert parse_quote_args("light", allow_custom_text=False) == ("light", "")
    assert parse_quote_args("purple Soxta gap", allow_custom_text=False) == ("purple", "")
    assert parse_quote_args("Soxta gap", allow_custom_text=False) == ("dark", "")


def test_group_quote_cooldown():
    _last_group_chat_ts.clear()
    _last_group_user_ts.clear()

    assert check_group_quote_cooldown(-1001, 111, now=100.0) is True
    assert check_group_quote_cooldown(-1001, 222, now=100.5) is False
    assert check_group_quote_cooldown(-1001, 222, now=101.6) is True
    assert check_group_quote_cooldown(-1001, 111, now=101.8) is False
    assert check_group_quote_cooldown(-1001, 111, now=103.2) is True


def test_render_quote_sticker_basic():
    img = render_quote_sticker(
        sender_name="Ali Valiyev",
        text="Assalomu alaykum guruh!",
        peer_id=12345,
        theme_name="dark",
    )
    assert img.mode == "RGBA"
    assert max(img.size) <= 512


def test_emoji_custom_styles_media_and_voice(tmp_path):
    assert emoji_to_twemoji_codes("🫆") == ["1fac6"]
    assert emoji_to_twemoji_codes("🔥") == ["1f525"]

    sample = "Salom 🫆 @prince code"
    s, e = utf16_span_to_py(sample, 6, 2)
    assert sample[s:e] == "🫆"

    ents = [
        MessageEntityBold(offset=0, length=5),
        MessageEntityMention(offset=9, length=7),
        MessageEntityCode(offset=17, length=4),
    ]
    smap = extract_style_map(sample, ents)
    assert smap[0] == STYLE_BOLD
    assert smap[8] == STYLE_ACCENT  # '@prince' in python index starts at 8 (6 + 1 + 1)
    assert smap[-1] == STYLE_CODE

    fake_png = str(tmp_path / "1fac6.png")
    Image.new("RGBA", (72, 72), (0, 200, 255, 255)).save(fake_png)
    fake_photo = str(tmp_path / "photo.jpg")
    Image.new("RGB", (400, 260), (40, 120, 200)).save(fake_photo)

    tokens = tokenize_rich_text("Salom 🫆!", emoji_map={"🫆": fake_png})
    assert tokens == [
        ("text", "Salom ", STYLE_NORMAL),
        ("img", fake_png, STYLE_NORMAL),
        ("text", "!", STYLE_NORMAL),
    ]

    # Rich text + status emoji + custom emoji
    img = render_quote_sticker(
        sender_name="🫆",
        text=sample,
        peer_id=777,
        emoji_map={"🫆": fake_png},
        style_map=smap,
        status_emoji_path=fake_png,
        forwarded_from="Stride AI",
    )
    assert img.mode == "RGBA"
    assert max(img.size) <= 512

    # Photo preview + caption
    img_photo = render_quote_sticker(
        sender_name="Ali",
        text="Chiroyli rasm 🫆",
        peer_id=777,
        emoji_map={"🫆": fake_png},
        media_preview_path=fake_photo,
        media_is_video=True,
    )
    assert img_photo.mode == "RGBA"
    assert max(img_photo.size) <= 512

    # Voice note waveform pill
    img_voice = render_quote_sticker(
        sender_name="Ali",
        text="[🎤 Ovozli xabar]",
        peer_id=777,
        voice_duration=42,
    )
    assert img_voice.mode == "RGBA"
    assert max(img_voice.size) <= 512


def test_stylized_unicode_font_and_initials():
    from handlers.quote_sticker import _get_initials, _split_font_runs, _load_font, FONT_BOLD_PATH

    assert _get_initials("𝑴𝒊𝒓𝒛𝒂𝒍𝒊𝒆𝒗") == "M"
    assert _get_initials("𝑴𝒊𝒓𝒛𝒂𝒍𝒊𝒆𝒗 🤗") == "M"

    img = render_quote_sticker(
        sender_name="𝑴𝒊𝒓𝒛𝒂𝒍𝒊𝒆𝒗 🤗",
        text="Salom 𝑴𝒊𝒓𝒛𝒂𝒍𝒊𝒆𝒗!",
        peer_id=999,
    )
    assert img.mode == "RGBA"
    assert max(img.size) <= 512

    # Fallback shrift bo'laklari bo'sh bo'lmasligi kerak
    runs = _split_font_runs("𝑴𝒊𝒓𝒛𝒂𝒍𝒊𝒆𝒗", _load_font(FONT_BOLD_PATH, 21))
    assert len(runs) >= 1
    assert "".join(seg for seg, _ in runs)
