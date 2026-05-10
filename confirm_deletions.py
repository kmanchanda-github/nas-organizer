#!/volume1/scripts/nas-organizer/.venv/bin/python3
"""
Execute approved deletions from pending_deletions.json.
Files are MOVED to /volume1/Trash/YYYY-MM-DD/ (not hard-deleted).
Trash is auto-purged after 30 days on the next run.

Usage:
    python confirm_deletions.py --dry-run
    python confirm_deletions.py --run
    python confirm_deletions.py --run --skip-type screenshots
    python confirm_deletions.py --run --skip-type near_duplicate
    python confirm_deletions.py --purge-trash    # manually purge files older than 30 days
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

import yaml

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger(__name__)

TRASH_RETENTION_DAYS = 30


def load_config(path: str) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def load_pending(pending_path: Path) -> list[dict]:
    if not pending_path.exists():
        log.warning("No pending_deletions.json found at %s", pending_path)
        return []
    with open(pending_path) as f:
        return json.load(f)


def move_to_trash(src: Path, trash_root: Path, today: str) -> bool:
    dest_dir = trash_root / today
    dest = dest_dir / src.name
    # Avoid collision in trash
    if dest.exists():
        stem, suffix = src.stem, src.suffix
        i = 1
        while dest.exists():
            dest = dest_dir / f"{stem}_{i}{suffix}"
            i += 1
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))
        log.info("TRASHED %s → %s", src, dest)
        return True
    except Exception as exc:
        log.error("Failed to move %s: %s", src, exc)
        return False


def purge_old_trash(trash_root: Path, retention_days: int) -> None:
    cutoff = datetime.now() - timedelta(days=retention_days)
    if not trash_root.exists():
        return
    for day_dir in sorted(trash_root.iterdir()):
        if not day_dir.is_dir():
            continue
        try:
            day_dt = datetime.strptime(day_dir.name, "%Y-%m-%d")
        except ValueError:
            continue
        if day_dt < cutoff:
            log.info("Purging old trash: %s", day_dir)
            shutil.rmtree(str(day_dir))


def write_log(log_path: Path, entries: list[dict], today: str) -> None:
    with open(log_path, "a") as f:
        for e in entries:
            f.write(f"{today}\t{e['reason']}\t{e['path']}\t{e.get('kept_file', '')}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dry-run", action="store_true", help="Preview without moving anything")
    group.add_argument("--run",     action="store_true", help="Execute deletions")
    group.add_argument("--purge-trash", action="store_true", help=f"Purge trash older than {TRASH_RETENTION_DAYS} days")
    parser.add_argument(
        "--skip-type",
        choices=["screenshots", "exact_duplicate", "near_duplicate"],
        action="append",
        default=[],
        dest="skip_types",
        help="Skip items of this type (can be specified multiple times)",
    )
    parser.add_argument("--config", default="config.yaml")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    nas = cfg["nas"]
    scripts_dir = Path(nas["scripts_dir"])
    pending_path = scripts_dir / "pending_deletions.json"
    trash_root = Path(nas["trash_dir"])
    log_path = scripts_dir / "deletions.log"
    today = datetime.now().strftime("%Y-%m-%d")

    if args.purge_trash:
        purge_old_trash(trash_root, TRASH_RETENTION_DAYS)
        return 0

    pending = load_pending(pending_path)
    if not pending:
        log.info("Nothing pending. Run weekly_run.py first.")
        return 0

    # Normalise skip_types: "screenshots" → "screenshot" for consistency
    skip_set = set()
    for t in args.skip_types:
        skip_set.add(t.rstrip("s"))  # screenshots → screenshot

    to_process = [p for p in pending if p["reason"] not in skip_set]
    to_keep    = [p for p in pending if p["reason"] in skip_set]

    log.info(
        "Pending: %d total | Processing: %d | Skipping: %d (%s)",
        len(pending),
        len(to_process),
        len(to_keep),
        ", ".join(args.skip_types) or "none",
    )

    if args.dry_run:
        print(f"\n{'='*70}")
        print(f"DRY RUN — {len(to_process)} files would be moved to trash")
        print(f"{'='*70}")
        for item in to_process:
            p = Path(item["path"])
            size_kb = round(p.stat().st_size / 1024) if p.exists() else 0
            print(f"  [{item['reason']:16s}] {p.name:40s} ({size_kb} KB)")
            if item.get("kept_file"):
                print(f"    → keep: {item['kept_file']}")
        total_mb = sum(
            Path(i["path"]).stat().st_size for i in to_process
            if Path(i["path"]).exists()
        ) / (1024 ** 2)
        print(f"\nTotal space recoverable: {total_mb:.1f} MB")
        return 0

    # Execute
    moved_log: list[dict] = []
    failed: list[str] = []

    for item in to_process:
        src = Path(item["path"])
        if not src.exists():
            log.warning("Already gone: %s", src)
            continue
        if move_to_trash(src, trash_root, today):
            moved_log.append(item)
        else:
            failed.append(str(src))

    write_log(log_path, moved_log, today)

    # Rewrite pending with only the skipped items
    with open(pending_path, "w") as f:
        json.dump(to_keep, f, indent=2)

    log.info(
        "Done. Moved: %d | Failed: %d | Remaining in pending: %d",
        len(moved_log),
        len(failed),
        len(to_keep),
    )

    # Auto-purge old trash while we're at it
    purge_old_trash(trash_root, TRASH_RETENTION_DAYS)

    if failed:
        log.error("Failed to move %d files:", len(failed))
        for f in failed:
            log.error("  %s", f)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
