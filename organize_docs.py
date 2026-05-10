#!/volume1/scripts/nas-organizer/.venv/bin/python3
"""
Organize documents into Documents/YYYY/TYPE/ using file metadata dates.
Skips files that are exact MD5 duplicates of an already-organized copy.

Supported types: PDF, Word, Spreadsheet, Presentation, Text, Other

Usage:
    python organize_docs.py [--dry-run] [--config config.yaml] [SOURCE_DIR ...]
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

import yaml

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger(__name__)

DOC_TYPES: dict[str, set[str]] = {
    "PDF":          {".pdf"},
    "Word":         {".doc", ".docx", ".odt", ".rtf"},
    "Spreadsheet":  {".xls", ".xlsx", ".ods", ".csv"},
    "Presentation": {".ppt", ".pptx", ".odp", ".key"},
    "Text":         {".txt", ".md", ".markdown", ".rst"},
    "Image":        {".jpg", ".jpeg", ".png", ".heic", ".gif", ".tiff", ".bmp"},
}

EXT_TO_TYPE: dict[str, str] = {
    ext: doc_type
    for doc_type, exts in DOC_TYPES.items()
    for ext in exts
}

ALL_DOC_EXTENSIONS: set[str] = set(EXT_TO_TYPE)


def load_config(path: str) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def md5(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def doc_date(path: Path) -> tuple[datetime, str]:
    """Extract creation date from document metadata; fall back to mtime."""
    ext = path.suffix.lower()

    if ext == ".pdf":
        try:
            from pypdf import PdfReader
            reader = PdfReader(str(path))
            info = reader.metadata
            if info and info.creation_date:
                return info.creation_date.replace(tzinfo=None), "pdf_metadata"
        except Exception:
            pass

    if ext in {".doc", ".docx"}:
        try:
            from docx import Document
            doc = Document(str(path))
            cp = doc.core_properties.created
            if cp:
                return cp.replace(tzinfo=None), "docx_metadata"
        except Exception:
            pass

    mtime = datetime.fromtimestamp(path.stat().st_mtime)
    return mtime, "mtime"


def dest_path(docs_root: Path, src: Path, year: int, doc_type: str) -> Path:
    folder = docs_root / str(year) / doc_type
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


def identical_exists(dest: Path, src_hash: str) -> bool:
    """True if a file with the same MD5 already exists in dest's folder."""
    folder = dest.parent
    if not folder.exists():
        return False
    for sibling in folder.iterdir():
        if sibling.is_file():
            try:
                if md5(sibling) == src_hash:
                    return True
            except Exception:
                pass
    return False


def organize_directory(
    source: Path,
    docs_root: Path,
    dry_run: bool,
    stats: dict,
) -> None:
    for dirpath, _, filenames in os.walk(source):
        for name in filenames:
            src = Path(dirpath) / name
            ext = src.suffix.lower()
            if ext not in ALL_DOC_EXTENSIONS:
                continue

            dt, date_source = doc_date(src)
            doc_type = EXT_TO_TYPE.get(ext, "Other")
            dst = dest_path(docs_root, src, dt.year, doc_type)

            src_hash = md5(src)
            if identical_exists(dst, src_hash):
                log.info("SKIP (duplicate) %s", src)
                stats["skipped"] += 1
                continue

            log.info(
                "%s %s → %s  [%s, %s]",
                "DRY-RUN" if dry_run else "MOVE",
                src,
                dst,
                doc_type,
                date_source,
            )
            stats["moved"] += 1

            if not dry_run:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("sources", nargs="*")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    nas = cfg["nas"]
    docs_root = Path(nas["docs_root"])

    sources = [Path(s) for s in args.sources] if args.sources else [
        Path(nas["staging_docs"]),
    ]

    stats = {"moved": 0, "skipped": 0}
    for src_dir in sources:
        if not src_dir.exists():
            log.warning("Source directory does not exist: %s", src_dir)
            continue
        log.info("Scanning %s", src_dir)
        organize_directory(src_dir, docs_root, args.dry_run, stats)

    log.info(
        "Done. %s=%d  Skipped=%d",
        "Would move" if args.dry_run else "Moved",
        stats["moved"],
        stats["skipped"],
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
