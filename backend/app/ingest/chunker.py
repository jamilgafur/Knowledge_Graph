"""Heading-aware chunking; fixed windows with overlap as fallback. Pure functions."""

from __future__ import annotations

import re

_HEADING_RE = r"^(#{1,4}\s+.+|\d+(\.\d+)*\s+[A-Z].+|Abstract|Introduction|Conclusion|References)\s*$"
HEADING = re.compile(_HEADING_RE, re.M)


def chunk_pages(pages: list[tuple[int, str]], chunk_chars: int = 2000, overlap: int = 200) -> list[dict]:
    """Chunk each page (keeps page attribution for citations)."""
    chunks: list[dict] = []
    seq = 0
    for pageno, text in pages:
        for c in chunk_text(text, chunk_chars, overlap):
            c.update({"seq": seq, "page": pageno})
            seq += 1
            chunks.append(c)
    return chunks


def chunk_text(text: str, chunk_chars: int = 2000, overlap: int = 200) -> list[dict]:
    """Split one text into {heading_path, text, offset_start} chunks: heading sections stay whole
    when they fit, otherwise fixed chunk_chars windows with overlap. Pure."""
    sections = _split_headings(text)
    out: list[dict] = []
    for heading, body in sections:
        if len(body) <= chunk_chars:
            if body.strip():
                out.append({"heading_path": heading, "text": body.strip(), "offset_start": 0})
            continue
        start = 0
        while start < len(body):
            end = min(len(body), start + chunk_chars)
            piece = body[start:end].strip()
            if piece:
                out.append({"heading_path": heading, "text": piece, "offset_start": start})
            if end >= len(body):
                break
            start += chunk_chars - overlap
    return out


def _split_headings(text: str) -> list[tuple[str, str]]:
    """Return [(heading, body)] pairs; content before first heading gets ''."""
    matches = list(HEADING.finditer(text))
    if not matches:
        return [("", text)]
    pairs: list[tuple[str, str]] = []
    if matches[0].start() > 0:
        pairs.append(("", text[: matches[0].start()]))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        heading = m.group(0).strip().lstrip("#").strip()
        body = text[m.end() : end]
        pairs.append((heading, heading + "\n" + body))
    return pairs
