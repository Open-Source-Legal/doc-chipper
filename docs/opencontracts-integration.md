# Using Gremlins output in OpenContracts

Gremlins' result is `OpenContractDocExport`, the exact type OpenContracts'
parsers returned before extraction (`gremlins/types/dicts.py` is kept
identical to `opencontractserver/types/dicts.py`). OpenContracts persists that
shape with `opencontractserver/pipeline/base/parser.py::BaseParser.save_parsed_data`.
That step (label creation, annotation/relationship import, structural
annotation sets, PAWLs compaction) intentionally stayed in OpenContracts.

## Integration shape

A thin OpenContracts parser can delegate the parse to a Gremlins service and
keep OpenContracts' persistence unchanged:

1. `_parse_document_impl(user_id, doc_id)` reads the document bytes from
   storage.
2. It submits them via `gremlins.client.GremlinsClient.submit(...)`, passing
   `document_id=str(doc_id)` and the parser/enrichers OpenContracts has
   configured for the MIME type.
3. It waits (`client.wait(job)`) or, from Celery, polls on retry; or it passes
   a `callback_url` pointing at an OpenContracts endpoint that verifies
   `X-Gremlins-Signature` and fetches the result with the stored access key.
4. It returns the export; `process_document` → `save_parsed_data` runs
   exactly as before.

Transient/permanent semantics carry across: a failed job's
`error.transient` maps to `DocumentParsingError(is_transient=...)`.

## Differences from the in-tree pipeline

- Parser settings come from the Gremlins service's environment (or per-job
  `settings`), not from OpenContracts' `PipelineSettings` database row.
- Chunked Docling parsing runs chunks in a thread pool inside one worker
  rather than as a Celery chord.
- Extracted images are inline base64 in PAWLs image tokens unless the host
  registers an `ImageStore`.
- Call-time kwargs override component settings. In OpenContracts, component
  settings won (its issue #2115). Gremlins has no legacy seed channel, so the
  most specific input wins.
