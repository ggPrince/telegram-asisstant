import io
import os
import re
from PIL import Image
import pytest

from handlers.quote_sticker import THEMES, render_quote_sticker


@pytest.mark.parametrize("theme", list(THEMES.keys()))
def test_render_quote_sticker_themes_and_dimensions(theme):
    img = render_quote_sticker(
        sender_name="Ibrohimjon",
        text="Salom! Bu QuotLy uslubidagi test stiker xabari — o'zbekcha harflar o', g' ham ishlaydi.",
        peer_id=123456,
        avatar_path=None,
        time_str="06:59",
        theme_name=theme,
    )
    assert img.mode == "RGBA"
    w, h = img.size
    assert max(w, h) == 512
    assert w <= 512 and h <= 512

    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=95)
    assert buf.tell() > 1000


def test_render_quote_with_avatar_and_reply_and_long_text(tmp_path):
    av_path = str(tmp_path / "av.png")
    Image.new("RGB", (200, 120), (40, 120, 220)).save(av_path)

    long_text = " ".join(["Juda uzun xabar matni"] * 30)
    img = render_quote_sticker(
        sender_name="Ali Valiyev",
        text=long_text,
        peer_id=987654321,
        avatar_path=av_path,
        time_str="23:45",
        reply_author="Jasur",
        reply_snippet="Ertaga uchrashamizmi?",
        theme_name="dark",
    )
    w, h = img.size
    assert img.mode == "RGBA"
    assert max(w, h) == 512
    assert w <= 512 and h <= 512


def test_quote_command_regex_anchor():
    pat = re.compile(r"^/(?:quote|q)(?:\s+(.*))?$")
    assert pat.match("/quote")
    assert pat.match("/q")
    assert pat.match("/quote light")
    assert pat.match("/q Salom dunyo")
    assert not pat.match("/qr https://example.com")
    assert not pat.match("/quick")
