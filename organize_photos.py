#!/volume1/scripts/nas-organizer/.venv/bin/python3
"""
Organize photos into Photos/YYYY/MM-MonthName/ using EXIF DateTimeOriginal.
Falls back to PIL EXIF, then birthtime/mtime when no EXIF date is present.

Skips: screenshots, icons, small files, tiny images, app GIF assets.
Copies by default (originals stay in place); set copy_instead_of_move: false to move.

Usage:
    python organize_photos.py [--dry-run] [--config config.yaml] [SOURCE_DIR ...]

If no SOURCE_DIR is given, uses nas.staging_photos and nas.iphone_photos from config.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

import exifread
import yaml
from PIL import Image, UnidentifiedImageError

MONTH_NAMES = {
    1: "01-January", 2: "02-February", 3: "03-March", 4: "04-April",
    5: "05-May", 6: "06-June", 7: "07-July", 8: "08-August",
    9: "09-September", 10: "10-October", 11: "11-November", 12: "12-December",
}

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger(__name__)
logging.getLogger("exifread").setLevel(logging.CRITICAL)  # suppress "File format not recognized"


def load_config(path: str) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def photo_extensions(cfg: dict) -> set:
    return {e.lower() for e in cfg.get("photo_extensions", [])}


def build_skip_patterns(cfg: dict) -> list:
    raw = cfg.get("organize", {}).get("skip_filename_patterns", [])
    return [re.compile(p, re.IGNORECASE) for p in raw]


def exif_date(path: Path) -> datetime | None:
    """Try exifread (full scan), then PIL fallback for JPEG EXIF."""
    # Read all tags — stop_tag can bail before DateTimeOriginal in some iPhone JPEGs
    try:
        with open(path, "rb") as f:
            tags = exifread.process_file(f, details=False, logger=logging.getLogger("exifread.tags"))
        for tag_name in ("EXIF DateTimeOriginal", "EXIF DateTimeDigitized", "Image DateTime"):
            tag = tags.get(tag_name)
            if tag:
                return datetime.strptime(str(tag), "%Y:%m:%d %H:%M:%S")
    except Exception:
        pass

    # PIL fallback — covers cases where exifread can't parse the EXIF block
    try:
        with Image.open(path) as img:
            raw = img._getexif()  # noqa: SLF001
            if raw:
                # 36867=DateTimeOriginal, 36868=DateTimeDigitized, 306=DateTime
                for tag_id in (36867, 36868, 306):
                    dt_str = raw.get(tag_id)
                    if dt_str:
                        return datetime.strptime(dt_str, "%Y:%m:%d %H:%M:%S")
    except Exception:
        pass

    return None


def file_date(path: Path) -> tuple:
    """Return best available filesystem date with source label.
    Uses birthtime (true creation) on macOS; falls back to mtime on Linux/Synology."""
    stat = path.stat()
    birthtime = getattr(stat, "st_birthtime", None)
    if birthtime:
        return datetime.fromtimestamp(birthtime), "birthtime"
    return datetime.fromtimestamp(stat.st_mtime), "mtime"


def photo_date(path: Path) -> tuple:
    dt = exif_date(path)
    if dt:
        return dt, "exif"
    return file_date(path)


def image_dimensions(path: Path) -> tuple | None:
    try:
        with Image.open(path) as img:
            return img.size  # (width, height)
    except (UnidentifiedImageError, Exception):
        return None


def should_skip(path: Path, cfg: dict, skip_patterns: list) -> tuple:
    """Return (True, reason) if the file should be excluded, else (False, '')."""
    organize_cfg = cfg.get("organize", {})

    # Filename pattern check (screenshots, icons, thumbnails, etc.)
    for pattern in skip_patterns:
        if pattern.search(path.name):
            return True, f"filename matches '{pattern.pattern}'"

    # File size check
    min_kb = organize_cfg.get("min_file_size_kb", 100)
    size_kb = path.stat().st_size / 1024
    if size_kb < min_kb:
        return True, f"too small ({size_kb:.0f} KB < {min_kb} KB)"

    # Image dimension check (only for image formats, not video)
    video_exts = {".mp4", ".mov", ".m4v", ".avi", ".mkv"}
    if path.suffix.lower() not in video_exts:
        min_dim = organize_cfg.get("min_dimension_px", 400)
        dims = image_dimensions(path)
        if dims is not None:
            longest = max(dims)
            if longest < min_dim:
                return True, f"too small ({dims[0]}×{dims[1]} px, min {min_dim} px)"

    return False, ""


def dest_path(photos_root: Path, src: Path, dt: datetime) -> Path:
    folder = photos_root / str(dt.year) / MONTH_NAMES[dt.month]
    candidate = folder / src.name
    if not candidate.exists():
        return candidate
    stem, suffix = src.stem, src.suffix
    i = 1
    while True:
        candidate = folder / f"{stem}_{i}{suffix}"
        if not candidate.exists():
            return candidate
        i += 1


def md5(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def build_dest_hash_cache(photos_root: Path, extensions: set) -> dict:
    """Pre-scan destination tree once and return {folder_path: set_of_md5}."""
    log.info("Building destination hash cache (one-time scan)…")
    cache: dict = {}
    if not photos_root.exists():
        return cache
    for dirpath, _, filenames in os.walk(photos_root):
        folder = Path(dirpath)
        hashes: set = set()
        for name in filenames:
            p = folder / name
            if p.suffix.lower() in extensions:
                try:
                    hashes.add(md5(p))
                except Exception:
                    pass
        if hashes:
            cache[folder] = hashes
    log.info("Cache built: %d destination folders indexed.", len(cache))
    return cache


def already_exists(dest: Path, src_hash: str, cache: dict) -> bool:
    """True if src_hash already exists in dest's folder per the cache."""
    return src_hash in cache.get(dest.parent, set())


