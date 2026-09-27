# syntax=docker/dockerfile:1
# Gremlins parsing service: one image, two roles (`serve` / `worker`).
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# poppler-utils: pdf2image rasterisation (thumbnails, image crops).
# libglib2.0-0: runtime dependency of opencv-python-headless.
RUN apt-get update \
    && apt-get install -y --no-install-recommends poppler-utils libglib2.0-0 curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY src ./src
RUN pip install ".[all]"

# spaCy models for the plain-text parser's sentence chunker, pinned by hash.
# Set INSTALL_SPACY_LG=false for a ~400MB smaller image (then select
# en_core_web_sm per job via the chunker "model" option).
ARG INSTALL_SPACY_LG=true
RUN pip install \
      "en_core_web_sm @ https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl#sha256=1932429db727d4bff3deed6b34cfc05df17794f4a52eeb26cf8928f7c1a0fb85" \
    && if [ "$INSTALL_SPACY_LG" = "true" ]; then pip install \
      "en_core_web_lg @ https://github.com/explosion/spacy-models/releases/download/en_core_web_lg-3.8.0/en_core_web_lg-3.8.0-py3-none-any.whl#sha256=293e9547a655b25499198ab15a525b05b9407a75f10255e405e8c3854329ab63"; fi

RUN useradd --create-home --uid 10001 gremlins
USER gremlins

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD curl -fsS http://localhost:8000/healthz || exit 1

ENTRYPOINT ["gremlins"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8000"]
