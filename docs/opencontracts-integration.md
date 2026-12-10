# Using Doc Chipper output in OpenContracts

Doc Chipper's result is `OpenContractDocExport`, the exact type OpenContracts'
parsers returned before extraction. Both projects take it from the
[`contract-data-model`](https://github.com/Open-Source-Legal/contract-data-model)
package. OpenContracts persists that
shape with `opencontractserver/pipeline/base/parser.py::BaseParser.save_parsed_data`.
That step (label creation, annotation/relationship import, structural
annotation sets, PAWLs compaction) intentionally stayed in OpenContracts.

## Integration shape

A thin OpenContracts parser can delegate the parse to a Doc Chipper service and
keep OpenContracts' persistence unchanged:

1. `_parse_document_impl(user_id, doc_id)` reads the document bytes from
   storage.
2. It submits them via `doc_chipper.client.DocChipperClient.submit(...)`, passing
   `document_id=str(doc_id)` and the parser/enrichers OpenContracts has
   configured for the MIME type.
3. It waits (`client.wait(job)`) or, from Celery, polls on retry; or it passes
   a `callback_url` pointing at an OpenContracts endpoint that verifies
   `X-Doc-Chipper-Signature` and fetches the result with the stored access key.
4. It returns the export; `process_document` → `save_parsed_data` runs
   exactly as before.

Transient/permanent semantics carry across: a failed job's
`error.transient` maps to `DocumentParsingError(is_transient=...)`.
`error.code` (`encrypted`, `corrupt`, `unsupported`) and the job's
`diagnostics` can be surfaced to users as they are.

## Optional output shapes

The service defaults produce exactly the export OpenContracts has always
imported. Three job options change it, and all three are safe to enable:

- **`compact_pawls: true`**: `pawls_file_content` arrives in compact v2 form.
  OpenContracts' readers go through `expand_pawls_pages`, which accepts both
  forms. Compact pages may carry an `"o"` offsets array, which older readers
  ignore.
- **`token_offsets: true`**: tokens gain `char_start`/`char_end`. These are
  `NotRequired` fields on `PawlsTokenPythonType`; OpenContracts ignores them.
- **`images: "separate"`**: image tokens carry
  `image_path: "doc-chipper-image:<content_hash>"` instead of `base64_data`.
  - Fetch each image from `GET /v1/jobs/{id}/images/{content_hash}` and
    either store it where OpenContracts' image loader looks, or re-inline it
    (`doc_chipper.images.inline_images`) before `save_parsed_data`.
  - Leave this option off if OpenContracts should keep receiving inline
    images.

Diagnostics and provenance live on the job, not inside the export, so the
import contract is unchanged.

## Differences from the in-tree pipeline

- Parser settings come from the Doc Chipper service's environment (or per-job
  `settings`), not from OpenContracts' `PipelineSettings` database row.
- Chunked Docling parsing runs chunks in a thread pool inside one worker
  rather than as a Celery chord. A host keeps its own fan-out with
  `core/chunked_parser.py::BaseChunkedParser.plan_chunks`, `parse_chunk` and
  `reassemble_chunks`.
- Extracted images are inline base64 in PAWLs image tokens unless the host
  registers an `ImageStore`. Image size limits come from `DOC_CHIPPER_*`
  environment variables unless the host calls
  `utils/pdf_token_extraction.py::configure_image_limits`.
- Call-time kwargs override component settings. In OpenContracts, component
  settings won (its issue #2115). Doc Chipper has no legacy seed channel, so the
  most specific input wins.
