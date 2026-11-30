# Bases pinned by digest — bump deliberately, find digests with:
#   docker buildx imagetools inspect <image>:<tag>
FROM node:22-alpine@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a AS fe
WORKDIR /fe
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# --- backend + runtime ---
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
RUN apt-get update && apt-get install -y --no-install-recommends \
      tesseract-ocr libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt .
RUN pip install --no-cache-dir --no-compile -r requirements.txt  # .pyc unused: PYTHONDONTWRITEBYTECODE=1
COPY backend/app ./app
COPY --from=fe /fe/dist /frontend/dist
# non-root runtime; a fresh named /data volume inherits this ownership (see CHANGELOG
# for the one-liner to fix an existing root-owned volume)
RUN useradd --system --uid 1001 --create-home app && mkdir /data && chown app /data
ENV PYTHONDONTWRITEBYTECODE=1
USER app
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
