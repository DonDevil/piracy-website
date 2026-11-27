#!/usr/bin/env python3
"""Index MEDIA_ROOT into SQLite (read-only on the media). Usage: python scripts/scan_media.py [--no-posters]"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.config import ConfigError, load_settings  # noqa: E402
from backend.database import Database  # noqa: E402
from backend.services.media_scanner import MediaScanner  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--no-posters", action="store_true", help="skip thumbnail generation")
    ap.add_argument("--posters-only", action="store_true", help="only generate missing posters")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"Configuration error:\n{exc}", file=sys.stderr)
        return 2
    db = Database(settings.database_path)
    db.init_schema()
    scanner = MediaScanner(settings, db)
    if args.posters_only:
        print(f"posters refreshed: {scanner.generate_missing_posters()}")
        return 0
    res = scanner.scan(generate_posters=not args.no_posters)
    print(json.dumps({k: v for k, v in res.as_dict().items()}, indent=2))
    total = db.scalar("SELECT COUNT(*) FROM movies")
    avail = db.scalar("SELECT COUNT(*) FROM movies WHERE available=1")
    print(f"movies in database: {total} ({avail} available) - database: {settings.database_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
