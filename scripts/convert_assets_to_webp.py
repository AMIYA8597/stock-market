"""Batch-convert static raster assets to sibling WebP files (keeping originals).

Usage:
    python scripts/convert_assets_to_webp.py [--root apps/web/public] [--quality 82] [--dry-run]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.core.image_optimizer import (
    CONVERTIBLE_EXTENSIONS,
    DEFAULT_WEBP_QUALITY,
    convert_image_to_webp,
    convert_static_image_file,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Convert static raster assets to WebP siblings.")
    parser.add_argument(
        "--root",
        type=Path,
        default=REPO_ROOT / "apps" / "web" / "public",
        help="Directory to scan recursively for PNG/JPG/JPEG/BMP/TIFF assets.",
    )
    parser.add_argument("--quality", type=int, default=DEFAULT_WEBP_QUALITY)
    parser.add_argument("--max-dimension", type=int, default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not args.root.is_dir():
        print(f"Directory not found: {args.root}")
        return 1

    candidates = sorted(
        p for p in args.root.rglob("*") if p.is_file() and p.suffix.lower() in CONVERTIBLE_EXTENSIONS
    )
    if not candidates:
        print(f"No convertible raster assets found under {args.root}.")
        return 0

    converted = 0
    saved_bytes = 0
    for src in candidates:
        if args.dry_run:
            result = convert_image_to_webp(
                src.read_bytes(),
                original_name=src.name,
                quality=args.quality,
                max_dimension=args.max_dimension,
            )
            if result.converted:
                converted += 1
                saved_bytes += result.saved_bytes
                print(f"[dry-run] {src} -> {src.with_suffix('.webp')} (saved {result.saved_bytes} B)")
            else:
                print(f"[dry-run] skip {src} (kept original)")
            continue

        out = convert_static_image_file(
            src,
            quality=args.quality,
            max_dimension=args.max_dimension,
        )
        if out is not None:
            delta = src.stat().st_size - out.stat().st_size
            converted += 1
            saved_bytes += delta
            print(f"converted {src} -> {out} (saved {delta} B)")
        else:
            print(f"skip {src} (kept original)")

    print(f"Done: {converted}/{len(candidates)} converted, {saved_bytes} B saved.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
