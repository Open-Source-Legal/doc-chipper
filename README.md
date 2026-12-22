# Doc Chipper

Stateless, containerized document parsing — and the Python framework behind it.

Send a PDF, DOCX, TXT or Markdown file. Get back a **job id** and a one-time
**access key**. Then either **poll** for the result or **subscribe** to a
Server-Sent Events stream (or a signed webhook). The result is an
`OpenContractDocExport`: extracted text, a PAWLs token layer with bounding
boxes, structural annotations and relationships.

Doc Chipper is the document-processing pipeline of
[OpenContracts](https://github.com/Open-Source-Legal/OpenContracts) extracted
into a standalone project. Parsers, base classes, types and tests were carried
over. The Django/Celery/database coupling was replaced with a bytes-in /
export-out contract, so the same components run embedded in any Python stack
or behind the HTTP service.

- [Quick start](#quick-start)
- [HTTP API](#http-api)
- [Library use](#library-use)
- [Stateless extractor](#stateless-extractor)
- [Components](#components)
- [Writing a component (plugins)](#writing-a-component)
- [Configuration](#configuration)
- [Architecture & security](#architecture)
- [Output format](#output-format)
- [Development](#development)

## Quick start

```bash
docker compose up --build            # API on :8000 + worker + Redis
curl -s localhost:8000/healthz
```

That stack parses TXT and Markdown with no extra services. For PDF, DOCX and
legacy formats, start the parser microservices too:

```bash
docker compose --profile parsers up --build         # + Docling (PDF), Docxodus (DOCX), Gotenberg (convert)
docker compose --profile warp-ingest up --build     # + Warp-Ingest (alternative PDF parser)
docker compose up --scale worker=4                  # scale workers horizontally
```

Submit, then poll:

```bash
curl -s -F file=@contract.pdf localhost:8000/v1/jobs
# {"job_id":"9f1c…","access_key":"Qm8…","status":"queued","links":{…}}

curl -s -H "X-Access-Key: Qm8…" localhost:8000/v1/jobs/9f1c…          # status
curl -s -H "X-Access-Key: Qm8…" localhost:8000/v1/jobs/9f1c…/result   # export JSON
```

Or subscribe:

```bash
curl -N -H "X-Access-Key: Qm8…" localhost:8000/v1/jobs/9f1c…/events
# id: 1  event: status    data: {"status":"queued",…}
# id: 2  event: status    data: {"status":"running",…}
# id: 3  event: progress  data: {"data":{"stage":"parsing","parser":"docling"},…}
# id: 4  event: status    data: {"status":"succeeded",…}
```

Parse a file locally, without the service:

```bash
pip install "doc-chipper[pdf,text]"
doc-chipper parse contract.txt --settings '{"text": {"chunkers": [{"name": "paragraph"}]}}' --pretty
```

(The text parser's default sentence chunker needs a spaCy model:
`python -m spacy download en_core_web_lg`. The distribution is named
`doc-chipper`; the import name is `doc_chipper`.)

## HTTP API

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `POST` | `/v1/jobs` | API key (if configured) | Submit a document. Returns `job_id`, `access_key` (shown once), links. |
| `GET` | `/v1/jobs/{id}` | access key | Status, stage, attempts, error (with `code`), timings, parser used, warnings, `diagnostics`, `provenance`. |
| `GET` | `/v1/jobs/{id}/result` | access key | The `OpenContractDocExport`. `409` until the job succeeds. |
| `GET` | `/v1/jobs/{id}/thumbnail` | access key | Thumbnail image, if `thumbnail: true` was requested. |
| `GET` | `/v1/jobs/{id}/converted` | access key | The converter's PDF output, when a converter ran (`has_converted`). |
| `GET` | `/v1/jobs/{id}/images/{hash}` | access key | An out-of-line image (`images: "separate"`); the job's `images` lists the hashes. |
| `GET` | `/v1/jobs/{id}/events` | access key | SSE stream. Replays history, then live events; ends on a terminal status. Resume with `Last-Event-ID`. |
| `DELETE` | `/v1/jobs/{id}` | access key | Cancel a queued/running job, or delete a finished one. |
| `GET` | `/v1/components` | — | Registered components, their settings schemas and routing defaults. |
| `GET` | `/healthz`, `/readyz` | — | Liveness; readiness (store reachable). |

Interactive OpenAPI docs are served at `/docs`.

**Submitting** (`multipart/form-data`):

| Field | Required | Meaning |
|---|---|---|
| `file` | yes | The document. MIME type comes from the extension, falling back to the part's content type. |
| `options` | no | JSON. See below. |
| `callback_url` | no | Webhook called when the job finishes. |
| `title`, `document_id` | no | Echoed into the export (`title`) and webhook (`document_id`). |

```json
{
  "parser": "warp_ingest",
  "converter": "gotenberg",
  "enrichers": ["pdf_outline"],
  "thumbnail": true,
  "settings": {"docling": {"force_ocr": true}},
  "parser_kwargs": {},
  "images": "inline",
  "compact_pawls": false,
  "token_offsets": false
}
```

Every field is optional. The last three choose the output shape. The
defaults give the classic export.

- `images: "separate"` moves extracted images out of the PAWLs tokens. Each
  token then carries `image_path: "doc-chipper-image:<content_hash>"`; fetch the
  bytes from `/images/{hash}`.
- `compact_pawls` emits compact v2 PAWLs.
- `token_offsets` adds `char_start`/`char_end` into `content` to each text
  token. Without `parser`, the document routes by file type
(`pdf→docling`, `docx→docxodus`, `txt→text`, `md→markdown`; override with
`DOC_CHIPPER_DEFAULT_PARSERS`).

**Access keys.** Each job gets a random 256-bit key. The service stores only
its SHA-256 hash and compares in constant time. Send it as `X-Access-Key`, or
as `?access_key=` for browser `EventSource`, which cannot set headers. A wrong
key, a missing key and an unknown job all return the same `404`. Persist the
`job_id` and key if another process will collect the result.

**Webhooks.** When a job finishes, `callback_url` receives
`{"event":"job.finished","job_id","status","document_id","finished_at","error"}`.
The payload never includes the result or the access key. With
`DOC_CHIPPER_WEBHOOK_SECRET` set, requests carry `X-Doc-Chipper-Timestamp` and
`X-Doc-Chipper-Signature: sha256=HMAC_SHA256(secret, "<timestamp>.<body>")`.
Callback URLs must be public `http(s)`; hosts resolving to private, loopback
or link-local addresses are refused, both at submit and at delivery.

**Retries.** Transient failures (timeouts, connection errors, 5xx or a busy
408/429 from a parser service) are retried with exponential backoff up to
`DOC_CHIPPER_MAX_ATTEMPTS`. Permanent failures (corrupt file, unsupported format,
any other 4xx) fail immediately. `error.transient` in the status says which kind it was.
`error.code` says why, when known: `encrypted` (password-protected PDF),
`corrupt`, or `unsupported`.

**Diagnostics and provenance.** `diagnostics` lists coded observations, such
as `{"code": "partial", "detail": "Enricher 'pdf_outline' failed; …"}`. It is
kept for failed jobs too. `provenance` records the Doc Chipper version, each
component used and a `settings_hash`. The hash covers the resolved settings,
excluding secrets and endpoint fields, so it serves as a stage version.
`service_images` records the parser services' image digests when the
deployment sets `*_SERVICE_IMAGE_DIGEST` (for example
`DOCLING_SERVICE_IMAGE_DIGEST`).

### Python client

```python
from doc_chipper.client import DocChipperClient

with DocChipperClient("http://localhost:8000", api_key="…") as client:
    job = client.submit("contract.pdf", enrichers=["pdf_outline"], thumbnail=True)
    export = client.wait(job)              # poll
    for event in client.events(job):       # or subscribe
        print(event["type"], event["status"], event["data"])
```

## Library use

The components work without the service.

```python
from doc_chipper import DocumentInput, get_parser
from doc_chipper.pipeline import PipelineOptions, run_pipeline

doc = DocumentInput.from_path("contract.pdf", title="MSA")

# One component:
export = get_parser("docling", {"service_url": "http://localhost:5001/parse/"}).parse_document(doc)

# The whole pipeline (convert → parse → enrich → thumbnail):
result = run_pipeline(doc, PipelineOptions(enrichers=["pdf_outline"], thumbnail=True))
result.export, result.thumbnail, result.warnings, result.timings
result.converted_pdf  # the converter's PDF output, when a converter ran
result.diagnostics, result.provenance

# Extractor-style output: images out of line, compact PAWLs, token offsets.
result = run_pipeline(
    doc, PipelineOptions(images="separate", compact_pawls=True, token_offsets=True)
)
result.images  # {content_hash: ImageOutput(data, format)}
```

`run_pipeline` (also exposed as `doc_chipper.extract`) returns a
`doc_chipper.extraction.Extraction`; `PipelineResult` is a deprecated alias.
Failures raise `DocChipperError` subclasses. `doc_chipper.classify_error(exc)`
returns `(transient, code)`, the same decision the job worker uses for
retries.

Settings resolve per field: explicit `component_settings` → the field's
environment variable → the dataclass default. Call-time kwargs to
`parse_document(doc, **kwargs)` override resolved settings. Extracted PDF
images are inlined as base64 in their PAWLs tokens. To store them elsewhere,
register an `ImageStore` (`doc_chipper.utils.image_store.set_image_store`).

An application that embeds the library can also keep two things under its own
control:

- **Image limits.** The per-image and per-document size limits come from
  `DOC_CHIPPER_MAX_IMAGE_SIZE_BYTES` and `DOC_CHIPPER_MAX_TOTAL_IMAGES_SIZE_BYTES`.
  A host with its own settings sets them with
  `doc_chipper.utils.pdf_token_extraction.configure_image_limits(...)`.
- **Chunk fan-out.** A chunked parser (`docling`) parses every chunk in the
  calling process. A host that fans chunks out itself, across a task queue for
  example, makes the same parse from `plan_chunks(pdf_bytes)`,
  `parse_chunk(...)` once per chunk, and `reassemble_chunks(...)`. `parse_chunk`
  does not retry; the host decides from the error's `is_transient`.

## Stateless extractor

For embedders that must not let plaintext persist outside their own keys,
`doc-chipper extractor` runs the same pipeline as a warm worker process, with no
Redis, access keys or webhooks. You drive it over stdio or a Unix socket with
length-prefixed frames: a JSON header followed by raw binary parts.

- It handles one request at a time.
- Each request gets a fresh temp dir, removed before the response is sent.
  `--require-tmpfs` refuses to start unless that dir is memory-backed.
- `--max-documents N` exits after N documents so the caller can recycle
  the process.

```bash
doc-chipper extractor --stdio --max-documents 100 --require-tmpfs
docker build --target extractor -t doc-chipper-extractor .   # core only: no FastAPI/Redis/LlamaParse
```

```python
from doc_chipper.extractor import ExtractorClient

with ExtractorClient.spawn() as client:
    result = client.extract(pdf_bytes, "application/pdf", filename="a.pdf")
```

The wire protocol and its guarantees are in [docs/extractor.md](docs/extractor.md).

## Components

| Kind | Name | Handles | Needs |
|---|---|---|---|
| parser | `docling` | PDF | Docling REST microservice. Chunks large PDFs and parses them in parallel. |
| parser | `warp_ingest` | PDF | Warp-Ingest service (deterministic, rule-based) |
| parser | `llamaparse` | PDF, DOCX | `doc-chipper[llamaparse]` + `LLAMAPARSE_API_KEY` |
| parser | `docxodus` | DOCX | Docxodus microservice |
| parser | `text` | TXT | `doc-chipper[text]` (spaCy). Sentence, paragraph or sliding-window chunkers. |
| parser | `markdown` | Markdown | — (stores the text as-is) |
| converter | `gotenberg` | doc, rtf, odt, ppt(x), xls(x), html, … → PDF | Gotenberg |
| enricher | `pdf_outline` | PDF | Turns PDF bookmarks into `OC_SECTION` annotations |
| enricher | `repeated_header_footer` | PDF | Flags running headers/footers (`REPEATED_HEADER`/`REPEATED_FOOTER`) |
| enricher | `hyphen_join` | PDF, TXT, Markdown, DOCX | Flags words split across line breaks (`HYPHENATED_WORD`, joined word in `long_description`) |
| enricher | `language` | PDF, TXT, Markdown, DOCX | Dominant language as a `LANGUAGE_<CODE>` doc label; other-language passages annotated |
| enricher | `pdf_redaction` | PDF | Flags leaky redactions (dark boxes or unapplied `/Redact` over extractable text): `leaky_redaction` diagnostic + `LEAKY_REDACTION` tokens. `doc-chipper[pdf]` |
| enricher | `docx_hidden_content` | DOCX | Flags tracked changes, comments and hidden text: `hidden_content` diagnostic + `HAS_*` doc labels |
| expander | `zip` | ZIP | Each member becomes a child document (size and count limits) |
| expander | `email` | `.eml` (RFC 822) | Headers as the record, the text as the body, attachments and forwarded messages as children |
| expander | `mbox` | MBOX | One intact RFC 822 message per child; stdlib only |
| expander | `msg` | Outlook MSG | `doc-chipper[msg]`; email metadata, text body and attachment children |
| expander | `pst` | Outlook PST | `doc-chipper[pst]` (native libpff); RFC 822 message children with folder paths |
| thumbnailer | `pdf`, `docx`, `text` | first page / embedded thumbnail / rendered text | `doc-chipper[thumbnails]` |
| stamper | `pdf` | PDF | XMP + Info entry as an incremental update; optional invisible text and visible `banner`/`diagonal` mark (an annotation) |
| stamper | `docx` | DOCX | Custom XML part + custom document property |
| stamper | `image` | PNG, JPEG | PNG `tEXt` chunk / JPEG XMP segment; pixel data untouched |

Each component's settings, and the environment variables that feed them, are
listed by `GET /v1/components` and `doc-chipper components`.
[docs/components.md](docs/components.md) has the full table.

The flagging enrichers never rewrite `content` or tokens. They add
structural annotations and leave the choice to hide or join to the consumer,
so character offsets stay valid.

**Expanders.** Library and extractor callers pass `expander` (for example
`PipelineOptions(expander="email")`). The result's `record` and `children`
describe the container, and `export` is its parsed body, if it has one. The
caller extracts each child itself, which keeps recursion depth and fan-out
under the caller's control. The job service does not run expanders yet.

MBOX and PST records list `messages` with a `path` and either a `child`
index or a `skipped` reason; PST also lists `folders`. Each child's
`metadata.container_path` preserves its location. Expand returned `.eml`
children with `email`; embedded MSG attachments remain `.msg` files.
All expanders use `max_children` and `max_total_bytes` and report skipped
members. Mailbox byte limits include serialized message headers and attachments.
MSG and PST readers load only when used; installing `[pst]` may require a C compiler.

**Stampers.** A stamper embeds a caller-created, caller-signed token in a file
so a leaked copy can be traced to its export, and reads it back. Doc Chipper never
signs or interprets the token. Stamps never change text, token positions or
structure, and the same input gives the same output. Library callers use
`doc_chipper.stamping.stamp_document(document, token, **options)` and
`read_stamp(document)`; the extractor has matching `stamp` and `read_stamp`
ops. The job service does not stamp.

Stamp metadata is matched by XML namespace, so restamping also works after
metadata has been reformatted or DOCX custom XML parts have been renamed by
an office application. PDF invisible text can be read after XMP and Info
metadata are removed, provided the marked content streams remain intact.
Visible PDF marks are placed inside the page's CropBox. DOCX processing is
limited to 10,000 members, 64 MiB per uncompressed member and 256 MiB total;
XML metadata parsed by stampers is limited to 8 MiB and cannot contain DTDs.

**Not included:** OpenContracts' embedders, rerankers, LLM providers,
authority-source providers and the export post-processor (PDF redaction).
Those operate on stored corpora, not on parsing, and stay in OpenContracts.

## Writing a component

Subclass a base class and register it under an entry-point group. The HTTP
service picks up any installed package that registers there.

```python
# my_pkg/parsers.py
from dataclasses import dataclass, field
from doc_chipper.core.parser import BaseParser
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.core.settings_schema import PipelineSetting, SettingType

class MyParser(BaseParser):
    title = "My Parser"
    supported_file_types = [FileTypeEnum.PDF]

    @dataclass
    class Settings:
        endpoint: str = field(default="", metadata={"pipeline_setting": PipelineSetting(
            setting_type=SettingType.REQUIRED, required=True,
            description="Where to send PDFs", env_var="MY_PARSER_ENDPOINT")})

    def _parse_document_impl(self, document, **kwargs):
        ...  # document.data is the PDF's bytes; return an OpenContractDocExport
```

```toml
# my_pkg/pyproject.toml
[project.entry-points."doc_chipper.parsers"]
my_parser = "my_pkg.parsers:MyParser"
```

The groups are `doc_chipper.parsers`, `doc_chipper.converters`, `doc_chipper.enrichers`
and `doc_chipper.thumbnailers`. Base classes live in `doc_chipper.core`; subclass
`BaseChunkedParser` for page-range chunking with overlap-aware reassembly.
See [docs/writing-components.md](docs/writing-components.md).

## Configuration

Service settings are `DOC_CHIPPER_*` environment variables
(`doc_chipper/service/config.py`):

| Variable | Default | |
|---|---|---|
| `DOC_CHIPPER_REDIS_URL` | `memory://` | Job store. `memory://` is single-process dev only; use Redis whenever API and workers are separate processes. |
| `DOC_CHIPPER_API_KEYS` | *(empty)* | Comma-separated submission keys (`Authorization: Bearer …` or `X-API-Key`). Empty = open submission. |
| `DOC_CHIPPER_MAX_UPLOAD_BYTES` | 100 MiB | Upload cap (`413` above it). |
| `DOC_CHIPPER_JOB_TTL_SECONDS` | 86400 | Everything about a job — record, input, result, events — expires after this. |
| `DOC_CHIPPER_MAX_ATTEMPTS` / `DOC_CHIPPER_RETRY_BACKOFF_SECONDS` | 3 / 5 | Retry policy for transient failures. |
| `DOC_CHIPPER_WORKER_CONCURRENCY` | 2 | Jobs processed concurrently per worker process. |
| `DOC_CHIPPER_LEASE_SECONDS` | 60 | Worker lease. A dead worker's job is requeued after its lease lapses. |
| `DOC_CHIPPER_JOB_SETTINGS_POLICY` | `safe` | Per-job `settings`: `safe` (no secrets, no URL/host/endpoint fields), `all`, or `none`. |
| `DOC_CHIPPER_ALLOWED_PARSERS` / `DOC_CHIPPER_ALLOWED_ENRICHERS` | *(all)* | Restrict what clients may select. |
| `DOC_CHIPPER_DEFAULT_PARSERS` | see above | JSON routing table, e.g. `{"pdf":"warp_ingest"}`. |
| `DOC_CHIPPER_DEFAULT_CONVERTER` | *(none)* | Converter applied to formats no parser handles (e.g. `gotenberg`). |
| `DOC_CHIPPER_WEBHOOK_SECRET` | *(none)* | HMAC key for webhook signatures. |
| `DOC_CHIPPER_WEBHOOKS_ENABLED` / `DOC_CHIPPER_WEBHOOK_ALLOW_PRIVATE_HOSTS` | true / false | |

The extractor has no `DOC_CHIPPER_*` settings besides `DOC_CHIPPER_TMPDIR`, the
parent of its per-request temp dirs. Everything else is a command-line flag
(`doc-chipper extractor --help`).

Component settings use each component's own variables (for example
`DOCLING_PARSER_SERVICE_URL` or `LLAMAPARSE_API_KEY`). They are listed in
[docs/components.md](docs/components.md).

## Architecture

Doc Chipper core is the pipeline, the components, `doc_chipper.extraction`,
`doc_chipper.options` and `doc_chipper.policy`. It has two front ends:

- **`doc_chipper.service`** is the job service below. It owns everything that
  outlives a request.
- **`doc_chipper.extractor`** keeps nothing.

Core never imports the service layer; `tests/unit/test_core_boundary.py`
enforces this.

```
client ──POST /v1/jobs──▶ API (stateless) ──▶ Redis: record, input blob, queue
   ▲                           │                        │
   │  poll / SSE / webhook      │                        ▼
   └───────────────────────────┴──── Redis ◀── Worker(s): convert → parse → enrich → thumbnail
                                                          │
                                           Docling / Docxodus / Warp-Ingest / Gotenberg / LlamaParse
```

- **Stateless processes.** The API and workers keep no job state. Records,
  blobs (input, result, thumbnail), event logs and the queue live in Redis
  under a TTL. Any API replica can answer for any job.
- **At-least-once processing.** A worker claims a job with `BLMOVE` into a
  processing list and holds a heartbeat-renewed lease. If the worker dies, the
  lease lapses and a reaper requeues the job (tested by killing a worker
  mid-parse).
- **Event log, not pub/sub.** Each job has an append-only event list. SSE
  replays it from `Last-Event-ID`, so reconnecting clients miss nothing.
- **Security.** Access keys are hashed and compared in constant time, with a
  uniform 404. The HTTP API only resolves registered component names, never
  import paths. Per-job settings cannot touch secrets or redirect service
  URLs (SSRF). Callback URLs are resolved and refused if non-public. Uploads
  are size-capped. The HTTP access log is off by default because
  `?access_key=` would otherwise be written to it (`doc-chipper serve
  --access-log` turns it on). There is no built-in rate limiting; put a
  gateway in front for that.

## Output format

Results are `OpenContractDocExport`, declared in
[`contract-data-model`](https://github.com/Open-Source-Legal/contract-data-model)
(the `TypedDict`s OpenContracts shares, with their JSON Schema) and
re-exported as `doc_chipper.types.dicts.OpenContractDocExport`:

```jsonc
{
  "title": "…", "description": "…", "content": "full extracted text",
  "page_count": 23,
  "pawls_file_content": [{"page": {"width": 612, "height": 792, "index": 0},
                          "tokens": [{"x": 72.0, "y": 90.1, "width": 40.2, "height": 9.8, "text": "MASTER"}, …]}],
  "labelled_text": [{"id": "…", "annotationLabel": "SECTION_HEADER", "rawText": "…", "page": 0,
                     "annotation_json": {…}, "parent_id": null, "annotation_type": "TOKEN_LABEL",
                     "structural": true}],
  "relationships": [{"relationshipLabel": "…", "source_annotation_ids": […], "target_annotation_ids": […]}],
  "doc_labels": []
}
```

PDF annotations anchor to PAWLs tokens (`TOKEN_LABEL`). Text-like formats
anchor to character spans (`SPAN_LABEL`). See
[docs/opencontracts-integration.md](docs/opencontracts-integration.md) for
feeding results back into OpenContracts.

## Development

```bash
uv venv && uv pip install -e ".[dev]"
uv pip install "en_core_web_sm @ https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl"
.venv/bin/pytest                       # unit + service tests (poppler-utils recommended)
uvx ruff@0.16.9 check src tests scripts && uvx ruff@0.16.9 format --check src tests scripts
python scripts/e2e_smoke.py --url http://localhost:8000   # against a running compose stack
```

Tests that need `en_core_web_lg` (the text parser's default model) skip when
it isn't installed. The Docker image installs it.

Publishing a GitHub release tagged `v<version>` runs CI on that commit and
uploads the package to PyPI (`.github/workflows/publish.yml`).

## Part of the Open Source Legal stack

Open-source infrastructure for legal AI. Each project works on its own, and they are built to fit together.

| Layer | Project | What it does |
| --- | --- | --- |
| Backend | [OpenContracts](https://github.com/Open-Source-Legal/OpenContracts) | Document backend: ingestion, annotation, permissions, citation graph and agents behind GraphQL, REST and MCP |
| Parse | **Doc Chipper** (this repository) · [Warp-Ingest](https://github.com/Open-Source-Legal/Warp-Ingest) | PDF, DOCX and text in; text, token layout and structure out |
| Word | [Docxodus](https://github.com/JSv4/Docxodus) · [Python-Redlines](https://github.com/JSv4/Python-Redlines) | Render, edit and redline .docx with native tracked changes |
| Extract | [Tabula Razer](https://github.com/Open-Source-Legal/tabula-razer) | Run a fieldset across a corpus and get grounded JSONL per field |
| Data model | [contract-data-model](https://github.com/Open-Source-Legal/contract-data-model) | Token layers, annotations and relationships as Python types and JSON Schema |
| Display | [react-contract-annotate](https://github.com/Open-Source-Legal/react-contract-annotate) | Control-free React viewer and annotator for PDF and DOCX |

Recipe: [give an AI agent Word tracked changes](https://opensource.legal/articles/give-an-agent-word-tracked-changes). More projects and guides at [opensource.legal](https://opensource.legal).

## License

[MIT](LICENSE). Portions are derived from
[OpenContracts](https://github.com/Open-Source-Legal/OpenContracts), also MIT;
see [NOTICE](NOTICE).

The optional `[msg]` and `[pst]` extras install third-party packages under GPL
and LGPL terms. Doc Chipper does not bundle them.
