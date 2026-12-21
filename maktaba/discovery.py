"""Lightweight discovery connectors for planned external sources.

A ``discover`` queue task probes one source's public metadata/API endpoints, writes a
small discovery manifest to s3://<bucket>/sources/<source>/discovery.json (and
/data/maktaba/discovery/<source>.json), and returns a summary. These probes are
deliberately bounded (single requests, capped bytes) and do not bypass access controls.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
SOURCE_REGISTRY = ROOT / "sources.json"
USER_AGENT = "MaktabaCatalogDiscovery/1.0 (https://github.com/usmanghani/al-maktaba-catalog)"
LOCAL_DISCOVERY_DIR = Path("/data/maktaba/discovery")


def _http_get(url: str, timeout: float = 15.0, max_bytes: int = 512_000) -> Dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            ctype = resp.headers.get("Content-Type", "")
            data = resp.read(max_bytes + 1)
            truncated = len(data) > max_bytes
            data = data[:max_bytes]
            return {
                "ok": 200 <= int(status) < 400,
                "status": int(status),
                "url": resp.geturl(),
                "content_type": ctype,
                "bytes": len(data),
                "truncated": truncated,
                "body": data,
                "sha256": hashlib.sha256(data).hexdigest(),
            }
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = exc.read(4096)
        except Exception:
            pass
        return {
            "ok": False, "status": exc.code, "url": url, "content_type": "",
            "bytes": len(body), "truncated": False, "body": body,
            "sha256": hashlib.sha256(body).hexdigest(), "error": f"HTTPError {exc.code}",
        }
    except Exception as exc:
        return {
            "ok": False, "status": None, "url": url, "content_type": "",
            "bytes": 0, "truncated": False, "body": b"", "sha256": "",
            "error": f"{type(exc).__name__}: {exc}",
        }


def _decode_json(body: bytes) -> Any:
    return json.loads(body.decode("utf-8", "replace"))


def _html_title(body: bytes) -> str:
    m = re.search(rb"<title[^>]*>(.*?)</title>", body[:100_000], re.S | re.I)
    if not m:
        return ""
    return re.sub(r"\s+", " ", m.group(1).decode("utf-8", "replace")).strip()[:200]


def _probe(url: str, kind: str = "json", limit: int = 512_000) -> Dict[str, Any]:
    raw = _http_get(url, max_bytes=limit)
    out: Dict[str, Any] = {
        "url": url, "final_url": raw.get("url"), "ok": raw.get("ok"),
        "status": raw.get("status"), "content_type": raw.get("content_type"),
        "bytes": raw.get("bytes"), "truncated": raw.get("truncated"),
        "sha256": raw.get("sha256"), "error": raw.get("error"),
    }
    if kind == "html" and raw.get("body"):
        out["title"] = _html_title(raw["body"])
        out["links"] = len(re.findall(rb"href=", raw["body"][:100_000], re.I))
        return out
    if kind == "json" and raw.get("ok"):
        try:
            obj = _decode_json(raw["body"])
            out["parsed"] = True
            if isinstance(obj, list):
                out["list_count"] = len(obj)
                out["sample"] = obj[:5]
            elif isinstance(obj, dict):
                out["keys"] = list(obj.keys())[:20]
                if "response" in obj and isinstance(obj["response"], dict) and "numFound" in obj["response"]:
                    resp = obj["response"]
                    out["num_found"] = resp.get("numFound")
                    out["sample"] = (resp.get("docs") or [])[:10]
                elif "chapters" in obj and isinstance(obj["chapters"], list):
                    out["chapters_count"] = len(obj["chapters"])
                    out["sample"] = [c.get("name_simple") for c in obj["chapters"][:5]]
                elif "full_name" in obj:
                    out["repo"] = {
                        k: obj.get(k) for k in
                        ("full_name", "description", "default_branch", "size", "pushed_at", "html_url", "stargazers_count")
                    }
                elif "id" in obj and "author" in obj:
                    out["dataset"] = {
                        k: obj.get(k) for k in
                        ("id", "author", "sha", "lastModified", "private", "gated", "downloads", "likes", "tags")
                    }
                elif "siblings" in obj:
                    sib = obj.get("siblings") or []
                    out["files_count"] = len(sib)
                    out["sample_files"] = [s.get("rfilename") for s in sib[:10]]
                elif obj and all(isinstance(v, dict) for v in list(obj.values())[:5]):
                    out["mapping_count"] = len(obj)
                    out["sample_keys"] = list(obj.keys())[:10]
        except Exception as exc:
            out["parsed"] = False
            out["parse_error"] = f"{type(exc).__name__}: {exc}"
    return out


def _plans() -> Dict[str, List[Tuple[str, str, str]]]:
    return {
        "openiti": [
            ("repo", "https://api.github.com/repos/OpenITI/RELEASE", "json"),
            ("contents", "https://api.github.com/repos/OpenITI/RELEASE/contents", "json"),
        ],
        "shamela": [
            ("site", "https://shamela.ws/", "html"),
            ("github_ragaeeb", "https://api.github.com/repos/ragaeeb/shamela", "json"),
            ("hf_shamela_text", "https://huggingface.co/api/datasets/mhaamh19/shamela_books_text_full", "json"),
            ("hf_search_shamela", "https://huggingface.co/api/datasets?search=shamela&limit=10", "json"),
        ],
        "waqfeya": [
            ("site", "https://waqfeya.net/", "html"),
            ("hf_search_waqfeya", "https://huggingface.co/api/datasets?search=waqfeya&limit=10", "json"),
        ],
        "huggingface_datasets": [
            ("hf_search_shamela", "https://huggingface.co/api/datasets?search=shamela&limit=10", "json"),
            ("hf_search_waqfeya", "https://huggingface.co/api/datasets?search=waqfeya&limit=10", "json"),
            ("hf_search_arabic_books", "https://huggingface.co/api/datasets?search=islamic%20books&limit=10", "json"),
            ("hf_shamela_text", "https://huggingface.co/api/datasets/mhaamh19/shamela_books_text_full", "json"),
        ],
        "structured_hadith_quran": [
            ("quran_chapters", "https://api.quran.com/api/v4/chapters?language=en", "json"),
            ("hadith_editions", "https://raw.githubusercontent.com/fawazahmed0/hadith-api/main/editions.json", "json"),
        ],
        "archive_expanded": [
            (
                "archive_islam_texts",
                "https://archive.org/advancedsearch.php?q="
                + urllib.parse.quote('subject:"Islam" AND mediatype:texts')
                + "&fl%5B%5D=identifier&fl%5B%5D=title&fl%5B%5D=language&rows=20&page=1&output=json",
                "json",
            ),
        ],
    }


def _registry_entry(source: str) -> Dict[str, Any]:
    try:
        reg = json.loads(SOURCE_REGISTRY.read_text(encoding="utf-8"))
        for entry in reg.get("sources", []):
            if entry.get("id") == source:
                return entry
    except Exception:
        pass
    return {"id": source}


def run_discovery(source: str, bucket: str, profile: str, work_dir: Path) -> str:
    """Run bounded probes for one source and publish the discovery manifest."""
    plan = _plans().get(source)
    if plan is None:
        raise ValueError(f"no discovery connector for source: {source}")
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    probes = []
    for name, url, kind in plan:
        r = _probe(url, kind)
        r["name"] = name
        probes.append(r)
        # Small politeness pause between probes to the same source task.
        time.sleep(0.15)
    ok_count = sum(1 for p in probes if p.get("ok"))
    manifest = {
        "source": source,
        "registry": _registry_entry(source),
        "discovered_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "probes_ok": ok_count,
        "probes_total": len(probes),
        "probes": probes,
        "next_steps": "Review probes/sample identifiers; add an importer/parser for this source, then enqueue fetch/parse tasks.",
    }
    text = json.dumps(manifest, ensure_ascii=False, indent=1)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    local_path = work_dir / f"discovery-{source}-{stamp}.json"
    local_path.write_text(text, encoding="utf-8")
    LOCAL_DISCOVERY_DIR.mkdir(parents=True, exist_ok=True)
    (LOCAL_DISCOVERY_DIR / f"{source}.json").write_text(text, encoding="utf-8")
    key = f"sources/{source}/discovery.json"
    proc = subprocess.run(
        [
            "aws", "--profile", profile, "s3api", "put-object",
            "--bucket", bucket, "--key", key, "--body", str(local_path),
            "--content-type", "application/json",
        ],
        capture_output=True,
        text=True,
        timeout=90,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"s3 upload failed for {key}: {proc.stderr[:300]}")
    try:
        local_path.unlink()
    except OSError:
        pass
    return f"discovered:{source} probes={ok_count}/{len(probes)} manifest=s3://{bucket}/{key}"


DISCOVERY_RUNNERS: Dict[str, Callable[..., str]] = {s: run_discovery for s in _plans()}
