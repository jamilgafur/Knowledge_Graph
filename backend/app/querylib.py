"""Template-first query layer: the LLM picks a named template and fills typed parameters;
it never writes queries. Each template is a fixed read-only executor over the graph helpers,
so the parameter surface is all that can go wrong — and validate() clamps that. Only when no
template fits does chat fall back to free hybrid retrieval (talk ch. 10: templates first,
generation as the validated exception)."""

from __future__ import annotations

import json

from . import db, patterns
from .ingest import linker

# name -> one-line role for the planner + parameter contract it may fill
TEMPLATES = {
    "find_path": (
        "shortest chain of connections between two notes (hidden links, why two topics relate)."
        " params: src, dst (note title or slug), max_hops (1-6, optional)"
    ),
    "neighborhood": (
        "the subgraph around one note as relation triplets with quotes."
        " params: note (title or slug), hops (1-3, optional)"
    ),
    "backlinks": "which notes link TO a note. params: note (title or slug)",
    "connections": "every typed relation of a note with its evidence quotes. params: note (title or slug)",
    "claims": (
        "extracted relation claims matching a predicate or term (proposed ones are not"
        " established facts). params: text (substring match, optional), kind (predicate, optional)"
    ),
    "patterns": "relation chains that recur across several documents (weak signals). no params",
    "communities": (
        "theme clusters with summaries — corpus-wide overview questions (themes, landscape,"
        " overview). params: level (0 coarse, 1 fine, optional)"
    ),
    "external": (
        "background on a term from external sources (Wikipedia summaries stored in the"
        " enrichment layer). params: text (term, required)"
    ),
    "search": "free text passage search. params: query (required)",
}

_INT_BOUNDS = {"hops": (1, 3), "max_hops": (1, 6), "level": (0, 1), "limit": (1, 10)}
_NOTE_PARAMS = {"src", "dst", "note"}
_STR_PARAMS = {"query", "text", "kind"}


def validate(name: str, params: dict) -> dict | None:
    """Pure-ish: clamp a planner-filled parameter dict to the template's contract.
    Unknown keys drop, ints clamp to bounds, note params must resolve to a live note.
    Returns the clean dict, or None when the call cannot run at all (bad template, or a
    required param missing/unresolvable)."""
    if name not in TEMPLATES or not isinstance(params, dict):
        return None
    out: dict = {}
    for k, v in params.items():
        if k in _INT_BOUNDS:
            try:
                lo, hi = _INT_BOUNDS[k]
                out[k] = max(lo, min(hi, int(v)))
            except (TypeError, ValueError):
                return None
        elif k in _NOTE_PARAMS:
            row = db.one(
                "SELECT slug FROM notes WHERE stale=0 AND (slug=? OR lower(title)=lower(?))",
                (str(v)[:120], str(v)[:120]),
            )
            if not row:
                return None
            out[k] = row["slug"]
        elif k in _STR_PARAMS:
            out[k] = str(v)[:200]
    if name == "search" and not out.get("query"):
        return None
    if name == "external" and not out.get("text"):
        return None
    if name in ("neighborhood", "backlinks", "connections") and not out.get("note"):
        return None
    if name == "find_path" and not (out.get("src") and out.get("dst")):
        return None
    return out


def _blocks(rows: list[dict]) -> list[dict]:
    """Shape template output like retrieval hits so chat formats/cites both the same way:
    {text, note_slug, path, page, snippet}."""
    return [
        {
            "text": r.get("text", ""),
            "note_slug": r.get("note_slug"),
            "path": r.get("path", ""),
            "page": r.get("page"),
            "snippet": (r.get("snippet") or r.get("text", ""))[:280],
        }
        for r in rows
    ]


def _note_ref(slug: str) -> dict:
    r = db.one(
        "SELECT n.id, n.slug, n.title, f.path FROM notes n LEFT JOIN files f ON f.id=n.file_id"
        " WHERE n.slug=? AND n.stale=0",
        (slug,),
    )
    return dict(r) if r else {}


