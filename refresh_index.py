#!/usr/bin/env python3
"""Daily index maintenance for Al-Maktaba.

Runs the vendored upstream harvest (harvest/harvest.py), validates the freshly
harvested site/data files (never accepting an empty or sharply shrunken index),
rebuilds catalog.sqlite atomically, and archives the new catalog snapshot to S3.

The live catalog is replaced only after validation and a successful build. On any
validation or harvest failure the existing /data/maktaba/catalog.sqlite is untouched.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Optional

REPO_ROOT = Path(__file__).resolve().parent
DEFAULT_DATA_DIR = REPO_ROOT / "site" / "data"
DEFAULT_CATALOG_OUT = Path("/data/maktaba/catalog.sqlite")
DEFAULT_BUCKET = "usmanghani-agentfs"
DEFAULT_PROFILE = "agentfs-s3"


def log(msg: str) -> None:
    print(f"[refresh] {msg}", flush=True)


def validate_data_dir(data_dir: Path, min_file_bytes: int = 1000) -> Dict[str, Any]:
    data_dir = Path(data_dir)
    meta_path = data_dir / "meta.json"
    if not meta_path.is_file():
        raise RuntimeError(f"missing {meta_path}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    languages = meta.get("languages")
    if not isinstance(languages, dict) or not languages:
        raise RuntimeError("meta.json has no languages")
    counts: Dict[str, int] = {}
    groups: Dict[str, int] = {}
    for lang, entry in languages.items():
        if not isinstance(entry, dict):
            raise RuntimeError(f"invalid language entry for {lang}")
        for name in (f"books-{lang}.json", f"books-{lang}-top.json"):
            path = data_dir / name
            if not path.is_file() or path.stat().st_size < min_file_bytes:
                raise RuntimeError(f"{path} is missing or too small")
        if not (data_dir / f"sections-{lang}.json").is_file():
            raise RuntimeError(f"missing {data_dir / f'sections-{lang}.json'}")
        try:
            counts[lang] = int(entry.get("count") or 0)
            groups[lang] = int(entry.get("group_count") or counts[lang])
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"invalid counts for {lang}: {exc}") from exc
    total = sum(counts.values())
    if total <= 0:
        raise RuntimeError("harvested index has zero records")
    return {
        "updated": meta.get("updated"),
        "counts": counts,
        "groups": groups,
        "total_records": total,
    }


def existing_catalog_counts(db_path: Path) -> Optional[Dict[str, int]]:
    path = Path(db_path)
    if not path.is_file():
        return None
    try:
        con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
        try:
            rows = con.execute("SELECT lang, COUNT(*) FROM books GROUP BY lang").fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    return {str(lang): int(n) for lang, n in rows}


def validate_no_shrink(
    previous: Dict[str, int], new_counts: Dict[str, int], min_ratio: float = 0.8
) -> None:
    for lang, was in previous.items():
        if not was:
            continue
        now = int(new_counts.get(lang, 0))
        if now < was * min_ratio:
            raise RuntimeError(
                f"{lang} catalogue shrank from {was} to {now} "
                f"(threshold {min_ratio:.0%}); keeping existing catalog"
            )
    prev_total = sum(int(v) for v in previous.values())
    new_total = sum(int(v) for v in new_counts.values())
    if prev_total and new_total < prev_total * min_ratio:
        raise RuntimeError(
            f"total catalogue shrank from {prev_total} to {new_total} "
            f"(threshold {min_ratio:.0%}); keeping existing catalog"
        )


def archive_to_s3(
    catalog_path: Path, meta_path: Path, bucket: str, profile: str, timeout: int = 600
) -> Dict[str, str]:
    uploaded: Dict[str, str] = {}
    pairs = [
        (catalog_path, "catalog/index/catalog.sqlite", "application/vnd.sqlite3"),
        (meta_path, "catalog/index/meta.json", "application/json"),
    ]
    for local, key, ctype in pairs:
        dest = f"s3://{bucket}/{key}"
        cmd = [
            "aws", "--profile", profile, "s3", "cp", str(local), dest,
            "--content-type", ctype, "--only-show-errors",
        ]
        log(f"uploading {local} -> {dest}")
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0:
            raise RuntimeError(
                f"aws s3 cp failed ({proc.returncode}): {(proc.stderr or proc.stdout)[:400]}"
            )
        uploaded[key] = dest
    return uploaded


def refresh_index(
    *,
    repo_dir: Path = REPO_ROOT,
    data_dir: Optional[Path] = None,
    catalog_out: Path = DEFAULT_CATALOG_OUT,
    skip_harvest: bool = False,
    skip_s3: bool = False,
    bucket: str = DEFAULT_BUCKET,
    profile: str = DEFAULT_PROFILE,
    min_shrink: float = 0.8,
    min_file_bytes: int = 1000,
    harvest_timeout: Optional[int] = 5400,
    harvest_env: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    repo_dir = Path(repo_dir)
    data_dir = Path(data_dir) if data_dir is not None else repo_dir / "site" / "data"
    catalog_out = Path(catalog_out)
    started = time.time()
    previous = existing_catalog_counts(catalog_out)
    harvest_ran = False
    if not skip_harvest:
        harvest_script = repo_dir / "harvest" / "harvest.py"
        if not harvest_script.is_file():
            raise RuntimeError(f"missing vendored harvest script: {harvest_script}")
        env = os.environ.copy()
        env.setdefault("USE_TELEGRAM", "1")
        # Rekhta's listing/WAF crawl can consume the whole daily window; use
        # cached Rekhta metadata on scheduled refreshes and run harvest.py
        # manually without this flag when updating Rekhta.
        env.setdefault("SKIP_REKHTA", "1")
        if harvest_env:
            env.update(harvest_env)
        log(f"running vendored harvest: {harvest_script}")
        proc = subprocess.run(
            [sys.executable, str(harvest_script)],
            cwd=str(repo_dir), env=env, timeout=harvest_timeout,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"harvest failed with exit code {proc.returncode}")
        harvest_ran = True

    new_data = validate_data_dir(data_dir, min_file_bytes=min_file_bytes)
    if previous is not None:
        validate_no_shrink(previous, new_data["counts"], min_shrink)

    if str(repo_dir) not in sys.path:
        sys.path.insert(0, str(repo_dir))
    import build_catalog as bc  # noqa: E402

    authors_csv: Optional[Path] = None
    for candidate in (data_dir / "authors.csv", repo_dir / "data" / "authors.csv"):
        if candidate.is_file():
            authors_csv = candidate
            break
    catalog_out.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = catalog_out.with_name(catalog_out.name + ".refresh.tmp")
    try:
        log(f"building catalog from {data_dir} -> {tmp_out}")
        built = bc.build_catalog(data_dir, tmp_out, authors_csv=authors_csv)
        built_counts = {str(k): int(v) for k, v in (built.get("languages") or {}).items()}
        if previous is not None:
            validate_no_shrink(previous, built_counts, min_shrink)
        if sum(built_counts.values()) <= 0:
            raise RuntimeError("built catalog has zero books")
        os.replace(tmp_out, catalog_out)
    finally:
        if tmp_out.exists():
            try:
                tmp_out.unlink()
            except OSError:
                pass

    uploaded: Dict[str, str] = {}
    if not skip_s3:
        uploaded = archive_to_s3(catalog_out, data_dir / "meta.json", bucket, profile)

    return {
        "ok": True,
        "harvest_ran": harvest_ran,
        "data_updated": new_data["updated"],
        "records": new_data["total_records"],
        "groups_by_lang": new_data["groups"],
        "previous_catalog": previous,
        "catalog_out": str(catalog_out),
        "catalog_size_bytes": catalog_out.stat().st_size,
        "built": built,
        "s3_archive": uploaded,
        "seconds": round(time.time() - started, 2),
    }


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo-dir", default=str(REPO_ROOT))
    parser.add_argument("--data-dir", default=None, help="default: <repo>/site/data")
    parser.add_argument("--catalog-out", default=str(DEFAULT_CATALOG_OUT))
    parser.add_argument("--skip-harvest", action="store_true", help="validate/build from existing site/data")
    parser.add_argument("--skip-s3", action="store_true", help="do not upload catalog snapshot to S3")
    parser.add_argument("--bucket", default=DEFAULT_BUCKET)
    parser.add_argument("--profile", default=DEFAULT_PROFILE)
    parser.add_argument("--min-shrink", type=float, default=0.8)
    parser.add_argument("--min-file-bytes", type=int, default=1000)
    parser.add_argument("--harvest-timeout", type=int, default=5400)
    args = parser.parse_args(argv)
    try:
        result = refresh_index(
            repo_dir=Path(args.repo_dir),
            data_dir=Path(args.data_dir) if args.data_dir else None,
            catalog_out=Path(args.catalog_out),
            skip_harvest=args.skip_harvest,
            skip_s3=args.skip_s3,
            bucket=args.bucket,
            profile=args.profile,
            min_shrink=args.min_shrink,
            min_file_bytes=args.min_file_bytes,
            harvest_timeout=args.harvest_timeout,
        )
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
