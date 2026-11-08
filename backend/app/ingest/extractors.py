"""File-type dispatch. Every extractor returns {title, text, pages:[(pageno, text)], meta}."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

OCR_MIN_CHARS = 50  # PDF page below this gets OCR (scanned page)
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".tiff", ".tif", ".bmp", ".webp"}


def extract(path: Path) -> dict:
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
    text = path.read_text(errors="replace")
    title = path.stem
    if path.suffix.lower() in (".md", ".markdown"):
        m = re.search(r"^#\s+(.+)$", text, re.M)
        if m:
            title = m.group(1).strip()
    return {"title": title, "text": text, "pages": [(1, text)], "meta": {}}


def extract_html(path: Path) -> dict:
    import trafilatura

    raw = path.read_text(errors="replace")
    text = trafilatura.extract(raw, include_links=False) or ""
    m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.I | re.S)
    title = m.group(1).strip() if m else path.stem
    return {"title": title, "text": text, "pages": [(1, text)], "meta": {}}


def extract_docx(path: Path) -> dict:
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
    import tempfile

    pix = page.get_pixmap(dpi=200)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        pix.save(f.name)
        return _ocr_file(Path(f.name))
