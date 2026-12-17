#!/usr/bin/env python3
"""Shrink oversized photos so the mirrored site fits GitHub Pages' 1 GB limit.

Any JPEG over 1 MB whose longest side is over MAX_SIDE pixels is resized to
MAX_SIDE on its longest side and re-saved at QUALITY. EXIF orientation is
applied to the pixels first, so photos display the same way as before.

Usage: python3 tools/optimize_images.py docs
"""
import os
import sys

from PIL import Image, ImageOps

MAX_SIDE = 1920
QUALITY = 85
MIN_BYTES = 1_000_000


def main(root):
    before = after = count = 0
    for dirpath, _, files in os.walk(root):
        for name in files:
            if not name.lower().endswith((".jpg", ".jpeg")):
                continue
            path = os.path.join(dirpath, name)
            size = os.path.getsize(path)
            if size < MIN_BYTES:
                continue
            try:
                with Image.open(path) as im:
                    if max(im.size) <= MAX_SIDE:
                        continue
                    im = ImageOps.exif_transpose(im)
                    im.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
                    if im.mode not in ("RGB", "L"):
                        im = im.convert("RGB")
                    tmp = path + ".tmp"
                    im.save(tmp, "JPEG", quality=QUALITY, optimize=True, progressive=True)
            except Exception as e:  # leave unreadable files untouched
                print(f"skip {path}: {e}")
                continue
            new = os.path.getsize(tmp)
            if new < size:
                os.replace(tmp, path)
                before, after, count = before + size, after + new, count + 1
            else:
                os.remove(tmp)
    print(f"Resized {count} images: {before / 2**20:.0f} MB -> {after / 2**20:.0f} MB")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "docs")
