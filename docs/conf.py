"""Sphinx configuration for the second-brain documentation.

The docs build with mocked third-party imports on purpose: the runtime deps
(fastapi, pymupdf, ...) are heavy and irrelevant to the API reference, so autodoc
imports the app against stubs. This keeps the docs build to one small pip install.
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.abspath("../backend"))

# app.main mounts the SPA directory at import time; point it somewhere that always exists
os.environ.setdefault("BRAIN_FRONTEND_DIR", tempfile.gettempdir())

project = "second-brain"
author = "second-brain contributors"
copyright = "2026"

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.napoleon",
    "sphinx.ext.viewcode",
]

# imported at autodoc time but never executed by the docs build
autodoc_mock_imports = [
    "fastapi",
    "starlette",
    "pydantic",
    "httpx",
    "uvicorn",
    "sqlite_vec",
    "fitz",
    "PIL",
    "docx",
    "trafilatura",
    "multipart",
]

autodoc_member_order = "bysource"
templates_path = ["_templates"]
exclude_patterns = ["_build"]

# bundled with sphinx: no extra dependency
html_theme = "alabaster"
html_theme_options = {
    "description": "self-evolving knowledge graph for research papers",
    "github_user": "second-brain",
    "github_repo": "second-brain",
}
