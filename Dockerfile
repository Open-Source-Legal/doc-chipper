# syntax=docker/dockerfile:1
# Two images from one source tree:
#
#   docker build --target service .     job service: `serve` / `worker` roles (default)
#   docker build --target extractor .   stateless extractor: core only, no FastAPI,
#                                       uvicorn, Redis client or LlamaParse
#
# spaCy models for the plain-text parser's sentence chunker, pinned by hash.
# Set INSTALL_SPACY_LG=false for a ~400MB smaller image (then select
# en_core_web_sm per request via the chunker "model" option).
ARG INSTALL_SPACY_LG=true
ARG SPACY_SM="en_core_web_sm @ https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl#sha256=1932429db727d4bff3deed6b34cfc05df17794f4a52eeb26cf8928f7c1a0fb85"
ARG SPACY_LG="en_core_web_lg @ https://github.com/explosion/spacy-models/releases/download/en_core_web_lg-3.8.0/en_core_web_lg-3.8.0-py3-none-any.whl#sha256=293e9547a655b25499198ab15a525b05b9407a75f10255e405e8c3854329ab63"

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

RUN useradd --create-home --uid 10001 doc-chipper
WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE ./
COPY src ./src

# --- extractor ------------------------------------------------------------------
# No hosted parsers (llamaparse) and no service stack, so a no-egress unit cannot
# select one even by misconfiguration. Run with a tmpfs temp dir, e.g.
#   docker run -i --rm --read-only --tmpfs /tmp doc-chipper-extractor --stdio --require-tmpfs
FROM base AS extractor
ARG INSTALL_SPACY_LG
ARG SPACY_SM
ARG SPACY_LG
RUN pip install ".[pdf,thumbnails,text]" \
    && pip install "$SPACY_SM" \
    && if [ "$INSTALL_SPACY_LG" = "true" ]; then pip install "$SPACY_LG"; fi \
    && install -d -o doc-chipper -g doc-chipper -m 0700 /run/doc-chipper
ENV DOC_CHIPPER_TMPDIR=/tmp
USER doc-chipper
ENTRYPOINT ["doc-chipper", "extractor"]
CMD ["--stdio", "--require-tmpfs"]

# --- service (last, so a plain `docker build .` builds it) ------------------------
FROM base AS service
ARG INSTALL_SPACY_LG
ARG SPACY_SM
ARG SPACY_LG
RUN pip install ".[all]" \
    && pip install "$SPACY_SM" \
    && if [ "$INSTALL_SPACY_LG" = "true" ]; then pip install "$SPACY_LG"; fi
USER doc-chipper

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD curl -fsS http://localhost:8000/healthz || exit 1

ENTRYPOINT ["doc-chipper"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8000"]
