# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Doc Chipper (`doc-chipper`, package `doc_chipper` under `src/`) is OpenContracts' document-parsing pipeline extracted into a standalone project: a Python library of parsers/converters/enrichers/thumbnailers plus an HTTP job service (FastAPI API + Redis-backed workers). The contract is bytes in → `OpenContractDocExport` out. The export types are declared in the `contract-data-model` package, which OpenContracts shares; `doc_chipper/types/dicts.py` and `enums.py` re-export it. Change a shape there, not here (`tests/unit/test_shared_types.py` checks pipeline output against its JSON Schema). Doc Chipper is MIT-licensed, like the OpenContracts code it was ported from (see `NOTICE`).

## Commands

```bash
uv venv && uv pip install -e ".[dev]"
uv pip install "en_core_web_sm @ https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl"

.venv/bin/pytest                                         # all tests (poppler-utils needed for PDF rasterisation)
.venv/bin/pytest tests/unit/test_registry.py::test_name  # single test
.venv/bin/pytest --cov=src/doc_chipper --cov-report=term-missing:skip-covered   # what CI runs

uvx ruff@0.16.9 check src tests scripts                  # CI pins this ruff version and includes scripts/
uvx ruff@0.16.9 format --check src tests scripts

python scripts/gen_components_doc.py > docs/components.md   # regenerate after changing any component Settings
docker compose up --build                                   # API :8000 + worker + Redis (TXT/Markdown only)
docker compose --profile parsers up --build                 # + Docling, Docxodus, Gotenberg
python scripts/e2e_smoke.py --url http://localhost:8000     # against a running stack
```

CLI (`doc_chipper.cli`): `doc-chipper serve [--with-worker] [--access-log]`, `doc-chipper worker`, `doc-chipper extractor [--stdio | --socket PATH] [--max-documents N] [--require-tmpfs]`, `doc-chipper parse <file>`, `doc-chipper components`.

```bash
docker build --target extractor .                          # core-only image (no FastAPI/Redis/LlamaParse); `service` is the default/last stage
docker compose --profile extractor up --build              # extractor on a Unix socket in a volume
```