async def run(name: str, params: dict) -> list[dict]:
    """Execute one validated template call; returns context blocks. Read-only by construction."""
    p = validate(name, params)
    if p is None:
        return []
    if name == "find_path":
        src, dst = _note_ref(p["src"]), _note_ref(p["dst"])
        res = linker.find_path(src["id"], dst["id"], p.get("max_hops", 4))
        if not res:
            return []
        chain = " → ".join(f"{s['title']}{' (' + s['via'] + ')' if s['via'] else ''}" for s in res["steps"])
        return _blocks(
            [
                {
                    "text": f"Path ({res['hops']} hops): {chain}",
                    "note_slug": p["src"],
                    "path": src.get("path", ""),
                }
            ]
        )
    if name == "neighborhood":
        ref = _note_ref(p["note"])
        nb = linker.neighborhood(ref["id"], p.get("hops", 1))
        return _blocks(
            [
                {
                    "text": nb["triplets"] or "(no relations)",
                    "note_slug": p["note"],
                    "path": ref.get("path", ""),
                }
            ]
        )
    if name == "backlinks":
        ref = _note_ref(p["note"])
        rows = [
            {"text": f"{r['title']} links here via {r['kind']}", "note_slug": r["slug"]}
            for r in linker.backlinks(ref["id"])
        ]
        return _blocks(rows) or _blocks([{"text": "(no backlinks)", "note_slug": p["note"]}])
    if name == "connections":
        ref = _note_ref(p["note"])
        rows = []
        for r in linker.connections(ref["id"]):
            ev = r.get("evidence")
            quote = ""
            if isinstance(ev, dict):
                quote = ev.get("quote") or (ev.get("a") or {}).get("quote", "")
            rows.append(
                {
                    "text": f"{r['title']} — {r['kind']} ({r['weight']})"
                    + (f' — "{str(quote)[:160]}"' if quote else ""),
                    "note_slug": r["slug"],
                }
            )
        return _blocks(rows) or _blocks([{"text": "(no relations)", "note_slug": p["note"]}])
    if name == "claims":
        sql = (
            "SELECT c.*, a.slug AS src_slug, b.slug AS dst_slug FROM claims c"
            " LEFT JOIN notes a ON a.id=c.src_note LEFT JOIN notes b ON b.id=c.dst_note"
            " WHERE c.status != 'rejected'"
        )
        args: list = []
        if p.get("kind"):
            sql += " AND c.kind=?"
            args.append(p["kind"])
        if p.get("text"):
            sql += " AND (c.src_text LIKE ? OR c.dst_text LIKE ? OR c.quote LIKE ?)"
            args += [f"%{p['text']}%"] * 3
        rows = [
            {
                "text": f"[{r['status']}] {r['src_text']} —{r['kind']}→ {r['dst_text']}"
                + (f' — "{r["quote"][:120]}"' if r["quote"] else ""),
                "note_slug": r["src_slug"] or r["dst_slug"],
            }
            for r in db.q(sql + " ORDER BY c.id DESC LIMIT 10", args)
        ]
        return _blocks(rows) or _blocks([{"text": "(no matching claims)"}])
    if name == "patterns":
        rows = [
            {"text": f"{p['label']} — recurring in {p['support']} documents", "note_slug": None}
            for p in patterns.listing()
        ]
        return _blocks(rows) or _blocks([{"text": "(no recurring patterns yet)"}])
    if name == "communities":
        sql = "SELECT * FROM communities"
        args: list = []
        if "level" in p:
            sql += " WHERE level=?"
            args.append(p["level"])
        rows = []
        for c in db.q(sql + " ORDER BY size DESC LIMIT 10", args):
            members = json.loads(c["members_json"] or "[]")
            rows.append(
                {
                    "text": f"Theme ({c['size']} notes): {c['label']} — {c['summary'] or '(no summary)'}",
                    "note_slug": members[0] if members else None,
                }
            )
        return _blocks(rows) or _blocks([{"text": "(no communities yet — run consolidate)"}])
    if name == "external":
        rows = [
            {"text": f"{r['term']}: {r['summary']} ({r['url']})", "note_slug": r["note_slug"]}
            for r in db.q(
                "SELECT e.term, e.summary, e.url, n.slug AS note_slug FROM external_concepts e"
                " LEFT JOIN notes n ON n.id=e.note_id WHERE e.term LIKE ? LIMIT 5",
                (f"%{p['text']}%",),
            )
        ]
        return _blocks(rows) or _blocks([{"text": "(no external context for this term)"}])
    if name == "search":
        from .retrieval import search

        hits = await search(p["query"], limit=p.get("limit", 8), expand=True)
        return _blocks(
            [
                {
                    "text": h["text"],
                    "note_slug": h["note_slug"],
                    "path": h["path"],
                    "page": h["page"],
                    "snippet": h["snippet"],
                }
                for h in hits
            ]
        )
    return []


PLANNER_PROMPT = """You pick query templates for a question against a personal knowledge graph.

Available templates (name: role):
{templates}

Question: {question}

Pick 1 to 3 template calls whose combined results answer the question (a single call is
usual; decomposition is for questions with several distinct parts). Fill only the listed
params. For 'search' use the question's key terms as query.

Respond with ONLY a JSON object: {{"steps": [{{"template": "...", "params": {{...}}}}]}}
Use {{"steps": []}} when nothing fits (e.g. pure chit-chat)."""


def parse_plan(raw: str) -> list[tuple[str, dict]]:
    """Lenient JSON extraction -> [(template, params)] (pure). Bad entries drop."""
    try:
        data = json.loads(raw[raw.index("{") : raw.rindex("}") + 1])
    except (ValueError, json.JSONDecodeError):
        return []
    steps = data.get("steps") if isinstance(data, dict) else None
    out = []
    for s in steps if isinstance(steps, list) else []:
        if not isinstance(s, dict) or not isinstance(s.get("template"), str):
            continue
        params = s.get("params") if isinstance(s.get("params"), dict) else {}
        out.append((s["template"], params))
        if len(out) >= 3:
            break
    return out


def planner_prompt(question: str) -> str:
    """The planner's prompt: template catalog + question."""
    return PLANNER_PROMPT.format(
        templates="\n".join(f"- {n}: {d}" for n, d in TEMPLATES.items()), question=question
    )
