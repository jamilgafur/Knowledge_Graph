"""File-type dispatch. Every extractor returns {title, text, pages:[(pageno, text)], meta}."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

OCR_MIN_CHARS = 50  # PDF page below this gets OCR (scanned page)
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp", ".webp"}


def extract(path: Path) -> dict:
    """Dispatch by extension to the right extractor; unsupported types fall through to plain
    text. Always returns {title, text, pages, meta} (pages = [(pageno, text)] for citations)."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        return extract_pdf(path)
    if ext in IMAGE_EXTS:
        return extract_image(path)
    if ext == ".docx":
        return extract_docx(path)
    if ext in (".html", ".htm"):
        return extract_html(path)
    return extract_plain(path)  # .md .markdown .txt


def extract_plain(path: Path) -> dict:
    """.md/.txt/.markdown: whole file as one page; title is the first ATX heading, else the stem."""
    text = path.read_text(errors="replace")
    title = path.stem
    if path.suffix.lower() in (".md", ".markdown"):
        m = re.search(r"^#\s+(.+)$", text, re.M)
        if m:
            title = m.group(1).strip()
    return {"title": title, "text": text, "pages": [(1, text)], "meta": {}}


def extract_html(path: Path) -> dict:
    """Boilerplate-stripped main text via trafilatura; title from <title>, else the file stem."""
    import trafilatura

    raw = path.read_text(errors="replace")
    text = trafilatura.extract(raw, include_links=False) or ""
    m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.I | re.S)
    title = m.group(1).strip() if m else path.stem
    return {"title": title, "text": text, "pages": [(1, text)], "meta": {}}


def extract_docx(path: Path) -> dict:
    """Paragraph text (empty paragraphs dropped) as one page; core properties give the title
    and put author + created date into meta."""
    import docx

    d = docx.Document(path)
    props = d.core_properties
    text = "\n\n".join(p.text for p in d.paragraphs if p.text.strip())
    return {
        "title": props.title or path.stem,
        "text": text,
        "pages": [(1, text)],
        "meta": {"author": props.author or "", "created": str(props.created or "")},
    }


def extract_pdf(path: Path) -> dict:
    """Per-page text (page numbers 1-based, kept for citations). Scanned pages — under
    OCR_MIN_CHARS of embedded text — get tesseract OCR when it is installed; meta records
    author, page_count, ocr_pages and the PDF creation date."""
    import fitz  # pymupdf

    doc = fitz.open(path)
    meta = doc.metadata or {}
    pages: list[tuple[int, str]] = []
    ocr_pages = 0
    for i, page in enumerate(doc):
        text = page.get_text().strip()
        if len(text) < OCR_MIN_CHARS and _has_tesseract():
            rendered = _ocr_pixmap(page)
            if rendered:
                text, ocr_pages = rendered, ocr_pages + 1
        pages.append((i + 1, text))
    full = "\n\n".join(t for _, t in pages)
    return {
        "title": meta.get("title") or path.stem,
        "text": full,
        "pages": pages,
        "meta": {
            "author": meta.get("author") or "",
            "page_count": len(doc),
            "ocr_pages": ocr_pages,
            "created": meta.get("creationDate") or "",
        },
    }


def extract_image(path: Path) -> dict:
    """EXIF tags into meta (best-effort) and the whole image OCR'd as one page; text is ''
    when tesseract is not installed."""
    meta: dict = {}
    try:
        from PIL import Image
        from PIL.ExifTags import TAGS

        with Image.open(path) as im:
            exif = im.getexif()
            meta = {TAGS.get(k, k): str(v) for k, v in exif.items()}
    except Exception:
        pass
    text = _ocr_file(path) if _has_tesseract() else ""
    return {"title": path.stem, "text": text, "pages": [(1, text)], "meta": {"exif": meta}}


def _has_tesseract() -> bool:
    return shutil.which("tesseract") is not None


def _ocr_file(path: Path) -> str:
    try:
        # --psm 6 (uniform block): right model for extracted PDF pages, ~30% faster than default
        r = subprocess.run(
            ["tesseract", str(path), "stdout", "--psm", "6", "-l", "eng"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        return r.stdout.strip()
    except Exception:
        return ""


def _ocr_pixmap(page) -> str:
    import os
    import tempfile

    pix = page.get_pixmap(dpi=200)  # 200 dpi is enough for tesseract; render+OCR time scales with pixels
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        pix.save(f.name)
    try:
        return _ocr_file(Path(f.name))
    finally:
        os.unlink(f.name)


def _norm_date(raw: str) -> str:
    """Best-effort 'YYYY-MM-DD' from metadata date strings ('D:20170606..', ISO, '2017/06/06')."""
    s = str(raw or "").strip()
    if s.startswith("D:"):
        s = s[2:]
    # PDF 'D:YYYYMMDDHHmmSS+02'00'' and ISO forms both start with YYYYMMDD: the first 8
    # digits are the date. Anything ambiguous ('06/07/2017') fails the year gate below
    # instead of being guessed at.
    digits = re.sub(r"\D", "", s)[:8]
    if len(digits) == 8:
        y, m, d = int(digits[:4]), int(digits[4:6]), int(digits[6:8])
        if 1000 <= y <= 3000 and 1 <= m <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{m:02d}-{d:02d}"
    return ""


def doc_date(meta_json: str, mtime: float, created_at: str = "") -> str:
    """A document's date for timeline layout: the metadata creation date (a paper's own
    date), else file mtime, else the note's creation date. '' if nothing parses."""
    try:
        meta = json.loads(meta_json or "{}")
    except ValueError:
        meta = {}
    d = _norm_date(str(meta.get("created", "")))
    if d:
        return d
    if mtime:
        return datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")
    return _norm_date(created_at)
