"""Minimal pure-Python EPUB 3 generator for archived book text."""
from __future__ import annotations

import html
import io
import uuid
import zipfile
from datetime import datetime, timezone
from typing import Iterable, Tuple


def _chapter_xhtml(title: str, lang: str, body_text: str, page_no: int) -> str:
    direction = "rtl" if lang in ("ur", "ar") else "ltr"
    paras = [p.strip() for p in body_text.split("\n\n") if p.strip()]
    if not paras:
        paras = [body_text.strip()] if body_text.strip() else ["(No text extracted for this page.)"]
    body = "\n".join(f"<p>{html.escape(p)}</p>" for p in paras)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html>\n'
        f'<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="{lang}" lang="{lang}" dir="{direction}">\n'
        '<head><meta charset="utf-8"/><title>' + html.escape(title) + ' — page ' + str(page_no) + '</title>'
        '<link rel="stylesheet" type="text/css" href="style.css"/></head>\n'
        f'<body><h1>{html.escape(title)}</h1>\n{body}\n</body></html>\n'
    )


def build_epub(
    title: str,
    author: str,
    lang: str,
    pages: Iterable[Tuple[int, str]],
    identifier: str | None = None,
) -> bytes:
    """Build a valid EPUB 3 archive from (page_number, cleaned_text) pairs."""
    pages = list(pages)
    uid = identifier or f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, title + '|' + (author or '') + '|' + lang)}"
    direction = "rtl" if lang in ("ur", "ar") else "ltr"
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    chapters = []
    for page_no, text in pages:
        name = f"page-{page_no}.xhtml"
        chapters.append((page_no, name, text))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>\n',
        )
        manifest = [
            '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
            '<item id="style" href="style.css" media-type="text/css"/>',
        ]
        spine = []
        nav_items = []
        for idx, (page_no, name, _text) in enumerate(chapters, 1):
            item_id = f"page{idx}"
            manifest.append(f'<item id="{item_id}" href="{name}" media-type="application/xhtml+xml"/>')
            spine.append(f'<itemref idref="{item_id}"/>')
            nav_items.append(f'<li><a href="{name}">Page {page_no}</a></li>')
        opf = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="bookid" '
            f'dir="{direction}">\n'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
            f'<dc:identifier id="bookid">{html.escape(uid)}</dc:identifier>\n'
            f'<dc:title>{html.escape(title)}</dc:title>\n'
            f'<dc:creator>{html.escape(author or "Unknown author")}</dc:creator>\n'
            f'<dc:language>{lang}</dc:language>\n'
            f'<meta property="dcterms:modified">{modified}</meta>\n'
            '</metadata>\n'
            '<manifest>\n' + "\n".join(manifest) + '\n</manifest>\n'
            '<spine>\n' + "\n".join(spine) + '\n</spine>\n'
            '</package>\n'
        )
        ncx = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
            f'<head><meta name="dtb:uid" content="{html.escape(uid)}"/></head>\n'
            f'<docTitle><text>{html.escape(title)}</text></docTitle>\n'
            '<navMap>\n' + "\n".join(
                f'<navPoint id="np{i}" playOrder="{i}"><navLabel><text>Page {page_no}</text></navLabel>'
                f'<content src="{name}"/></navPoint>' for i, (page_no, name, _text) in enumerate(chapters, 1)
            ) + '\n</navMap>\n</ncx>\n'
        )
        nav = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<!DOCTYPE html>\n'
            f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
            f'lang="{lang}" xml:lang="{lang}" dir="{direction}">'
            '<head><meta charset="utf-8"/><title>Contents</title></head><body>'
            '<nav epub:type="toc" id="toc"><h1>Contents</h1><ol>' +
            "".join(nav_items) + '</ol></nav></body></html>\n'
        )
        css = (
            "@charset \"UTF-8\";\n"
            "html, body { margin: 0; padding: 0; font-family: serif; line-height: 1.85; }\n"
            "body { padding: 1.2em; }\n"
            f"html[dir='rtl'] body {{ text-align: right; }}\n"
            "h1 { font-size: 1.15em; margin: 0 0 1em; }\n"
            "p { margin: 0 0 0.9em; }\n"
        )
        zf.writestr("OEBPS/content.opf", opf.encode("utf-8"))
        zf.writestr("OEBPS/toc.ncx", ncx.encode("utf-8"))
        zf.writestr("OEBPS/nav.xhtml", nav.encode("utf-8"))
        zf.writestr("OEBPS/style.css", css.encode("utf-8"))
        for page_no, name, text in chapters:
            zf.writestr(
                f"OEBPS/{name}",
                _chapter_xhtml(title, lang, text, page_no).encode("utf-8"),
            )
    return buf.getvalue()
