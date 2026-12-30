"""Unit tests for the WebP image optimization utility."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image, UnidentifiedImageError

from app.core.image_optimizer import convert_image_to_webp, convert_static_image_file


def _make_png(size: tuple[int, int] = (200, 200), mode: str = "RGBA") -> bytes:
    import random

    rng = random.Random(42)
    img = Image.new(mode, size, (20, 120, 200, 180) if mode == "RGBA" else (20, 120, 200))
    # Deterministic textured pixels so lossy WebP meaningfully beats lossless PNG.
    pixels = img.load()
    assert pixels is not None
    for y in range(size[1]):
        for x in range(size[0]):
            r = (x + rng.randint(0, 12)) % 256
            g = (y + rng.randint(0, 12)) % 256
            b = ((x + y) // 2 + rng.randint(0, 12)) % 256
            if mode == "RGBA":
                pixels[x, y] = (r, g, b, 200)
            else:
                pixels[x, y] = (r, g, b)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_jpeg(size: tuple[int, int] = (240, 180)) -> bytes:
    img = Image.new("RGB", size)
    pixels = img.load()
    assert pixels is not None
    for y in range(size[1]):
        for x in range(size[0]):
            pixels[x, y] = (x % 256, y % 256, (x * 2) % 256)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def test_convert_png_with_alpha_to_webp() -> None:
    # Use a larger gradient image where WebP reliably beats PNG payload size.
    src = _make_png(size=(512, 512), mode="RGBA")
    result = convert_image_to_webp(src, original_name="banner.png", quality=80)

    assert result.converted is True
    assert result.content_type == "image/webp"
    assert result.extension == ".webp"
    assert result.original_format == "PNG"
    assert result.output_bytes < result.original_bytes

    with Image.open(io.BytesIO(result.data)) as out:
        assert out.format == "WEBP"
        assert out.mode == "RGBA"


def test_convert_jpeg_with_max_dimension_downscales() -> None:
    src = _make_jpeg(size=(400, 200))
    result = convert_image_to_webp(
        src, original_name="photo.jpg", quality=80, max_dimension=100
    )

    assert result.converted is True
    with Image.open(io.BytesIO(result.data)) as out:
        assert out.format == "WEBP"
        assert max(out.size) == 100


def test_leaves_svg_and_webp_and_gif_unchanged() -> None:
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"></svg>'
    svg_res = convert_image_to_webp(svg, original_name="icon.svg")
    assert svg_res.converted is False
    assert svg_res.content_type == "image/svg+xml"
    assert svg_res.data == svg

    webp_buf = io.BytesIO()
    Image.new("RGB", (32, 32), (10, 20, 30)).save(webp_buf, format="WEBP")
    webp_bytes = webp_buf.getvalue()
    webp_res = convert_image_to_webp(webp_bytes, original_name="already.webp")
    assert webp_res.converted is False
    assert webp_res.content_type == "image/webp"
    assert webp_res.data == webp_bytes

    gif_buf = io.BytesIO()
    Image.new("RGB", (32, 32), (10, 20, 30)).save(gif_buf, format="GIF")
    gif_bytes = gif_buf.getvalue()
    gif_res = convert_image_to_webp(gif_bytes, original_name="anim.gif")
    assert gif_res.converted is False
    assert gif_res.content_type == "image/gif"
    assert gif_res.data == gif_bytes


def test_corrupt_bytes_fallback_or_raise() -> None:
    corrupt = b"not-a-real-image"
    fb = convert_image_to_webp(corrupt, original_name="broken.png")
    assert fb.converted is False
    assert fb.data == corrupt

    with pytest.raises(UnidentifiedImageError):
        convert_image_to_webp(corrupt, original_name="broken.png", fallback_on_error=False)


def test_validation_errors() -> None:
    with pytest.raises(ValueError, match="empty"):
        convert_image_to_webp(b"")
    with pytest.raises(ValueError, match="quality"):
        convert_image_to_webp(b"x", quality=0)
    with pytest.raises(ValueError, match="max_dimension"):
        convert_image_to_webp(b"x", max_dimension=0)


def test_convert_static_image_file_keeps_original_fallback(tmp_path: Path) -> None:
    src = tmp_path / "hero.png"
    src.write_bytes(_make_png(size=(512, 512), mode="RGBA"))

    out = convert_static_image_file(src, quality=80)
    assert out is not None
    assert out == tmp_path / "hero.webp"
    assert out.is_file()
    assert src.is_file()  # Original preserved as fallback
    assert out.stat().st_size < src.stat().st_size

    # SVG is skipped
    svg = tmp_path / "logo.svg"
    svg.write_text("<svg></svg>", encoding="utf-8")
    assert convert_static_image_file(svg) is None
