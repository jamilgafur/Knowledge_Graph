"""Every LLM/embedding call in the system goes through here — that's the audit story."""

from __future__ import annotations

import asyncio
import time

import httpx

from . import config
from .audit import llm_run

_timeout = httpx.Timeout(300.0, connect=10.0)


def _sync_post(url: str, payload: dict) -> dict:
    with httpx.Client(timeout=_timeout) as client:
        r = client.post(url, json=payload)
        r.raise_for_status()
        return r.json()


async def _post(url: str, payload: dict) -> dict:
    # transient connection errors happen when ollama swaps/reloads models under VRAM pressure
    last_err: Exception | None = None
    for attempt, backoff in ((0, 2), (1, 5), (2, 10)):
        try:
            async with httpx.AsyncClient(timeout=_timeout) as client:
                r = await client.post(url, json=payload)
                r.raise_for_status()
                return r.json()
        except httpx.TransportError as e:
            # any transport failure (connect, read/write mid-response, pool) is transient when
            # ollama swaps models under VRAM pressure — retry with backoff
            last_err = e
            await asyncio.sleep(backoff * (attempt + 1))
        except httpx.HTTPStatusError as e:
            if e.response.status_code < 500:
                raise  # 4xx is the caller's bug; retrying won't help
            last_err = e  # model reload under VRAM pressure: transient, retry like a connect error
            await asyncio.sleep(backoff * (attempt + 1))
        except (RuntimeError, httpx.HTTPError):
            # async httpx needs a running loop on some paths; fall back to sync off-thread
            ret = await asyncio.to_thread(_sync_post, url, payload)
            return ret
    raise last_err  # type: ignore[misc]


async def chat(
    prompt: str,
    purpose: str,
    subject: str = "",
    system: str = "",
    temperature: float = 0.2,
    model: str | None = None,
) -> str:
    """One non-streaming ollama completion, logged to llm_runs; returns just the response text
    (tokens/latency go to the log). Transient connect/5xx errors retry with backoff before raising."""
    cfg = config.get()
    model = model or cfg["models"]["chat"]
    url = cfg["ollama_url"].rstrip("/") + "/api/generate"
    payload = {
        "model": model,
        "prompt": prompt,
        "system": system,
        "stream": False,
        "options": {"temperature": temperature},
    }
    t0 = time.time()
    resp = await _post(url, payload)
    latency = int((time.time() - t0) * 1000)
    text = resp.get("response", "")
    llm_run(
        model,
        purpose,
        prompt if system == "" else f"[system]\n{system}\n[prompt]\n{prompt}",
        text,
        resp.get("prompt_eval_count", 0),
        resp.get("eval_count", 0),
        latency,
        subject,
    )
    return text


def _fmt_prefix(template: str, text: str, title: str = "") -> str:
    """Task prompt for one input: a plain prefix is prepended (nomic-style), a '{title}'/
    '{text}' template fills its slots (EmbeddingGemma-style 'title: … | text: …')."""
    if "{text}" in template:
        return template.replace("{title}", title or "none").replace("{text}", text)
    return template + text


def prefix_texts(texts: list[str], kind: str = "doc", titles: list[str] | None = None) -> list[str]:
    """Task prefixes (nomic-style): queries and stored documents belong to different prompt
    spaces for embedding models trained with them ('search_query: ' vs 'search_document: ').
    titles feeds the '{title}' slot of template document prefixes."""
    cfg = config.get()
    template = cfg["embed_query_prefix"] if kind == "query" else cfg["embed_document_prefix"]
    if not template:
        return list(texts)
    return [
        _fmt_prefix(template, t, titles[i] if titles and i < len(titles) else "") for i, t in enumerate(texts)
    ]


async def embed(
    texts: list[str],
    purpose: str = "embed",
    subject: str = "",
    kind: str = "doc",
    titles: list[str] | None = None,
    images: list[str | None] | None = None,
) -> list[list[float]]:
    """Embed texts via ollama /api/embed. Degrades to [] instead of raising when the model is
    down (callers fall back to FTS-only); the failure is logged as an embed_error llm_run.
    kind="query" for search/tag lookup texts, "doc" (default) for anything stored in an index.
    images[i] = base64 picture for a multimodal embed model (same 768-d space as text);
    text-only models can't see it — ingest still gives them the OCR text."""
    cfg = config.get()
    model = cfg["models"]["embed"]
    url = cfg["ollama_url"].rstrip("/") + "/api/embed"
    bodies = prefix_texts(texts, kind, titles)
    inputs: list = []
    n_img = 0
    for i, body in enumerate(bodies):
        img = images[i] if images and i < len(images) else None
        if img:
            n_img += 1
            # multimodal input entry: text slot only when there is text; media takes no prefix
            inputs.append({"text": body, "image": img} if texts[i].strip() else {"image": img})
        else:
            inputs.append(body)
    t0 = time.time()

    async def _attempt(payload_inputs: list) -> dict:
        return await _post(url, {"model": model, "input": payload_inputs})

    try:
        resp = await _attempt(inputs)
    except Exception as e:
        if n_img:
            # a text-only embed model 501s on picture inputs (ollama): drop the media and
            # retry, so ingest falls back to the OCR text exactly as documented
            inputs = [b if isinstance(b, str) else str(b.get("text", "")) for b in inputs]
            try:
                resp = await _attempt(inputs)
            except Exception as e2:
                llm_run(
                    model,
                    "embed_error",
                    f"<{len(texts)} texts>",
                    f"ERROR {e2}",
                    0,
                    0,
                    int((time.time() - t0) * 1000),
                    subject,
                )
                return []
        else:
            # degrade to FTS-only retrieval etc. instead of failing the whole call site
            llm_run(
                model,
                "embed_error",
                f"<{len(texts)} texts>",
                f"ERROR {e}",
                0,
                0,
                int((time.time() - t0) * 1000),
                subject,
            )
            return []
    latency = int((time.time() - t0) * 1000)
    llm_run(
        model,
        purpose,
        f"<{len(texts)} texts, {sum(len(t) for t in texts)} chars, {n_img} images>",
        f"<{len(resp.get('embeddings', []))} embeddings>",
        0,
        resp.get("prompt_eval_count", 0),
        latency,
        subject,
    )
    return resp.get("embeddings", [])


def _models_ready(available: list[str], cfg_models: dict) -> bool:
    """Are the configured models actually present? ('llama3.1:8b' matches 'llama3.1:8b' or
    '...:latest' entries.) Lets /api/health say 'warmup pending' instead of looking broken."""
    have = {m.split(":")[0] for m in available} | set(available)
    return all(m in have or f"{m.split(':')[0]}:latest" in available for m in cfg_models.values())


async def health() -> dict:
    """{ok, ready, available_models} — ready=False with ok=True means the configured models are
    not pulled yet (warmup pending), not that ollama is broken. Never raises; errors come back
    in the dict."""
    cfg = config.get()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.get(cfg["ollama_url"].rstrip("/") + "/api/tags")
            models = [m["name"] for m in r.json().get("models", [])]
        return {"ok": True, "ready": _models_ready(models, cfg["models"]), "available_models": models}
    except Exception as e:
        return {"ok": False, "ready": False, "error": str(e)}
