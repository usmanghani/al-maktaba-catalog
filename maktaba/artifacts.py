"""Builders for downloadable artifacts: PDF, EPUB, audio and video."""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Mapping, Sequence

from maktaba import ebook, tts

FONT_DIR = Path(__file__).resolve().parent.parent / "app" / "static" / "fonts"
PAGE_W, PAGE_H = 595.27, 841.89  # A4 in points
MARGIN = 50
VIDEO_W, VIDEO_H = 1280, 720


_ENCODERS = threading.BoundedSemaphore(2)


def _tmp_path(target: Path, suffix: str) -> str:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=suffix)
    os.close(fd)
    return tmp


def _settings(value: Any) -> str:
    return str(value) if value is not None else ""


def _resolve_fonts(lang: str) -> tuple[str, str, bool]:
    """Return (body_font, bold_font, rtl); embed a TTF when available."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    code = (lang or "").strip().lower()
    rtl = code in ("ur", "ar")
    candidates = {
        "ur": ("Amiri-Regular.ttf", "Amiri-Bold.ttf"),
        "ar": ("Amiri-Regular.ttf", "Amiri-Bold.ttf"),
        "hi": ("NotoSansDevanagari.ttf", "NotoSansDevanagari.ttf"),
    }.get(code)
    if candidates:
        regular_name, bold_name = "MaktabaBody", "MaktabaBold"
        names = pdfmetrics.getRegisteredFontNames()
        registered = []
        for name, filename in ((regular_name, candidates[0]), (bold_name, candidates[1])):
            if name in names:
                registered.append(name)
                continue
            font_path = FONT_DIR / filename
            if not font_path.is_file():
                registered.append(None)
                continue
            try:
                pdfmetrics.registerFont(TTFont(name, str(font_path)))
                registered.append(name)
            except Exception:
                registered.append(None)
        if registered[0] and registered[1]:
            return registered[0], registered[1], rtl
        if registered[0]:
            return registered[0], "Helvetica-Bold", rtl
    return "Helvetica", "Helvetica-Bold", rtl


def _wrap_lines(text: str, font: str, size: float, max_width: float) -> list[str]:
    from reportlab.pdfbase.pdfmetrics import stringWidth

    lines: list[str] = []
    for paragraph in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if stringWidth(candidate, font, size) <= max_width or not current:
                if stringWidth(candidate, font, size) > max_width and not current:
                    # Hard-wrap a single word longer than the line.
                    chunk = ""
                    for char in word:
                        if stringWidth(chunk + char, font, size) > max_width and chunk:
                            lines.append(chunk)
                            chunk = char
                        else:
                            chunk += char
                    current = chunk
                else:
                    current = candidate
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)
    return lines


def build_pdf(
    out_path: str | os.PathLike[str],
    *,
    title: str,
    author: str = "",
    lang: str = "ur",
    sections: Sequence[Mapping[str, Any]],
) -> dict:
    """Render image and text sections into an A4 PDF document."""
    from reportlab import rl_config
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    rl_config.invariant = 1
    target = Path(out_path)
    body_font, bold_font, rtl = _resolve_fonts(lang)
    tmp = _tmp_path(target, ".pdf")
    try:
        c = canvas.Canvas(tmp, pagesize=(PAGE_W, PAGE_H))
        c.setTitle(_settings(title))
        if author:
            c.setAuthor(str(author))

        def draw_text_page(heading: str, text: str, first_page: bool) -> None:
            y = PAGE_H - MARGIN
            align = "right" if rtl else "left"
            draw = c.drawRightString if rtl else c.drawString
            x = PAGE_W - MARGIN if rtl else MARGIN
            if heading and first_page:
                for line in _wrap_lines(heading, bold_font, 20, PAGE_W - 2 * MARGIN):
                    c.setFont(bold_font, 20)
                    draw(x, y, line)
                    y -= 28
                y -= 10
            for line in _wrap_lines(text, body_font, 12, PAGE_W - 2 * MARGIN):
                if y < MARGIN + 12:
                    c.showPage()
                    y = PAGE_H - MARGIN
                c.setFont(body_font, 12)
                draw(x, y, line)
                y -= 18

        wrote_any = False
        for section in sections or []:
            if not isinstance(section, Mapping):
                continue
            images = section.get("images") or []
            if isinstance(images, (str, os.PathLike)):
                images = [images]
            for image in images:
                image_path = Path(image)
                if not image_path.is_file():
                    raise ValueError(f"image not found: {image_path}")
                width, height = ImageReader(str(image_path)).getSize()
                scale = min(PAGE_W / width, PAGE_H / height)
                draw_w, draw_h = width * scale, height * scale
                c.drawImage(
                    str(image_path),
                    (PAGE_W - draw_w) / 2,
                    (PAGE_H - draw_h) / 2,
                    width=draw_w,
                    height=draw_h,
                )
                c.showPage()
                wrote_any = True
            heading = str(section.get("heading") or "")
            text = str(section.get("text") or "")
            if heading or text.strip():
                draw_text_page(heading, text, True)
                c.showPage()
                wrote_any = True

        if not wrote_any:
            c.setFont(bold_font, 20)
            c.drawCentredString(PAGE_W / 2, PAGE_H / 2, title or "Document")
            c.showPage()
        pages = c.getPageNumber() - 1
        c.save()
        os.replace(tmp, target)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return {"path": str(target), "size": target.stat().st_size, "pages": pages}


def build_epub(
    out_path: str | os.PathLike[str],
    *,
    title: str,
    author: str = "",
    lang: str = "ur",
    sections: Sequence[Mapping[str, Any]],
) -> dict:
    """Build an EPUB file from text sections and write it atomically."""
    pages = []
    for index, section in enumerate(sections or [], 1):
        if isinstance(section, Mapping):
            page_no = int(section.get("page") or index)
            text = str(section.get("text") or "")
        else:
            page_no, text = index, str(section)
        pages.append((page_no, text))
    data = ebook.build_epub(title, author, lang, pages)
    target = Path(out_path)
    tmp = _tmp_path(target, ".epub")
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
        os.replace(tmp, target)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return {"path": str(target), "size": target.stat().st_size}


def build_audio(
    out_path: str | os.PathLike[str],
    *,
    text: str,
    lang: str,
    gender: str,
) -> dict:
    """Synthesize speech to an audio file."""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    result = dict(tts.synthesize(text, lang, gender, str(target)))
    produced = Path(result.get("path") or target)
    if produced != target and produced.is_file():
        os.replace(produced, target)
    result["path"] = str(target)
    result["size"] = target.stat().st_size
    return result


def _audio_duration(audio: Path, ffmpeg: str) -> float | None:
    proc = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(audio)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr)
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def build_video(
    out_path: str | os.PathLike[str],
    *,
    images: Sequence[str | os.PathLike[str]],
    audio_path: str | os.PathLike[str] | None = None,
    title: str = "",
    seconds_per_image: float = 4.0,
) -> dict:
    """Create an H.264/AAC MP4 slideshow from images, optionally with audio."""
    image_paths = [Path(p) for p in (images or [])]
    if not image_paths:
        raise ValueError("images must be a non-empty sequence")
    for image in image_paths:
        if not image.is_file():
            raise ValueError(f"image not found: {image}")
    try:
        per_image = float(seconds_per_image)
    except (TypeError, ValueError) as exc:
        raise ValueError("seconds_per_image must be a positive number") from exc
    if per_image <= 0:
        raise ValueError("seconds_per_image must be a positive number")

    try:
        import imageio_ffmpeg

        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        raise ValueError(f"ffmpeg is unavailable: {exc}") from exc

    audio = Path(audio_path) if audio_path else None
    if audio is not None and not audio.is_file():
        audio = None

    base_total = per_image * len(image_paths)
    target_duration = base_total
    durations = [per_image] * len(image_paths)
    if audio is not None:
        audio_len = _audio_duration(audio, ffmpeg)
        if audio_len and audio_len > 0:
            target_duration = audio_len
            tail = audio_len - per_image * (len(image_paths) - 1)
            if tail > per_image:
                durations[-1] = tail

    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp_path(target, ".mp4")
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
    for image, duration in zip(image_paths, durations):
        cmd += ["-loop", "1", "-framerate", "30", "-t", f"{duration:.3f}", "-i", str(image)]
    if audio is not None:
        cmd += ["-i", str(audio)]
    else:
        cmd += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]

    audio_index = len(image_paths)
    filters = []
    for idx in range(len(image_paths)):
        filters.append(
            f"[{idx}:v]scale={VIDEO_W}:{VIDEO_H}:force_original_aspect_ratio=decrease,"
            f"pad={VIDEO_W}:{VIDEO_H}:(ow-iw)/2:(oh-ih)/2:color=black,"
            f"setsar=1,fps=30,format=yuv420p[v{idx}]"
        )
    joined = "".join(f"[v{idx}]" for idx in range(len(image_paths)))
    filters.append(f"{joined}concat=n={len(image_paths)}:v=1:a=0[v]")
    cmd += [
        "-filter_complex", ";".join(filters),
        "-map", "[v]",
        "-map", f"{audio_index}:a:0",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-pix_fmt", "yuv420p",
        "-r", "30",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        "-t", f"{target_duration:.3f}",
        "-shortest",
        tmp,
    ]
    try:
        with _ENCODERS:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if proc.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0:
            detail = (proc.stderr or "").strip()[:800] or "ffmpeg produced no output"
            raise ValueError(f"ffmpeg failed: {detail}")
        os.replace(tmp, target)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return {
        "path": str(target),
        "size": target.stat().st_size,
        "duration": float(target_duration),
    }
