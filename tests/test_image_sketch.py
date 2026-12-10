import os
from PIL import Image, ImageDraw

from handlers.image_sketch import parse_sketch_args, render_image_effect


def _make_sample_photo(path: str):
    img = Image.new("RGB", (600, 450), (220, 235, 250))
    draw = ImageDraw.Draw(img)
    draw.rectangle([80, 100, 300, 340], fill=(40, 90, 170), outline=(15, 20, 30), width=6)
    draw.ellipse([330, 120, 520, 310], fill=(230, 110, 60), outline=(30, 15, 10), width=5)
    img.save(path, format="PNG")


def test_parse_sketch_args():
    assert parse_sketch_args("sketch", "") == ("pencil", 64, "")
    assert parse_sketch_args("sketch", "color") == ("color", 64, "")
    assert parse_sketch_args("sketch", "ink") == ("ink", 64, "")
    assert parse_sketch_args("sketch", "pixel 48") == ("pixel", 48, "")
    assert parse_sketch_args("pixel", "32") == ("pixel", 32, "")
    assert parse_sketch_args("pixel", "5") == ("pixel", 16, "")  # clamped to min 16
    mode, _, err = parse_sketch_args("sketch", "unknownmode")
    assert mode == "" and "Noma'lum rejim" in err


def test_render_all_sketch_modes(tmp_path):
    src = str(tmp_path / "sample.png")
    _make_sample_photo(src)

    for mode in ("pencil", "color", "ink", "pixel"):
        dst = str(tmp_path / f"out_{mode}.png")
        w, h = render_image_effect(src, dst, mode=mode, pixel_size=48)
        assert os.path.exists(dst)
        assert os.path.getsize(dst) > 1000
        assert w > 0 and h > 0
        with Image.open(dst) as out_im:
            assert out_im.mode == "RGB"
            assert out_im.size == (w, h)
