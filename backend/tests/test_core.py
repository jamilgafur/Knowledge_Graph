"""Pure-logic tests (no LLM, no external services). Run: python tests/test_core.py"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.ingest.chunker import _split_headings, chunk_text
from app.ingest.drill import parse_ideas
from app.ingest.notes import slugify
from app.ingest.scanner import diff

ok = 0


def check(name: str, cond: bool) -> None:
    global ok
    assert cond, f"FAIL: {name}"
    ok += 1
    print(f"  ok {name}")


# --- chunker ---
sections = _split_headings("preamble\n# Intro\nhello world\n# Methods\n" + "x" * 5000)
check("splits on headings", len(sections) == 3 and sections[1][0] == "Intro")
chunks = chunk_text("# A\n" + "word " * 3000, chunk_chars=2000, overlap=200)
check("windows + keeps heading", len(chunks) > 1 and all(c["heading_path"] == "A" for c in chunks))
check(
    "overlap exists",
    chunks[0]["text"][-150:][:50] in chunks[1]["text"][: len(chunks[0]["text"][-100:])]
    or chunks[0]["text"][-100:] in chunks[1]["text"],
)
small = chunk_text("tiny text")
check("small doc -> 1 chunk", len(small) == 1 and small[0]["text"] == "tiny text")

# --- scanner diff (pure) ---
manifest = {
    "a.pdf": {"sha256": "1", "mtime": 1, "size": 1, "ext": ".pdf"},
    "b.md": {"sha256": "2", "mtime": 1, "size": 1, "ext": ".md"},
    "c.txt": {"sha256": "3-new", "mtime": 1, "size": 1, "ext": ".txt"},
}
manifest["broken.pdf"] = {"sha256": "4", "mtime": 1, "size": 1, "ext": ".pdf"}
known = {
    "a.pdf": ("1", "indexed"),
    "c.txt": ("3-old", "indexed"),
    "gone.html": ("9", "indexed"),
    "broken.pdf": ("4", "error"),
}
d = diff(manifest, known)
check("diff new", d["new"] == ["b.md"])
check("diff changed", d["changed"] == ["c.txt"])
check("diff unchanged", d["unchanged"] == ["a.pdf"])
check("diff missing", d["missing"] == ["gone.html"])
check("diff retries errored file with same hash", d["retry"] == ["broken.pdf"])

# --- slugify ---
check("slug basic", slugify("Attention Is All You Need!") == "attention-is-all-you-need")
check("slug strips unicode", slugify("Café Über Étude.pdf") == "cafe-uber-etudepdf")
check("slug empty -> untitled", slugify("!!!") == "untitled")
check("slug len cap", len(slugify("x " * 200)) <= 80)

# --- drill idea parsing ---
good = parse_ideas(
    'some prose [{"title":"Attention","summary":"s","key_points":["a"],"related":["BN"]},'
    ' {"title":"BN"}] trailing'
)
check("parses ideas", len(good) == 2 and good[0]["title"] == "Attention" and good[0]["related"] == ["BN"])
check("idea default fields", good[1]["summary"] == "" and good[1]["key_points"] == [])
check("rejects garbage", parse_ideas("not json at all") == [])
check("rejects non-list", parse_ideas('{"title":"x"}') == [])
check("caps at 8", len(parse_ideas("[" + ",".join('{"title":"t%d"}' % i for i in range(12)) + "]")) == 8)

print(f"\n{ok} checks passed")
