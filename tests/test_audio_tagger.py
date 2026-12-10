import os
import subprocess

import pytest
from mutagen.id3 import APIC, TIT2, TPE1
from mutagen.mp3 import MP3
from PIL import Image

from handlers.audio_tagger import (
    apply_mp3_tags,
    build_output_filename,
    parse_tag_args,
    prepare_cover_images,
)


def _create_tiny_mp3(path: str):
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "128k",
            path,
        ],
        check=True,
    )


def test_parse_tag_args():
    assert parse_tag_args("Konsta - Bilmaydi") == ("Konsta", "Bilmaydi")
    assert parse_tag_args("Konsta | Bilmaydi (Remix)") == ("Konsta", "Bilmaydi (Remix)")
    assert parse_tag_args("Konsta – Bilmaydi") == ("Konsta", "Bilmaydi")
    assert parse_tag_args("Self-Control") == (None, "Self-Control")
    assert parse_tag_args("") == (None, None)


def test_build_output_filename():
    assert build_output_filename("Konsta", "Bilmaydi?") == "Konsta - Bilmaydi.mp3"
    assert build_output_filename("", "Track/01") == "Track01.mp3"
    assert build_output_filename("", "") == "audio.mp3"


def test_prepare_cover_and_apply_and_strip_tags(tmp_path):
    mp3_path = str(tmp_path / "song.mp3")
    _create_tiny_mp3(mp3_path)

    # Shaffof PNG rasm yasash va muqova sifatida tayyorlash
    img_path = str(tmp_path / "art.png")
    Image.new("RGBA", (1200, 900), (30, 144, 255, 220)).save(img_path)

    cover_bytes, thumb_path = prepare_cover_images(img_path, str(tmp_path))
    assert len(cover_bytes) > 500
    assert os.path.exists(thumb_path)
    with Image.open(thumb_path) as th:
        assert max(th.size) <= 320

    # 1) Rasm + Ijrochi - Qo'shiq nomi bilan teg qo'shish
    meta1 = apply_mp3_tags(
        mp3_path,
        artist="Konsta",
        title="Bilmaydi",
        cover_bytes=cover_bytes,
        strip_cover=False,
    )
    assert meta1["artist"] == "Konsta"
    assert meta1["title"] == "Bilmaydi"
    assert meta1["has_cover"] is True

    check1 = MP3(mp3_path)
    assert str(check1.tags["TPE1"]) == "Konsta"
    assert str(check1.tags["TIT2"]) == "Bilmaydi"
    assert len(check1.tags.getall("APIC")) == 1

    # 2) Rasmsiz reply qilinganda -> muqova olib tashlanishi shart!
    meta2 = apply_mp3_tags(
        mp3_path,
        artist="Shokir",
        title="Yangi",
        cover_bytes=None,
        strip_cover=True,
    )
    assert meta2["artist"] == "Shokir"
    assert meta2["title"] == "Yangi"
    assert meta2["has_cover"] is False

    check2 = MP3(mp3_path)
    assert str(check2.tags["TPE1"]) == "Shokir"
    assert str(check2.tags["TIT2"]) == "Yangi"
    assert check2.tags.getall("APIC") == []

    # 3) Rasmsiz va matnsiz (/tag) -> mavjud artist/title saqlanadi, rasm yo'q bo'lib qoladi
    meta3 = apply_mp3_tags(
        mp3_path,
        artist=None,
        title=None,
        cover_bytes=None,
        strip_cover=True,
    )
    assert meta3["artist"] == "Shokir"
    assert meta3["title"] == "Yangi"
    assert meta3["has_cover"] is False
