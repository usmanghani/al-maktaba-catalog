"""Server-rendered page for a shared collection."""
from __future__ import annotations

import re
from html import escape
from typing import Any, Dict, List

from maktaba.page_layout import blocks_from_text, is_rtl

LANG_NAMES = {"ur": "Urdu", "ar": "Arabic", "en": "English", "hi": "Hindi"}
_ARTIFACT_ACTION = {"pdf": "Open PDF", "epub": "Download EPUB", "audio": "Download MP3", "video": "Download MP4"}


def _e(value: Any) -> str:
    return escape(str(value or ""), quote=True)


def _dir(lang: str) -> str:
    return "rtl" if lang in ("ur", "ar") else "ltr"


def _script(text: Any, hint: str = "") -> str:
    """lang and dir attributes matching the script the text is written in."""
    text = str(text or "")
    if not is_rtl(text):
        return 'dir="ltr"'
    lang = hint if hint in ("ur", "ar") else "ur" if re.search("[ٹڈڑںےہھگچپژ]", text) else "ar"
    return f'lang="{lang}" dir="rtl"'


def _size(num: Any) -> str:
    size = float(num or 0)
    for unit in ("B", "KB", "MB"):
        if size < 1024 or unit == "MB":
            return f"{size:.0f} {unit}" if unit != "MB" else f"{size:.1f} MB"
        size /= 1024
    return ""


def _typeset(text: str, limit: int = 1200) -> str:
    """Excerpt as paragraphs and verse; '[p. 12]' markers become page labels."""
    clipped = text[:limit].rsplit(" ", 1)[0] + " …" if len(text) > limit else text
    out: List[str] = []
    for part in re.split(r"(?m)^\[p\. (\d+)\]\s*$", clipped):
        if part.isdigit():
            out.append(f'<span class="page-label" dir="ltr">Page {part}</span>')
            continue
        for block in blocks_from_text(part):
            if block["r"] in ("folio", "running", "rule"):
                continue
            if block["r"] == "verse":
                lines = "".join("<span>" + " &nbsp; ".join(_e(p) for p in line) + "</span>" for line in block["v"])
                out.append(f'<p class="verse">{lines}</p>')
            else:
                out.append(f'<p class="{block["r"]}">{_e(block["t"])}</p>')
    return "".join(out)


def _item(item: Dict[str, Any], number: int) -> str:
    lang = item.get("lang") or "ur"
    title = _e(item.get("title") or "Untitled")
    read_url = _e(item.get("read_url"))
    pages = ""
    if item.get("page_start"):
        first, last = item["page_start"], item.get("page_end") or item["page_start"]
        pages = f"Pages {first}–{last}" if last > first else f"Page {first}"
    meta = " · ".join(_e(x) for x in (LANG_NAMES.get(lang, ""), pages) if x)
    author = f'<p class="item-author" {_script(item["author"], lang)}>{_e(item["author"])}</p>' if item.get("author") else ""
    heading = f'<a href="{read_url}">{title}</a>' if read_url else title
    cover = ""
    if item.get("cover_url"):
        cover = (f'<a class="cover" href="{read_url}" tabindex="-1" aria-hidden="true">'
                 f'<img src="{_e(item["cover_url"])}" alt="" loading="lazy" width="120" height="170"></a>')
    body = ""
    if item.get("note"):
        body += f'<p class="item-note" {_script(item["note"])}>{_e(item["note"])}</p>'
    if item.get("text"):
        body += f'<div class="excerpt" lang="{lang}" dir="{_dir(lang)}">{_typeset(item["text"])}</div>'
    actions = ""
    if read_url:
        label = {"excerpt": "Read this passage", "book": "Read book"}.get(item["kind"], "Read")
        actions += f'<a class="btn primary small" href="{read_url}">{label}</a>'
    if item.get("source_url"):
        label = "Original source" if read_url else "View at source"
        actions += f'<a class="btn ghost small" href="{_e(item["source_url"])}" target="_blank" rel="noopener noreferrer nofollow">{label}</a>'
    if item["kind"] == "book" and not read_url:
        meta += " · Not yet in the reading library"
    return (
        f'<li class="share-item kind-{_e(item["kind"])}" id="item-{number}">{cover}<div class="item-body">'
        f'<h3 {_script(item.get("title"), lang)}>{heading}</h3>{author}<p class="item-meta">{meta}</p>{body}'
        + (f'<div class="item-actions">{actions}</div>' if actions else "") + "</div></li>"
    )


