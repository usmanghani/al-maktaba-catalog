#!/usr/bin/env python3.12
"""Generate daily Al-Maktaba podcast episodes.

Examples:
    python3.12 generate_podcast.py --lang ur --gender male
    python3.12 generate_podcast.py --all --base-url https://example.trycloudflare.com
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from maktaba import tts  # noqa: E402
from maktaba.catalog import Catalog  # noqa: E402
from maktaba.library import Library  # noqa: E402
from maktaba.podcast import (  # noqa: E402
    DEFAULT_AUDIO_DIR,
    episode_path,
    generate_daily_episode,
)

DEFAULT_CATALOG_DB = "/data/maktaba/catalog.sqlite"
DEFAULT_LIBRARY_DB = "/data/maktaba/library.sqlite"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Generate Al-Maktaba daily podcast episodes.")
    parser.add_argument("--lang", choices=sorted(tts.VOICE_CATALOG), help="language code (default: ur)")
    parser.add_argument("--gender", choices=("male", "female"), help="voice gender (default: male)")
    parser.add_argument("--all", action="store_true", help="generate for every language and gender")
    parser.add_argument("--date", help="date in YYYY-MM-DD (default: today UTC)")
    parser.add_argument("--base-dir", default=DEFAULT_AUDIO_DIR, help=f"audio output directory (default: {DEFAULT_AUDIO_DIR})")
    parser.add_argument("--base-url", default="", help="public base URL used in metadata URLs")
    parser.add_argument("--catalog", default=DEFAULT_CATALOG_DB, help=f"catalog sqlite path (default: {DEFAULT_CATALOG_DB})")
    parser.add_argument("--library", default=DEFAULT_LIBRARY_DB, help=f"library sqlite path (default: {DEFAULT_LIBRARY_DB})")
    parser.add_argument("--skip-if-exists", action="store_true", help="skip episodes whose MP3 already exists")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.all:
        combos: List[Tuple[str, str]] = [
            (lang, gender) for lang in sorted(tts.VOICE_CATALOG) for gender in ("male", "female")
        ]
    else:
        combos = [(args.lang or "ur", args.gender or "male")]

    try:
        catalog = Catalog(args.catalog)
    except (FileNotFoundError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    library = Library(args.library)

    exit_code = 0
    for lang, gender in combos:
        try:
            target = episode_path(lang, gender, args.date, args.base_dir)
            if args.skip_if_exists and target.exists():
                print(
                    json.dumps({"skipped": True, "lang": lang, "gender": gender, "audio_file": str(target)}, ensure_ascii=False),
                    flush=True,
                )
                continue
            metadata = generate_daily_episode(
                catalog,
                library,
                lang,
                gender,
                base_dir=args.base_dir,
                date_str=args.date,
                base_url=args.base_url,
            )
            print(json.dumps(metadata, ensure_ascii=False), flush=True)
        except Exception as exc:  # keep generating the other combos on failure
            exit_code = 1
            print(f"error: {lang}/{gender}: {exc}", file=sys.stderr, flush=True)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
