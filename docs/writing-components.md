# Writing components

Every component is a subclass of one base in `doc_chipper.core`:

| Kind | Base class | Implement | Public entry point |
|---|---|---|---|
| parser | `core/parser.py::BaseParser` | `_parse_document_impl(document, **kw) -> OpenContractDocExport \| None` | `parse_document(document, **kw)` |
| chunked PDF parser | `core/chunked_parser.py::BaseChunkedParser` | `_parse_single_chunk_impl(document, chunk_pdf_bytes, chunk_index, total_chunks, page_offset, **kw)` | `parse_document` |
| converter | `core/file_converter.py::BaseFileConverter` | `_convert_to_pdf_impl(file_bytes, filename, **kw) -> bytes \| None` | `convert(document)` |
| enricher | `core/enricher.py::BaseEnricher` | `_enrich_document_impl(document, export_data, **kw) -> OpenContractDocExport` | `enrich_document(document, export)` |
| thumbnailer | `core/thumbnailer.py::BaseThumbnailGenerator` | `_generate_thumbnail_impl(txt_content, pdf_bytes, **kw) -> (bytes, ext) \| None` | `generate_thumbnail(document)` |
| expander | `core/expander.py::BaseExpander` | `_expand_impl(document, **kw) -> Expansion(record, children, body)` | `expand(document)` |
| stamper | `core/stamper.py::BaseStamper` | `_stamp_impl(document, token, **kw) -> bytes`, `_read_impl(document) -> str \| None` | `stamp(document, token, **kw)`, `read(document)` |

`document` is a `core/document.py::DocumentInput` (bytes, filename,
mime_type, title, description, document_id, metadata). Components must not
touch storage or global state; return data and let the caller persist it.

## Settings

Declare a nested `Settings` dataclass; each field's
`metadata={"pipeline_setting": PipelineSetting(...)}` gives its type
(`REQUIRED` / `OPTIONAL` / `SECRET`), description and `env_var`. Resolution is
implemented in `core/base_component.py::PipelineComponentBase.get_component_settings`:
explicit `component_settings` → env var (type-coerced) → default. Read values
from `self.settings` (the dataclass instance) or from the merged `**kw`.

Under the service's `safe` per-job policy, clients may override any
non-secret setting whose name does not contain `url`, `host`, `endpoint`,
`base_uri` or `address` (`doc_chipper/policy.py::check_settings`). Name
settings that redirect network traffic accordingly.

## Errors

Raise `core/exceptions.py` errors with `is_transient` set honestly: `True` for
timeouts, 5xx and a busy 408/429 (the worker retries), `False` for bad input
and any other 4xx (the job fails at once). `is_transient_http_status` applies
that rule to a status code. A parser returning `None` becomes a transient
`DocumentParsingError`. Enrichers and thumbnailers may raise anything. The
pipeline then records a warning and a `partial` diagnostic, and continues.

When you know *why* a document failed, pass a diagnostic code:
`DocumentParsingError("…", is_transient=False, code="encrypted")`. The codes
are listed in `doc_chipper/extraction.py::DiagnosticCode`. For problems that
don't stop the parse, call `self.report(code, detail, page=None)`, for example
`self.report("ocr_low_confidence", "OCR confidence 0.41", page=3)`.

- The pipeline collects these into `Extraction.diagnostics`, tagged with your
  component's registered name.
- They reach both the extractor's response and the job's `diagnostics`.
- `report` is safe to call from chunked-parsing worker threads.

## Service-backed components

If your component calls a service the deployment runs itself, add
`service_image_digest: str = service_image_digest_setting("MYSVC_SERVICE_IMAGE_DIGEST")`
to its `Settings` (from `core/settings_schema.py`).

- The deployment sets the image digest there, and it is reported in
  `Extraction.provenance.service_images`.
- Requests can never set it.
- It is left out of `settings_hash`, like secrets and URL/host/endpoint
  fields.

## Logging and temp files

Never log document text, or anything derived from it such as snippets, tokens
or titles. Logs leave the extractor's sandbox unencrypted. Log sizes, counts,
page numbers and component names instead.

Create temp files with `tempfile`, and not in a hard-coded directory. The
extractor points `tempfile` at a per-request directory, which it removes after
each request. Don't print to stdout: in stdio mode the extractor redirects it,
but it is still noise.

## Flagging, not rewriting

Enrichers must not rewrite `content` or PAWLs tokens. Offsets, token indices
and downstream annotations all depend on them. To mark a running header, a
hyphenated word or a leaky redaction, add structural annotations or
`doc_labels`; `enrichers/_flagging.py` has helpers for both. Assert in tests
that `content` comes back byte-identical.

## Expanders

An expander opens a container document, such as an email or an archive.

- It declares `supported_mime_types` / `supported_extensions`.
- It returns an `Expansion`:
  - `record`: JSON-serializable metadata.
  - `children`: `DocumentInput`s.
  - `body`: optionally, a `DocumentInput` for the container's own text, which
    the pipeline parses as the container's export.
- The pipeline never recurses. Children go back to the caller on
  `Extraction.children`.
- Bound what you read, since containers are an easy decompression bomb.
  `expanders/_limits.py::Budget` does the accounting. `max_children` and
  `max_total_bytes` are deployment-only settings: the safe policy refuses
  them per request. Report skipped
  members with `self.report("partial" | "encrypted", …)`.

## Chunked parsing

`BaseChunkedParser` splits PDFs above `min_pages_for_chunking` into
`max_pages_per_chunk` ranges extended by `chunk_overlap` pages. It parses them
in a thread pool of `max_concurrent_chunks`, and `core/chunk_reassembler.py`
dedupes the overlap and re-links cross-chunk `parent_id`s and relationships.
Return chunk-local page indices; the base class offsets them.

## Registering

Add an entry point in your package's `pyproject.toml` under
`doc_chipper.parsers`, `doc_chipper.converters`, `doc_chipper.enrichers`,
`doc_chipper.thumbnailers` or `doc_chipper.expanders`. After installation it appears in
`doc-chipper components`, `GET /v1/components`, and is selectable by name in job
options. Routing defaults (`DOC_CHIPPER_DEFAULT_PARSERS`) can point file types
at it.

## Testing

Mirror `tests/unit/test_docling_parser.py`: build components with
`environ={}` (and `component_settings=`) so the host environment cannot leak
in, feed bytes via `tests/helpers.py::pdf_document`, and mock the HTTP layer.