def _artifact(artifact: Dict[str, Any]) -> str:
    url, kind, mime = _e(artifact["url"]), str(artifact.get("kind") or "file"), str(artifact.get("mime") or "")
    player = ""
    if mime.startswith("audio/"):
        player = f'<audio controls preload="metadata" src="{url}"></audio>'
    elif mime.startswith("video/"):
        player = f'<video controls preload="metadata" playsinline src="{url}"></video>'
    target = ' target="_blank" rel="noopener"' if kind == "pdf" or mime.startswith("text/") else f' download="{_e(artifact.get("filename"))}"'
    return (
        f'<li class="share-artifact"><h3 dir="auto">{_e(artifact.get("title") or "File")}</h3>'
        f'<p class="item-meta">{_e(kind.capitalize() if kind not in ("pdf", "epub") else kind.upper())} · {_size(artifact.get("size"))}</p>'
        f'{player}<a class="btn ghost small" href="{url}"{target}>{_ARTIFACT_ACTION.get(kind, "Open")}</a></li>'
    )


def render(session: Dict[str, Any], base_url: str) -> str:
    items, artifacts = session["items"], session["artifacts"]
    title = _e(session.get("title") or "Shared collection")
    owner = _e(session.get("owner_name") or "an Al-Maktaba reader")
    summary = session.get("summary") or ""
    description = _e(summary[:200] or f"{len(items)} books and passages, curated by {session.get('owner_name') or 'an Al-Maktaba reader'}")
    url = _e(f"{base_url}/share/{session['share_slug']}")
    cover = next((i["cover_url"] for i in items if i.get("cover_url")), "")
    og_image = f'<meta property="og:image" content="{_e(base_url + cover)}">' if cover else ""
    counts = f"{len(items)} item{'' if len(items) == 1 else 's'}"
    if artifacts:
        counts += f" · {len(artifacts)} file{'' if len(artifacts) == 1 else 's'}"
    files = f'<section><h2>Files</h2><ul class="share-artifacts">{"".join(_artifact(a) for a in artifacts)}</ul></section>' if artifacts else ""
    listing = "".join(_item(i, n) for n, i in enumerate(items, 1)) or '<li class="share-empty">Nothing has been added to this collection yet.</li>'
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Al-Maktaba</title>
<meta name="description" content="{description}">
<meta name="robots" content="noindex">
<meta name="color-scheme" content="light dark">
<meta property="og:type" content="website">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{description}">
<meta property="og:url" content="{url}">{og_image}
<link rel="icon" href="/static/icon.svg" type="image/svg+xml">
<link rel="preload" href="/static/fonts/Amiri-Regular.ttf" as="font" type="font/ttf" crossorigin>
<link rel="stylesheet" href="/static/assistant.css">
<link rel="stylesheet" href="/static/share.css">
</head>
<body class="share-page" data-slug="{_e(session['share_slug'])}">
<header class="share-bar"><a class="brand" href="/"><span class="brand-mark" aria-hidden="true">M</span><strong>Al-Maktaba</strong></a></header>
<main class="share-main">
<div class="share-head">
<h1 {_script(session.get("title"))}>{title}</h1>
<p class="share-owner">Curated by {owner} · {counts}</p>
{f'<p class="share-summary" {_script(summary)}>{_e(summary)}</p>' if summary else ''}
<div class="share-actions">
<button class="btn primary" type="button" id="saveCopy">Save a copy</button>
 <button class="btn ghost" type="button" id="shareLink">Share link</button>
 <span id="shareStatus" class="inline-status" role="status"></span>
 </div>
 <div id="socialShare" class="social-share-host"></div>
 </div>
{files if artifacts and not items else ''}
<section><h2>In this collection</h2><ol class="share-items">{listing}</ol></section>
{files if items else ''}
</main>
<script src="/static/ui.js"></script>
<script src="/static/share.js"></script>
</body>
</html>"""
