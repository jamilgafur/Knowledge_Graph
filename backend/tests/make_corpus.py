"""Generate a small mixed-format test corpus into ./corpus (md, txt, html, pdf).
Run inside the brain container or anywhere with pymupdf: python tests/make_corpus.py [dir]"""

import sys
from pathlib import Path

out = Path(sys.argv[1] if len(sys.argv) > 1 else "corpus")
out.mkdir(parents=True, exist_ok=True)

(out / "attention-paper.md").write_text("""# Attention Is All You Need

## Abstract
The dominant sequence transduction models are based on complex recurrent or convolutional
neural networks. We propose a new simple network architecture, the Transformer, based solely
on attention mechanisms, dispensing with recurrence and convolutions entirely.

## Architecture
The Transformer uses multi-head self-attention and positional encodings. Each layer has a
self-attention sublayer and a feed-forward sublayer with residual connections.
""")

(out / "graphene-notes.md").write_text("""# Graphene synthesis notes

Chemical vapor deposition on copper foil gives monolayer graphene. Transfer uses PMMA
support and FeCl3 etchant. Raman shows 2D/G ratio above 2 for monolayer.
Related: [[Transformer literature summaries]] are stored separately from lab notes.
""")

(out / "readme.txt").write_text(
    "This folder is a test corpus for the second-brain ingest pipeline.\n"
    "It contains markdown, plain text, HTML and PDF files about transformers and graphene.\n"
)

(out / "transformer-survey.html").write_text("""<html><head><title>Transformer Survey</title></head>
<body><h1>A Survey of Transformer Variants</h1>
<p>Since the original Transformer, variants include BERT (masked language modeling),
GPT (autoregressive decoding), and efficient variants such as Linformer and Performer
that reduce the quadratic attention cost.</p>
<h2>Efficiency</h2><p>Sparse attention patterns and kernel approximations dominate
the efficiency literature.</p></body></html>""")

try:
    import fitz  # pymupdf

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text(
        (72, 72),
        "Raman Spectroscopy of Graphene\n\n"
        "The Raman spectrum of graphene shows three main features: the D band at 1350 cm-1,\n"
        "the G band at 1580 cm-1 and the 2D band at 2700 cm-1. The 2D/G intensity ratio\n"
        "and the 2D band shape distinguish monolayer from few-layer graphene.\n\n"
        "References: Ferrari et al., PRL 2006.",
        fontsize=11,
    )
    doc.save(out / "raman-graphene.pdf")
    doc.close()
    print("pdf written")
except ImportError:
    print("pymupdf not installed; skipping pdf (fine for quick corpus)")

print(f"corpus ready in {out.resolve()}")
