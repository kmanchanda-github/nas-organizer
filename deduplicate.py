#!/volume1/scripts/nas-organizer/.venv/bin/python3
"""
Find duplicate photos in the organized Photos library.

Phase 1 — exact duplicates: group by MD5 hash.
Phase 2 — near-duplicates:  group by perceptual hash (imagehash.phash) within threshold.

Writes findings to pending_deletions.json (does NOT delete anything).

Usage:
    python deduplicate.py [--dry-run] [--config config.yaml] [TARGET_DIR]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
from collections import defaultdict
from pathlib import Path

import imagehash
import yaml
from PIL import Image, UnidentifiedImageError

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger(__name__)

PHASH_EXTENSIONS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".tiff", ".tif", ".bmp", ".webp"}


def load_config(path: str) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def photo_extensions(cfg: dict) -> set[str]:
    return {e.lower() for e in cfg.get("photo_extensions", [])}


def md5(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def image_resolution(path: Path) -> int:
    """Return pixel count (width × height), or 0 on failure."""
    try:
        with Image.open(path) as img:
            w, h = img.size
            return w * h
    except Exception:
        return 0


def pick_keeper(paths: list[Path], strategy: str) -> Path:
    if strategy == "highest_resolution":
        return max(paths, key=image_resolution)
    if strategy == "largest_file":
        return max(paths, key=lambda p: p.stat().st_size)
    # oldest_file
    return min(paths, key=lambda p: p.stat().st_mtime)


def find_exact_duplicates(
    root: Path, extensions: set[str], strategy: str
) -> list[dict]:
    """Group files by MD5; return deletion candidates (all but keeper)."""
    by_hash: dict[str, list[Path]] = defaultdict(list)
    for dirpath, _, filenames in os.walk(root):
        for name in filenames:
            p = Path(dirpath) / name
            if p.suffix.lower() in extensions:
                by_hash[md5(p)].append(p)

    deletions = []
    for file_hash, group in by_hash.items():
        if len(group) < 2:
            continue
        keeper = pick_keeper(group, strategy)
        for p in group:
            if p != keeper:
                deletions.append({
                    "path": str(p),
                    "reason": "exact_duplicate",
                    "kept_file": str(keeper),
                    "md5": file_hash,
                })
    log.info("Exact duplicates: %d groups → %d files to remove", sum(1 for g in by_hash.values() if len(g) > 1), len(deletions))
    return deletions


def find_near_duplicates(
    root: Path, threshold: int, strategy: str
) -> list[dict]:
    """Group JPEGs/PNGs by perceptual hash within Hamming distance <= threshold."""
    hashes: list[tuple[imagehash.ImageHash, Path]] = []

    for dirpath, _, filenames in os.walk(root):
        for name in filenames:
            p = Path(dirpath) / name
            if p.suffix.lower() not in PHASH_EXTENSIONS:
                continue
            try:
                with Image.open(p) as img:
                    hashes.append((imagehash.phash(img), p))
            except (UnidentifiedImageError, Exception):
                pass

    log.info("Computing perceptual hashes for %d images…", len(hashes))

    visited: set[int] = set()
    clusters: list[list[Path]] = []

    for i, (h_i, p_i) in enumerate(hashes):
        if i in visited:
            continue
        cluster = [p_i]
        for j, (h_j, p_j) in enumerate(hashes):
            if j <= i or j in visited:
                continue
            if h_i - h_j <= threshold:
                cluster.append(p_j)
                visited.add(j)
        if len(cluster) > 1:
            visited.add(i)
            clusters.append(cluster)

    deletions = []
    for cluster in clusters:
        keeper = pick_keeper(cluster, strategy)
        for p in cluster:
            if p != keeper:
                deletions.append({
                    "path": str(p),
                    "reason": "near_duplicate",
                    "kept_file": str(keeper),
                })

    log.info("Near-duplicate clusters: %d → %d files to remove", len(clusters), len(deletions))
    return deletions


def load_pending(pending_path: Path) -> list[dict]:
    if pending_path.exists():
        with open(pending_path) as f:
            return json.load(f)
    return []


def save_pending(pending_path: Path, items: list[dict]) -> None:
    with open(pending_path, "w") as f:
        json.dump(items, f, indent=2)
    log.info("Wrote %d pending deletions to %s", len(items), pending_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Print findings without writing pending_deletions.json")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("target", nargs="?", help="Directory to scan (default: nas.photos_root)")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    nas = cfg["nas"]
    dedup_cfg = cfg.get("dedup", {})
    threshold = int(dedup_cfg.get("hash_threshold", 8))
    strategy = dedup_cfg.get("keep_strategy", "highest_resolution")

    root = Path(args.target) if args.target else Path(nas["photos_root"])
    pending_path = Path(nas["scripts_dir"]) / "pending_deletions.json"

    extensions = photo_extensions(cfg)

    exact = find_exact_duplicates(root, extensions, strategy)
    near = find_near_duplicates(root, threshold, strategy)

    all_deletions = exact + near
    # Deduplicate by path (near-dup may overlap exact-dup results)
    seen: set[str] = set()
    unique: list[dict] = []
    for item in all_deletions:
        if item["path"] not in seen:
            seen.add(item["path"])
            unique.append(item)

    log.info("Total unique files flagged for deletion: %d", len(unique))

    if args.dry_run:
        for item in unique:
            print(f"  [{item['reason']}] {item['path']}  (keep: {item['kept_file']})")
        return 0

    existing = load_pending(pending_path)
    existing_paths = {e["path"] for e in existing}
    merged = existing + [i for i in unique if i["path"] not in existing_paths]
    save_pending(pending_path, merged)
    return 0


if __name__ == "__main__":
    sys.exit(main())
