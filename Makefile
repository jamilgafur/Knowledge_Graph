COMPOSE := docker compose -f compose.yml
PYIMAGE := python:3.12-slim
FEIMAGE := node:22-alpine
# compose names volumes <project>_brain_data with project = the directory name
DATAVOL := $(notdir $(CURDIR))_brain_data
# same sources root the app mounts; without it the eval container "repairs" the live
# folder registry to a scratch path (identity.ensure sees no /sources mount)
SRCROOT := $(or $(SOURCES_ROOT),$(SOURCE_DIR),./papers)

up:        ## start the brain (rebuilds) — models come from the shared GPU ollama
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

models:    ## pull required models into the shared ollama (../ollama)
	docker exec ollama ollama pull llama3.1:8b
	docker exec ollama ollama pull embeddinggemma-2:440m

scan:      ## trigger a source scan+ingest
	curl -s -X POST localhost:8000/api/scan -H 'content-type: application/json' -d '{}'

bench-llm: ## benchmark the local ollama models on service-shaped LLM tasks
	docker run --rm --network home-server-net -v "$$PWD/scripts:/s:ro" $(PYIMAGE) python /s/bench_llm.py

test:      ## unit + smoke gates (no LLM needed)
	docker run --rm -v "$$PWD/backend:/app" -w /app $(PYIMAGE) sh -c \
	  "pip install -q httpx pydantic pymupdf pillow python-docx trafilatura sqlite-vec >/dev/null 2>&1 \
	   && python tests/test_core.py && python tests/smoke_pipeline.py"

eval:      ## retrieval quality + floor calibration against the live volume (needs ollama)
	docker run --rm --network home-server-net -v "$$PWD/backend:/app" -v $(DATAVOL):/data -v $(SRCROOT):/sources:ro -w /app $(PYIMAGE) sh -c \
	  "pip install -q httpx pydantic pymupdf pillow python-docx trafilatura sqlite-vec >/dev/null 2>&1 \
	   && python tests/eval_retrieval.py --check-labels && python tests/eval_retrieval.py --probe"

lint:      ## ruff check + format check (backend)
	docker run --rm -v "$$PWD/backend:/app" -w /app $(PYIMAGE) sh -c \
	  "pip install -q 'ruff==0.14.*' >/dev/null 2>&1 && ruff check . && ruff format --check ."

fe-build:  ## frontend typecheck + production build
	docker run --rm -v "$$PWD/frontend:/fe" -w /fe $(FEIMAGE) sh -c \
	  "npm ci >/dev/null 2>&1 && npx tsc --noEmit && npm run build"

docs:      ## sphinx docs -> docs/_build/html
	docker run --rm -v "$$PWD:/repo" -w /repo/docs $(PYIMAGE) sh -c \
	  "pip install -q -r requirements.txt >/dev/null 2>&1 \
	   && python -m sphinx -W --keep-going -b html . _build/html"

verify:    ## all offline gates (test + lint + fe-build + docs)
	$(MAKE) test && $(MAKE) lint && $(MAKE) fe-build && $(MAKE) docs

e2e:       ## live gates against a running stack
	./scripts/verify_e2e.sh

logs:
	$(COMPOSE) logs -f --tail=100

help:
	@grep -E '^[a-zA-Z_-]+:.*?##' Makefile | awk -F':.*?##' '{printf "  make %-10s %s\n", $$1, $$2}'

.PHONY: up down models scan bench-llm test lint fe-build docs verify e2e logs help
