"""Turn positioned or plain page text into typographic blocks.

A block is a small JSON object: ``{"r": role, "t": text}`` where role is one of
heading, center, paragraph, verse, footnote, rule, running (header/footer) or
folio (printed page number).  Verse blocks carry ``"v"``: a list of lines, each
a list of one or two hemistichs.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from statistics import median
from typing import Any, Dict, List, Optional, Sequence, Tuple

Block = Dict[str, Any]

_BIDI = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
# Presentation forms carry shaping, not meaning.  The honorific ligatures
# (U+FDF0-FDFF) are kept: expanding them would change the printed text.
_FORMS = re.compile(r"[\ufb50-\ufdef\ufe70-\ufefc]")
_KASHIDA_GAP = re.compile(r"(?<=\S)[ ]?\u0640+[ ]?(?=\S)|\u0640+")
_RTL = re.compile(r"[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc]")
_DIGITS = "0-9\u0660-\u0669\u06f0-\u06f9\u0966-\u096f"
_FOLIO = re.compile(rf"^[\W_]*[{_DIGITS}]{{1,4}}[\W_]*$")
_NOTE_START = re.compile(rf"^\s*(?:[\(\[]?\s*[{_DIGITS}]{{1,3}}\s*[\)\].\-:]|[*†‡؂])")
_BULLET = re.compile(r"^[•▪◦‣●■]\s")
_RULE = re.compile(r"^\s*(?:[-_=*—–~⁂•·.]\s*){3,}$")
_URL_ONLY = re.compile(r"^\s*(?:https?://|www\.)\S+\s*$", re.I)
_SENTENCE_END = tuple(".!?:;۔؟।…”\"»)")


@dataclass
class Word:
    x0: float
    x1: float
    text: str


@dataclass
class Line:
    x0: float
    y0: float
    x1: float
    y1: float
    words: List[Word] = field(default_factory=list)

    @property
    def mid(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def height(self) -> float:
        return max(0.1, self.y1 - self.y0)


def is_rtl(text: str) -> bool:
    letters = sum(1 for ch in text if ch.isalpha())
    return letters > 0 and len(_RTL.findall(text)) * 2 > letters


def tidy(text: str) -> str:
    """Undo shaping artefacts (presentation forms, stretched kashida, bidi marks)."""
    text = _BIDI.sub("", text)
    text = _KASHIDA_GAP.sub("", text)
    text = _FORMS.sub(lambda m: unicodedata.normalize("NFKC", m.group(0)).strip(), text)
    text = "".join(ch if ch == "\n" or ord(ch) >= 32 else " " for ch in text)
    return re.sub(r"[ \t\u00a0\u2009\u202f]+", " ", unicodedata.normalize("NFC", text)).strip()


def blocks_text(blocks: Sequence[Block]) -> str:
    """Reading text of a page: everything except running heads and folios."""
    out: List[str] = []
    for block in blocks:
        if block["r"] in ("running", "folio", "rule"):
            continue
        if block["r"] == "verse":
            out.append("\n".join("   ".join(parts) for parts in block["v"]))
        else:
            out.append(block["t"])
    return "\n\n".join(t for t in out if t).strip()


# ---- positioned text -------------------------------------------------------
def _rows(lines: Sequence[Line]) -> List[Line]:
    """Merge fragments that share a baseline into one visual row."""
    rows: List[Line] = []
    for line in sorted(lines, key=lambda l: (l.mid, l.x0)):
        row = rows[-1] if rows else None
        if row is not None and abs(row.mid - line.mid) < 0.45 * min(row.height, line.height):
            row.words.extend(line.words)
            row.x0, row.x1 = min(row.x0, line.x0), max(row.x1, line.x1)
            row.y0, row.y1 = min(row.y0, line.y0), max(row.y1, line.y1)
        else:
            rows.append(Line(line.x0, line.y0, line.x1, line.y1, list(line.words)))
    return rows


def _cells(row: Line, min_gap: float) -> List[List[Word]]:
    """Split a row at wide horizontal gaps; cells are in left-to-right order."""
    cells: List[List[Word]] = []
    edge: Optional[float] = None
    for word in sorted(row.words, key=lambda w: w.x0):
        if edge is None or word.x0 - edge > min_gap:
            cells.append([])
        cells[-1].append(word)
        edge = word.x1 if edge is None else max(edge, word.x1)
    return cells


def _join(words: Sequence[Word], height: float) -> str:
    """Text of a cell, gluing glyph runs that touch each other."""
    ordered = sorted(words, key=lambda w: w.x0)
    glued: List[Word] = []
    for word in ordered:
        prev = glued[-1] if glued else None
        if prev is not None and word.x0 - prev.x1 < 0.04 * height and (
            is_rtl(prev.text) and is_rtl(word.text)
        ):
            glued[-1] = Word(prev.x0, max(prev.x1, word.x1), word.text + prev.text)
        else:
            glued.append(word)
    texts = [w.text for w in glued]
    if not is_rtl(" ".join(texts)):
        return tidy(" ".join(texts))
    # Right-to-left line: reverse word order but keep embedded Latin runs readable.
    out: List[str] = []
    run: List[str] = []
    for text in reversed(texts):
        if re.search(r"[A-Za-z]", text) and not is_rtl(text):
            run.insert(0, text)
            continue
        out.extend(run)
        run = []
        out.append(text)
    return tidy(" ".join(out + run))


def _split_columns(rows: List[Line], width: float) -> Optional[List[List[Line]]]:
    """Two-column prose: return rows per column (left, right), else None."""
    pairs = []
    for row in rows:
        cells = _cells(row, 0.025 * width)
        if len(cells) == 2 and all(c[-1].x1 - c[0].x0 > 0.28 * width for c in cells):
            pairs.append((row, cells))
    if len(pairs) < 10 or len(pairs) < 0.6 * len(rows):
        return None
    split = median((cells[0][-1].x1 + cells[1][0].x0) / 2 for _, cells in pairs)
    columns: List[List[Line]] = [[], []]
    for row in rows:
        for side in (0, 1):
            words = [w for w in row.words if ((w.x0 + w.x1) / 2 > split) == bool(side)]
            if words:
                columns[side].append(Line(min(w.x0 for w in words), row.y0, max(w.x1 for w in words), row.y1, words))
    return columns


def blocks_from_lines(lines: Sequence[Line], width: float, height: float) -> List[Block]:
    rows = _rows([l for l in lines if l.words])
    if not rows:
        return []
    columns = _split_columns(rows, width)
    if columns:
        rtl = is_rtl(" ".join(w.text for row in rows for w in row.words))
        ordered = reversed(columns) if rtl else columns
        return [b for col in ordered for b in _column_blocks(col, width, height)]
    return _column_blocks(rows, width, height)


def _column_blocks(rows: List[Line], width: float, height: float) -> List[Block]:
    if not rows:
        return []
    body_h = median(r.height for r in rows)
    span = max(r.x1 for r in rows) - min(r.x0 for r in rows)
    wide = [r for r in rows if r.x1 - r.x0 > 0.7 * span] or rows
    left, right = median(r.x0 for r in wide), median(r.x1 for r in wide)
    col_w = max(1.0, right - left)
    gaps = [b.mid - a.mid for a, b in zip(rows, rows[1:]) if b.mid > a.mid]
    pitch = median(gaps) if gaps else body_h * 1.4

    # Footnotes: the trailing run of clearly smaller rows in the lower page half.
    note_from = len(rows)
    while note_from > 0 and rows[note_from - 1].height < 0.87 * body_h and rows[note_from - 1].mid > 0.5 * height:
        note_from -= 1

    blocks: List[Block] = []
    para: List[str] = []
    prev: Optional[Line] = None
    prev_short = False

    def flush() -> None:
        nonlocal para
        if len(para) == 1 and prev_short and len(para[0]) < 70 and not para[0].endswith(_SENTENCE_END + (",", "،")):
            blocks.append({"r": "heading", "t": para[0], "s": 2})
            para = []
        elif para:
            text = para[0]
            for part in para[1:]:
                text = text[:-1] + part if re.search(r"[A-Za-z]-$", text) and part[:1].islower() else f"{text} {part}"
            blocks.append({"r": "paragraph", "t": text})
            para = []

    for i, row in enumerate(rows):
        cells = _cells(row, 0.045 * width)
        text = _join(row.words, row.height)
        if not any(ch.isalnum() for ch in text):
            if len(text) >= 3:
                flush()
                blocks.append({"r": "rule"})
            continue
        row_w = row.x1 - row.x0
        edge = i in (0, len(rows) - 1) and (row.mid < 0.1 * height or row.mid > 0.9 * height)
        if _FOLIO.match(text) and (row.mid < 0.14 * height or row.mid > 0.86 * height):
            flush()
            blocks.append({"r": "folio", "t": text})
            prev = None
            continue
        if edge and (row_w < 0.65 * col_w or re.search(rf"[{_DIGITS}]", text)) and len(text) < 90:
            flush()
            blocks.append({"r": "running", "t": text})
            prev = None
            continue
        if i >= note_from:
            flush()
            if blocks and blocks[-1]["r"] == "footnote" and not _NOTE_START.match(text):
                blocks[-1]["t"] += " " + text
            else:
                blocks.append({"r": "footnote", "t": text})
            continue
        centred = abs((row.x0 + row.x1) / 2 - (left + right) / 2) < 0.05 * col_w and row_w < 0.8 * col_w
        ratio = row.height / body_h
        hemistichs = len(cells) == 2 and all(0.18 * col_w < c[-1].x1 - c[0].x0 < 0.48 * col_w for c in cells)
        if hemistichs:
            flush()
            parts = [_join(c, row.height) for c in cells]
            if is_rtl(text):
                parts.reverse()
            if blocks and blocks[-1]["r"] == "verse":
                blocks[-1]["v"].append(parts)
            else:
                blocks.append({"r": "verse", "v": [parts]})
            prev = row
            continue
        if (ratio > 1.3 and row_w < 0.9 * col_w) or (centred and ratio > 1.12):
            flush()
            blocks.append({"r": "heading", "t": text, "s": 1 if ratio > 1.6 else 2})
            prev = row
            continue
        if centred:
            flush()
            blocks.append({"r": "center", "t": text})
            prev = row
            continue
        rtl = is_rtl(text)
        # Indent is measured against the previous line: lists and quotations
        # have their own margin, so the page margin is not a reliable reference.
        indent = 0.0 if prev is None else (prev.x1 - row.x1) if rtl else (row.x0 - prev.x0)
        if para and prev is not None and (
            row.mid - prev.mid > 1.55 * pitch or 0.02 * col_w < indent < 0.25 * col_w or prev_short or _BULLET.match(text)
        ):
            flush()
        para.append(text)
        tail = (row.x0 - left) if rtl else (right - row.x1)
        prev_short = tail > 0.18 * col_w
        prev = row
    flush()
    return _merge_centred(blocks)


def _merge_centred(blocks: List[Block]) -> List[Block]:
    """Three or more consecutive centred lines are a poem, not separate captions."""
    out: List[Block] = []
    i = 0
    while i < len(blocks):
        j = i
        while j < len(blocks) and blocks[j]["r"] == "center":
            j += 1
        if j - i >= 3:
            out.append({"r": "verse", "v": [[b["t"]] for b in blocks[i:j]]})
            i = j
        else:
            out.append(blocks[i])
            i += 1
    return out


# ---- plain transcriptions --------------------------------------------------
def blocks_from_text(text: str) -> List[Block]:
    """Infer structure from an OCR transcription that preserved line breaks."""
    text = _BIDI.sub("", (text or "").replace("\r\n", "\n").replace("\f", "\n\n"))
    groups = [
        [tidy(ln) for ln in group.split("\n") if ln.strip() and not _URL_ONLY.match(ln)]
        for group in re.split(r"\n\s*\n", text)
    ]
    groups = [g for g in groups if g]
    blocks: List[Block] = []
    after_rule = False
    for index, group in enumerate(groups):
        while group and _FOLIO.match(group[0]):
            blocks.append({"r": "folio", "t": group.pop(0)})
        if not group:
            continue
        if all(_RULE.match(ln) for ln in group):
            blocks.append({"r": "rule"})
            after_rule = True
            continue
        joined = " ".join(re.sub(r"\*\*|__", "", ln) for ln in group)
        if group[0].startswith("#"):
            blocks.append({"r": "heading", "t": joined.lstrip("# "), "s": 1 if group[0].startswith("# ") else 2})
            continue
        if index == 0 and len(group) == 1 and len(joined) < 80 and re.search(rf"[{_DIGITS}]", joined):
            blocks.append({"r": "running", "t": joined})
            continue
        if after_rule and _NOTE_START.match(group[0]):
            for ln in group:
                if _NOTE_START.match(ln) or not blocks or blocks[-1]["r"] != "footnote":
                    blocks.append({"r": "footnote", "t": ln})
                else:
                    blocks[-1]["t"] += " " + ln
            continue
        if len(group) == 1 and len(joined) < 70 and not joined.endswith(_SENTENCE_END) and any(c.isalpha() for c in joined):
            blocks.append({"r": "heading", "t": joined, "s": 2})
            continue
        lengths = [len(ln) for ln in group]
        if len(group) >= 2 and max(lengths) < 60 and min(lengths) > 0.5 * max(lengths) and not any(
            ln.endswith((".", "۔", "।")) for ln in group[:-1]
        ):
            blocks.append({"r": "verse", "v": [
                [p.strip() for p in re.split(r"\s{3,}|\s[*•]\s", ln) if p.strip()][:2] for ln in group
            ]})
            continue
        para = group[0]
        for ln in group[1:]:
            para = para[:-1] + ln if re.search(r"[A-Za-z]-$", para) and ln[:1].islower() else f"{para} {ln}"
        blocks.append({"r": "paragraph", "t": re.sub(r"\*\*|__", "", para)})
    return blocks


def reading_order_score(text: str, common: set, normalize) -> Tuple[int, int]:
    """(hits, tokens) of high-frequency words; used to detect reversed glyph order."""
    tokens = [normalize(t) for t in re.findall(r"[^\W\d_]+", text)]
    return sum(1 for t in tokens if t in common), len(tokens)
