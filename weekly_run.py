#!/volume1/scripts/nas-organizer/.venv/bin/python3
"""
Weekly orchestrator: organize new photos & docs, find duplicates/screenshots,
then email an HTML report for review. Nothing is deleted until you run
confirm_deletions.py after reviewing the email.

Usage:
    python weekly_run.py [--config config.yaml] [--test-email]

--test-email  sends the report email without running any organization steps.
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import smtplib
import sys
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from io import BytesIO
from pathlib import Path

import yaml
from jinja2 import Template
from PIL import Image, UnidentifiedImageError

import deduplicate
import detect_screenshots
import organize_docs
import organize_photos

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger(__name__)

THUMBNAIL_SIZE = (160, 160)
MAX_THUMB_ITEMS = 40  # cap thumbnails in email to keep size reasonable


def load_config(path: str) -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def make_thumbnail_b64(path: str) -> str | None:
    try:
        with Image.open(path) as img:
            img.thumbnail(THUMBNAIL_SIZE)
            buf = BytesIO()
            img.convert("RGB").save(buf, format="JPEG", quality=70)
            return base64.b64encode(buf.getvalue()).decode()
    except (UnidentifiedImageError, Exception):
        return None


def load_pending(pending_path: Path) -> list[dict]:
    if pending_path.exists():
        with open(pending_path) as f:
            return json.load(f)
    return []


def build_report_data(pending: list[dict], photos_moved: int, docs_moved: int) -> dict:
    exact_dupes = [p for p in pending if p["reason"] == "exact_duplicate"]
    near_dupes  = [p for p in pending if p["reason"] == "near_duplicate"]
    screenshots = [p for p in pending if p["reason"] == "screenshot"]

    def size_mb(items: list[dict]) -> float:
        total = 0
        for item in items:
            try:
                total += Path(item["path"]).stat().st_size
            except Exception:
                pass
        return round(total / (1024 ** 2), 1)

    def with_thumbs(items: list[dict]) -> list[dict]:
        result = []
        for item in items[:MAX_THUMB_ITEMS]:
            thumb = make_thumbnail_b64(item["path"])
            result.append({**item, "thumb": thumb})
        return result

    return {
        "run_date": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "photos_moved": photos_moved,
        "docs_moved": docs_moved,
        "exact_dupes": with_thumbs(exact_dupes),
        "near_dupes": with_thumbs(near_dupes),
        "screenshots": with_thumbs(screenshots),
        "exact_dupes_count": len(exact_dupes),
        "near_dupes_count": len(near_dupes),
        "screenshots_count": len(screenshots),
        "exact_dupes_mb": size_mb(exact_dupes),
        "near_dupes_mb": size_mb(near_dupes),
        "screenshots_mb": size_mb(screenshots),
        "total_count": len(pending),
        "total_mb": size_mb(pending),
    }


def render_email(data: dict, template_path: Path) -> str:
    from jinja2 import Environment
    env = Environment()
    env.filters["basename"] = lambda p: Path(p).name
    with open(template_path) as f:
        template = env.from_string(f.read())
    return template.render(**data)


def send_email(html: str, cfg: dict, subject: str) -> None:
    email_cfg = cfg["email"]
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = email_cfg["sender"]
    msg["To"] = email_cfg["recipient"]
    msg.attach(MIMEText(html, "html"))

    with smtplib.SMTP(email_cfg["smtp_host"], email_cfg["smtp_port"]) as server:
        server.starttls()
        password = "".join(email_cfg["sender_password"].split())  # strip all whitespace
        server.login(email_cfg["sender"], password)
        server.sendmail(email_cfg["sender"], email_cfg["recipient"], msg.as_string())

    log.info("Email sent to %s", email_cfg["recipient"])


def write_run_id(scripts_dir: Path) -> None:
    run_id_path = scripts_dir / "last_run.txt"
    with open(run_id_path, "w") as f:
        f.write(datetime.now().isoformat())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument(
        "--test-email",
        action="store_true",
        help="Send report email using existing pending_deletions.json without running organization",
    )
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    nas = cfg["nas"]
    scripts_dir = Path(nas["scripts_dir"])
    pending_path = scripts_dir / "pending_deletions.json"
    template_path = Path(__file__).parent / "report_template.html"

    photos_moved = 0
    docs_moved = 0

    if not args.test_email:
        # Clear pending from previous run so each week starts fresh
        if pending_path.exists():
            pending_path.unlink()

        # 1. Organize new photos
        log.info("=== Organizing photos ===")
        organize_photos.main(["--config", args.config])

        # 2. Organize new documents
        log.info("=== Organizing documents ===")
        organize_docs.main(["--config", args.config])

        # 3. Deduplicate entire photo library
        log.info("=== Finding duplicates ===")
        deduplicate.main(["--config", args.config])

        # 4. Detect screenshots
        log.info("=== Detecting screenshots ===")
        detect_screenshots.main(["--config", args.config])

        write_run_id(scripts_dir)

    # 5. Build and send report
    pending = load_pending(pending_path)
    data = build_report_data(pending, photos_moved, docs_moved)

    html = render_email(data, template_path)

    subject = (
        f"[NAS Weekly] {data['total_count']} items pending review "
        f"({data['total_mb']} MB recoverable) — {data['run_date']}"
    )

    send_email(html, cfg, subject)

    log.info(
        "Weekly run complete. %d items in pending_deletions.json. "
        "Review the email then run: python confirm_deletions.py --run",
        len(pending),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