def organize_directory(
    source: Path,
    photos_root: Path,
    extensions: set,
    cfg: dict,
    skip_patterns: list,
    dry_run: bool,
    copy_mode: bool,
    stats: dict,
    cache: dict,
) -> None:
    action_label = "COPY" if copy_mode else "MOVE"

    for dirpath, _, filenames in os.walk(source):
        for name in filenames:
            src = Path(dirpath) / name
            if src.suffix.lower() not in extensions:
                continue

            skip, reason = should_skip(src, cfg, skip_patterns)
            if skip:
                log.debug("SKIP (%s) %s", reason, src)
                stats["skipped"] += 1
                continue

            src_hash = md5(src)
            dt, date_source = photo_date(src)
            dst = dest_path(photos_root, src, dt)

            if already_exists(dst, src_hash, cache):
                log.info("SKIP (duplicate) %s", src)
                stats["skipped"] += 1
                continue

            log.info(
                "%s %s → %s  [date: %s, from: %s]",
                "DRY-RUN" if dry_run else action_label,
                src,
                dst,
                dt.strftime("%Y-%m-%d"),
                date_source,
            )
            stats["copied"] += 1

            if not dry_run:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if copy_mode:
                    shutil.copy2(str(src), str(dst))
                else:
                    shutil.move(str(src), str(dst))
                # Keep cache current so subsequent files in this run benefit
                cache.setdefault(dst.parent, set()).add(src_hash)


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Print actions without touching files")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("sources", nargs="*", help="Source directories to scan")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    nas = cfg["nas"]
    photos_root = Path(nas["photos_root"])
    extensions = photo_extensions(cfg)
    skip_patterns = build_skip_patterns(cfg)
    copy_mode = cfg.get("organize", {}).get("copy_instead_of_move", True)

    sources = [Path(s) for s in args.sources] if args.sources else [
        Path(nas["staging_photos"]),
        Path(nas["iphone_photos"]),
    ]

    cache = build_dest_hash_cache(photos_root, extensions)

    stats = {"copied": 0, "skipped": 0}
    for src_dir in sources:
        if not src_dir.exists():
            log.warning("Source directory does not exist: %s", src_dir)
            continue
        log.info("Scanning %s", src_dir)
        organize_directory(src_dir, photos_root, extensions, cfg, skip_patterns, args.dry_run, copy_mode, stats, cache)

    action_word = "Would copy" if args.dry_run else ("Copied" if copy_mode else "Moved")
    log.info("Done. %s=%d  Skipped=%d", action_word, stats["copied"], stats["skipped"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
