"""Reusable WebP image conversion utility for uploaded and static assets.

Uses Pillow when installed (gracefully falls back to original bytes when
unavailable, for vector/animated formats, or when WebP output would be larger
than the source image). Preserves alpha transparency and EXIF orientation.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
from typing import Final

CONVERTIBLE_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}
)
CONVERTIBLE_FORMATS: Final[frozenset[str]] = frozenset(
    {"PNG", "JPEG", "BMP", "TIFF"}
)
DEFAULT_WEBP_QUALITY: Final[int] = 82

_CONTENT_TYPES: Final[dict[str, str]] = {
    ".webp": "image/webp",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".avif": "image/avif",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}


@dataclass(frozen=True)
class OptimizedImage:
    """Result of attempting WebP conversion on an image payload."""

    data: bytes
    content_type: str
    extension: str
    original_format: str
    original_bytes: int
    output_bytes: int
    converted: bool

    @property
    def saved_bytes(self) -> int:
        return self.original_bytes - self.output_bytes


def _guess_extension(content_type: str | None, original_name: str | None) -> str:
    if original_name:
        ext = Path(original_name).suffix.lower()
        if ext in _CONTENT_TYPES:
            return ext
    if content_type:
        normalized = content_type.split(";", 1)[0].strip().lower()
        for ext, ctype in _CONTENT_TYPES.items():
            if ctype == normalized:
                return ext
    return ".bin"


def _looks_like_svg(data: bytes, content_type: str | None, original_name: str | None) -> bool:
    if content_type and "svg" in content_type.lower():
        return True
    if original_name and original_name.lower().endswith(".svg"):
        return True
    head = data[:512].lstrip().lower()
    return head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in head)


def convert_image_to_webp(
    data: bytes,
    *,
    content_type: str | None = None,
    original_name: str | None = None,
    quality: int = DEFAULT_WEBP_QUALITY,
    max_dimension: int | None = None,
    fallback_on_error: bool = True,
) -> OptimizedImage:
    """Convert raster image bytes to WebP with safe fallback to original bytes.

    - Converts PNG, JPEG, BMP, and TIFF (preserving alpha and EXIF orientation).
    - Leaves SVG, WebP, GIF, AVIF, and unknown formats unchanged.
    - Keeps the original bytes if WebP encoding produces a larger payload.
    - Falls back cleanly when Pillow is not installed (or on decode error when
      ``fallback_on_error=True``).
    """
    if not data:
        raise ValueError("Image payload is empty.")
    if not (1 <= quality <= 100):
        raise ValueError("quality must be between 1 and 100.")
    if max_dimension is not None and max_dimension <= 0:
        raise ValueError("max_dimension must be positive.")

    original_ext = _guess_extension(content_type, original_name)
    original_ctype = _CONTENT_TYPES.get(original_ext, content_type or "application/octet-stream")
    original_size = len(data)

    if _looks_like_svg(data, content_type, original_name):
        return OptimizedImage(
            data=data,
            content_type="image/svg+xml",
            extension=".svg",
            original_format="SVG",
            original_bytes=original_size,
            output_bytes=original_size,
            converted=False,
        )

    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError:
        return OptimizedImage(
            data=data,
            content_type=original_ctype,
            extension=original_ext,
            original_format="UNKNOWN",
            original_bytes=original_size,
            output_bytes=original_size,
            converted=False,
        )

    try:
        with Image.open(io.BytesIO(data)) as img:
            fmt = (img.format or "").upper()
            if fmt not in CONVERTIBLE_FORMATS:
                return OptimizedImage(
                    data=data,
                    content_type=_CONTENT_TYPES.get(f".{fmt.lower()}", original_ctype),
                    extension=f".{fmt.lower()}" if fmt else original_ext,
                    original_format=fmt or "UNKNOWN",
                    original_bytes=original_size,
                    output_bytes=original_size,
                    converted=False,
                )

            oriented = ImageOps.exif_transpose(img)
            if oriented.mode in ("RGBA", "LA") or (
                oriented.mode == "P" and "transparency" in oriented.info
            ):
                prepared = oriented.convert("RGBA")
            elif oriented.mode != "RGB":
                prepared = oriented.convert("RGB")
            else:
                prepared = oriented

            if max_dimension is not None and max(prepared.size) > max_dimension:
                prepared.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)

            buf = io.BytesIO()
            prepared.save(buf, format="WEBP", quality=quality, method=4)
            webp_bytes = buf.getvalue()
    except (UnidentifiedImageError, OSError, ValueError):
        if fallback_on_error:
            return OptimizedImage(
                data=data,
                content_type=original_ctype,
                extension=original_ext,
                original_format="UNKNOWN",
                original_bytes=original_size,
                output_bytes=original_size,
                converted=False,
            )
        raise

    # Never regress payload size by serving a larger WebP file.
    if len(webp_bytes) >= original_size:
        return OptimizedImage(
            data=data,
            content_type=original_ctype,
            extension=original_ext,
            original_format=fmt,
            original_bytes=original_size,
            output_bytes=original_size,
            converted=False,
        )

    return OptimizedImage(
        data=webp_bytes,
        content_type="image/webp",
        extension=".webp",
        original_format=fmt,
        original_bytes=original_size,
        output_bytes=len(webp_bytes),
        converted=True,
    )


def convert_static_image_file(
    src_path: Path,
    *,
    dest_dir: Path | None = None,
    quality: int = DEFAULT_WEBP_QUALITY,
    max_dimension: int | None = None,
) -> Path | None:
    """Create a sibling ``.webp`` asset while keeping *src_path* as fallback.

    Returns the written ``.webp`` path when conversion reduces size, else ``None``.
    """
    if src_path.suffix.lower() not in CONVERTIBLE_EXTENSIONS or not src_path.is_file():
        return None

    result = convert_image_to_webp(
        src_path.read_bytes(),
        original_name=src_path.name,
        quality=quality,
        max_dimension=max_dimension,
    )
    if not result.converted:
        return None

    target_dir = dest_dir if dest_dir is not None else src_path.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    out_path = target_dir / f"{src_path.stem}.webp"
    out_path.write_bytes(result.data)
    return out_path