Tests needing `en_core_web_lg` (text parser's default model) are marked `requires_spacy_model` (`tests/helpers.py`) and skip when absent. `tests/conftest.py` autouse-strips `DOC_CHIPPER_*`, `DOCLING_*`, `LLAMAPARSE_*`, `WARP_INGEST_*`, `DOCXODUS_*`, `GOTENBERG_*` env vars; if you add a component with a new env-var prefix, add it there. Service tests (`tests/service/conftest.py`) parametrize the `store` fixture over `MemoryJobStore` and `RedisJobStore` on fakeredis, so store behavior must match across both; they use paragraph chunking (`PARAGRAPH_TEXT_SETTINGS`) to avoid needing spaCy, and drive the `Worker` manually rather than running a background thread.

## Architecture

**Components and registry.** Six kinds — parsers, converters, enrichers, thumbnailers, expanders, stampers — each with an abstract base in `doc_chipper/core/` deriving from `PipelineComponentBase` (`core/base_component.py`). Built-ins are registered via entry points in `pyproject.toml` (`doc_chipper.parsers`, `doc_chipper.converters`, `doc_chipper.enrichers`, `doc_chipper.thumbnailers`, `doc_chipper.expanders`, `doc_chipper.stampers`) — exactly the mechanism third-party plugins use. `registry.py` discovers and lazily loads them. Adding or renaming a built-in means editing `pyproject.toml` **and reinstalling** (`uv pip install -e .`) so entry-point metadata updates. Library callers may resolve dotted class paths; the HTTP service passes `allow_class_paths=False` and only resolves registered names (security boundary).

**Component settings.** Each component declares a nested `Settings` dataclass whose fields carry `metadata={"pipeline_setting": PipelineSetting(...)}` (`core/settings_schema.py`) with type (incl. `secret`), description and `env_var`. Resolution per field: explicit `component_settings` → env var → default; call-time kwargs to `parse_document` override that. The schema drives `GET /v1/components`, `doc-chipper components` and `docs/components.md` (generated — don't hand-edit). Secret defaults are stripped from public schemas.

**Parsers.** Implement `_parse_document_impl(document: DocumentInput, **kwargs)`; `BaseParser.parse_document` wraps it. `DocumentInput` (`core/document.py`) carries bytes + MIME type/file type. `BaseChunkedParser` (`core/chunked_parser.py` + `chunk_reassembler.py`) splits large PDFs into page ranges, parses in parallel, and reassembles with overlap handling (used by Docling). Most parsers are thin clients of external microservices (Docling, Docxodus, Warp-Ingest, Gotenberg, LlamaParse); `text` (spaCy chunkers in `parsers/text_chunkers.py`) and `markdown` run in-process. PDF annotations are `TOKEN_LABEL` anchored to PAWLs tokens; text-like formats use `SPAN_LABEL` character spans. PDF token extraction/matching/images live in `doc_chipper/utils/`; extracted images inline as base64 unless an `ImageStore` is registered.

**Core vs front ends.** Core is everything except `doc_chipper.service` and `doc_chipper.client`; it must never import them or FastAPI/uvicorn/redis/pydantic-settings/multipart (`tests/unit/test_core_boundary.py` runs a subprocess with those imports blocked, over core modules and every registered component). Two front ends consume the same `Extraction` contract: `doc_chipper.service` (stateful job service) and `doc_chipper.extractor` (stateless worker process, stdlib + core only). Shared front-end logic lives in core: `doc_chipper.extraction` (`Extraction`, `Diagnostic`, `Provenance`, `classify_error` — the one place that decides transient vs permanent), `doc_chipper.options` (`PipelineOptions.from_dict` reads only request fields; routing tables and `allow_class_paths` are trusted kwargs), `doc_chipper.policy` (`check_settings`, `component_kinds`; `service.security` re-exports the old `check_job_settings`/`JobSettingsRejected` names), `registry.component_catalog`.

**Pipeline** (`pipeline.py`, `run_pipeline`/`extract` + `PipelineOptions`): (expand →) convert → parse → [token offsets] → enrich → [hoist images, compact PAWLs] → thumbnail. Output-shape options (`images`, `compact_pawls`, `token_offsets`) default off in core/service and on in the extractor. Components call `self.report(code, detail, page)`; the pipeline collects diagnostics per stage (enricher/thumbnailer failures add `partial`) and builds `Provenance` (`provenance.py`: settings hash excludes secrets, URL/host/endpoint fields and `service_image_digest`). Enrichers flag, never rewrite `content`/tokens (G7). Expanders return record + children; the pipeline never recurses. Parser defaults to file-type routing (`constants.DEFAULT_PARSERS`). Only parsing is fatal (and conversion when requested/required); enricher and thumbnailer failures are appended to `result.warnings` and skipped. Errors carry `is_transient` (`core/exceptions.py`), which the worker uses for retry decisions.

**Service** (`doc_chipper/service/`):
- `app.py` — FastAPI: submit returns job id + one-time access key; status/result via poll, SSE, or signed webhook. `security.py` hashes access keys, compares in constant time, returns uniform 404s, and enforces `DOC_CHIPPER_JOB_SETTINGS_POLICY` (per-job settings can't touch secrets or URL/host/endpoint fields — SSRF guard).
- `store.py` — `JobStore` ABC with `MemoryJobStore` (`memory://`, single-process dev only) and `RedisJobStore`. Everything (record, blobs, append-only event log, queue) is TTL'd. Claiming is `BLMOVE` into a processing list plus a heartbeat-renewed lease; a reaper requeues jobs whose lease lapsed (at-least-once, with an attempt cap).
- `worker.py` — claims jobs, builds `PipelineOptions` from the job record + `ServiceSettings`, runs the pipeline, retries transient failures with exponential backoff up to `max_attempts`.
- `webhooks.py` — HMAC-signed callbacks; refuses non-public hosts unless `DOC_CHIPPER_WEBHOOK_ALLOW_PRIVATE_HOSTS`.
- `config.py` — `ServiceSettings` from `DOC_CHIPPER_*` env vars (full table in README).

**Extractor** (`doc_chipper/extractor/`): `protocol.py` (u32be header length · JSON header · raw parts, no base64), `server.py` (`Extractor.handle/serve`: hello/extract/shutdown, per-request temp dir set as `tempfile.tempdir` and removed before responding, `--require-tmpfs` via `/proc/mounts`, `--max-documents` recycling), `__main__.py` (stdio fd shuffle — must happen before components import — and the Unix-socket loop), `client.py` (`ExtractorClient`). Tests in `tests/extractor/` run the loop over a `socketpair` with stub components registered by patching `registry._discover` (`stubs.register_stubs`); subprocess tests go through `tests/extractor/bootstrap.py`. Protocol reference: `docs/extractor.md`.

**Logging rule.** Components must never log document text (or snippets, tokens, titles) — logs leave the extractor sandbox unencrypted. Don't print to stdout.

API and workers are stateless; SSE replays the event log from `Last-Event-ID`. `doc_chipper/client.py` is the Python client (`DocChipperClient.submit/wait/events`).

## Docs to keep in sync

`README.md` (components table, config table), `docs/components.md` (generated), `docs/writing-components.md` (plugin authoring), `docs/opencontracts-integration.md`, `docs/extractor.md` (extractor wire protocol).

## Code and PR standards

- **TDD.** Write a failing test first, then the code that makes it pass. Every PR ships tests for what it changes.
- **Tests must be meaningful.** Each test must fail if the behavior it covers breaks. Don't write tests that pass vacuously or only restate the implementation. Don't duplicate coverage that an existing test or parametrization already provides; extend it instead.
- **DRY and SOLID.** Reuse existing helpers and fixtures before writing new ones. Keep each class and function to one responsibility.
- **Small diffs, terse code.** Change only what the task needs: no drive-by refactors, no speculative options. Keep code, comments, commit messages and PR text concise.
- **Every PR description** is short, human-readable prose covering:
  - **Why:** the problem or issue that prompted it.
  - **What:** the change, in a few bullets.
  - **Verification:** the tests added and the commands run, with their results.

## Git conventions

- Never add AI attribution to commits, PRs or code: no `Co-Authored-By: Claude …` trailers, no "Generated with Claude Code", no "Authored by Claude" or equivalent.
- Never commit `docs/superpowers/`.
