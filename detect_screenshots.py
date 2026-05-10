#!/volume1/scripts/nas-organizer/.venv/bin/python3
"""
Detect screenshots in the Photos library and append them to pending_deletions.json.

Detection criteria (any one match = screenshot):
  1. Filename starts with "Screenshot" or contains "_screenshot" (case-insensitive)
  2. Image dimensions match known iOS / macOS screenshot resolutions
  3. No EXIF camera Make/Model tag (no camera = not a real photo)

Usage:
    python detect_screenshots.py [--dry-run] [--config config.yaml] [TARGET_DIR]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from pathlib import Path

import exifread
import yaml
from PIL import Image, UnidentifiedImageError

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger(__name__)

SCREENSHOT_NAME_RE = re.compile(r"(^screenshot|_screenshot)", re.IGNORECASE)
CHECKABLE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".bmp", ".tiff", ".tif", ".webp"}


def load_config(path: str) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def screenshot_dimensions(cfg: dict) -> set[tuple[int, int]]:
    return {tuple(pair) for pair in cfg.get("screenshot_dimensions", [])}


def has_camera_exif(path: Path) -> bool:
    """Return True if the file has camera Make or Model EXIF tags."""
    try:
        with open(path, "rb") as f:
            tags = exifread.process_file(f, stop_tag="Image Model", details=False)
        return bool(tags.get("Image Make") or tags.get("Image Model"))
    except Exception:
        return False


def image_size(path: Path) -> tuple[int, int] | None:
    try:
        with Image.open(path) as img:
            return img.size  # (width, height)
    except (UnidentifiedImageError, Exception):
        return None


def is_screenshot(path: Path, known_dims: set[tuple[int, int]]) -> tuple[bool, str]:
    name = path.name
    if SCREENSHOT_NAME_RE.search(name):
        return True, "filename_pattern"

    if path.suffix.lower() not in CHECKABLE_EXTENSIONS:
        return False, ""

    size = image_size(path)
    if size and (size in known_dims or (size[1], size[0]) in known_dims):
        return True, "screenshot_dimensions"

    if size and not has_camera_exif(path):
        # Only flag as screenshot if dimensions are suspiciously "screen-like"
        # (portrait or landscape, aspect ratio between 1.5 and 2.4)
        w, h = size
        ratio = max(w, h) / max(min(w, h), 1)
        if 1.5 <= ratio <= 2.4:
            return True, "no_camera_exif"

    return False, ""


def load_pending(pending_path: Path) -> list[dict]:
    if pending_path.exists():
        with open(pending_path) as f:
            return json.load(f)
    return []


def save_pending(pending_path: Path, items: list[dict]) -> None:
    with open(pending_path, "w") as f:
        json.dump(items, f, indent=2)


def photo_extensions(cfg: dict) -> set[str]:
    return {e.lower() for e in cfg.get("photo_extensions", [])}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("target", nargs="?")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    nas = cfg["nas"]
    root = Path(args.target) if args.target else Path(nas["photos_root"])
    pending_path = Path(nas["scripts_dir"]) / "pending_deletions.json"
    known_dims = screenshot_dimensions(cfg)
    extensions = photo_extensions(cfg)

    found: list[dict] = []
    for dirpath, _, filenames in os.walk(root):
        for name in filenames:
            p = Path(dirpath) / name
            if p.suffix.lower() not in extensions:
                continue
            flagged, reason = is_screenshot(p, known_dims)
            if flagged:
                log.info("SCREENSHOT [%s] %s", reason, p)
                found.append({"path": str(p), "reason": "screenshot", "detail": reason})

    log.info("Screenshots detected: %d", len(found))

    if args.dry_run:
        return 0

    existing = load_pending(pending_path)
    existing_paths = {e["path"] for e in existing}
    merged = existing + [i for i in found if i["path"] not in existing_paths]
    save_pending(pending_path, merged)
    log.info("Updated %s (%d total pending)", pending_path, len(merged))
    return 0


if __name__ == "__main__":
    sys.exit(main())
