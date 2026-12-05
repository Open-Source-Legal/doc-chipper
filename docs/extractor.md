# The stateless extractor

`doc-chipper extractor` is a second front end over the same pipeline the job
service runs. It exists for embedders that must not persist document plaintext
anywhere outside their own keys, such as a sandboxed DMS unit. It takes bytes
in and returns an extraction out. It keeps no Redis, no access keys, no
webhooks and no blob store.

```
doc-chipper extractor [--stdio | --socket PATH] [--max-documents N] [--require-tmpfs]
                   [--tmpdir DIR] [--settings-policy safe|all|none]
                   [--default-converter NAME] [--log-level LEVEL]
```

The extractor imports only the standard library and Doc Chipper core. The
`extractor` Docker target (`docker build --target extractor .`) installs
`.[pdf,thumbnails,text]` only, with no FastAPI, uvicorn, Redis client or
LlamaParse. `tests/unit/test_core_boundary.py` enforces this.

## Process model

- **Warm and sequential.** One process handles one request at a time.
  - It keeps loaded code and models, such as spaCy pipelines.
  - It keeps nothing about documents between requests.
  - Run a pool of processes for concurrency.
- **Recycling.** After `--max-documents N` `extract`, `stamp` or `read_stamp`
  requests, the process
  finishes the current response and exits 0.
  - Failed extractions count toward N.
  - `hello` does not.
- **Temp files.** Each request runs in a fresh directory under
  `--tmpdir` / `$DOC_CHIPPER_TMPDIR`.
  - For the duration of the request, that directory is the process temp dir
    (`tempfile.tempdir` and `TMPDIR`), so library temp files land there.
  - The directory is removed *before* the response is written.
  - If removal fails, the process answers with a `TempCleanupError` and exits 1.
  - A process killed with SIGKILL can't clean up. At startup, each extractor
    removes `doc-chipper-req-*` dirs whose lock nobody holds.
    - Each live request holds an exclusive `flock` on its dir, so ownership
      holds across containers and PID namespaces.
    - A pool can therefore share one tmpfs. POSIX only.
- **`--require-tmpfs`.** The process refuses to start (exit 2) unless the
  temp dir is on `tmpfs` or `ramfs`, as read from `/proc/mounts`. Use it in
  production. Without the flag, a disk-backed temp dir only logs a warning.
- **No image store.** Extracted images come back in the response (see
  `images` below).
- **Logs go to stderr.** Components must never log document text.
- **stdout is for frames only.** In stdio mode the process moves the real
  stdin/stdout aside at startup.
  - fd 1 then points at stderr and fd 0 at `/dev/null`.
  - A stray `print()` or progress bar cannot corrupt the frame stream.
- **Deadlines and resource limits belong to the caller.** Kill the process;
  use cgroups. SIGTERM unwinds through the request's temp-dir cleanup.
- **Security defaults.**
  - Only registered component names resolve, never dotted class paths.
  - Per-request settings follow the `safe` policy: no secrets, and no
    URL/host/endpoint fields. It is the same check the service applies
    (`doc_chipper.policy.check_settings`).
  - Parser endpoints come from the environment, not from requests.

## Wire protocol

Stdio and Unix sockets use the same framing. Binary data is never
base64-encoded.

```
frame   := u32be header_len · header (UTF-8 JSON object) · part*
header  := {"id": str, "op": str, ..., "parts": [{"name": str, "length": int, "type": str}]}
```

Parts follow the header in the order the header lists them. A response echoes
the request's `id`.

`doc_chipper/extractor/protocol.py` uses only the standard library. You can
vendor it, or use `doc_chipper.extractor.ExtractorClient`:

```python
from doc_chipper.extractor import ExtractorClient, ExtractorError

with ExtractorClient.spawn(["--max-documents", "100"]) as client:
    client.hello()
    try:
        result = client.extract(pdf_bytes, "application/pdf", filename="a.pdf")
    except ExtractorError as e:
        e.transient, e.code, e.diagnostics
    result.export, result.diagnostics, result.images, result.converted_pdf
```

### Requests

| op | header fields | parts |
|---|---|---|
| `hello` | none | none |
| `extract` | `mime_type`, `filename?`, `title?`, `document_id?`, `options?` | `input` |
| `stamp` | `mime_type`, `filename?`, `document_id?`, `token`, `stamper?`, `options?` | `input` |
| `read_stamp` | `mime_type`, `filename?`, `stamper?` | `input` |
| `shutdown` | none | none |

`options` has the same shape as the service's job options. It is parsed by
`PipelineOptions.from_dict`:

| field | type | default |
|---|---|---|
| `parser` | string | route by file type |
| `converter` | string | `--default-converter` |
| `enrichers` | list of strings | `[]` |
| `thumbnail` / `thumbnailer` | bool / string | `false` / route by file type |
| `expander` | string (`zip`, `email`, `mbox`, `msg`, `pst`) | none |
| `settings` | `{component: {setting: value}}` | `{}` |
| `parser_kwargs` | object | `{}` |
| `images` | `"separate"` / `"inline"` | `"separate"` |
| `compact_pawls` | bool | `true` |
| `token_offsets` | bool | `true` |

Unknown fields are rejected. The last three are the extractor's own output
defaults. The job service and library defaults are `inline`, `false` and
`false`.

- **`images: "separate"`**
  - Each extracted image leaves its PAWLs token.
  - The token keeps `content_hash`/`format` and gains
    `image_path: "doc-chipper-image:<content_hash>"`.
  - The bytes arrive as an `image:<content_hash>` part, deduplicated.
  - The move happens after enrichers run, so enrichers see the classic export.
    `doc_chipper.images.inline_images` reverses it.
- **`compact_pawls: true`**
  - `pawls_file_content` is compact v2 (`{"v": 2, "p": [...]}`, see
    `doc_chipper.utils.compact_pawls`).
  - Pages with offsets carry `"o"`, a list parallel to `"t"` of each token's
    `char_start` (`null` where unknown).
  - `expand_pawls_pages` restores them.
- **`token_offsets: true`**
  - Text tokens gain `char_start`/`char_end`, with
    `content[char_start:char_end] == text`.
  - Offsets are exact when the parser built `content` from its tokens (the
    pdfplumber paths).
  - For services whose `content` adds markup, a token gets offsets only when
    it aligns unambiguously. It never gets wrong ones.

### Responses

`hello` returns:

```json
{"ok": true, "version": "0.1.0", "protocol": 1, "pid": 4242, "components": {"parsers": […], …}}
```

`extract` success returns this header:

```json
{"ok": true, "parser": "docling", "converted_by": null, "enrichers_applied": [],
 "diagnostics": [], "provenance": null, "warnings": [], "timings": {"parse": 1.9}}
```

It carries these parts:

| part | type | when |
|---|---|---|
| `export` | `application/json` | always: the `OpenContractDocExport` |
| `thumbnail` | `image/png` / `image/jpeg` | when requested and rendered |
| `converted_pdf` | `application/pdf` | when a converter ran |
| `image:<content_hash>` | `image/png` / `image/jpeg` | one per distinct image, with `images: "separate"` |
| `child:<n>` | the child's MIME type | one per child, when an `expander` opened the document |

- **Expanded containers.** When an `expander` handles the document, the
  header also carries:
  - `expanded_by`, the expander's name.
  - `record`, for example email headers or an archive listing.
  - `children`: `[{"index", "filename", "mime_type", "title", "metadata"}]`,
    matching the `child:<n>` parts.

  `export` is the container's parsed body (an email's text), or an empty
  export when it has none. The caller extracts each child with a new `extract`
  request, so it controls recursion depth and fan-out.
- **`diagnostics`**: `[{"code", "detail", "page", "component"}]`.
  - Components report codes such as `ocr_low_confidence`.
  - A skipped enricher or thumbnailer adds `partial`.
- **`provenance`**: `{"doc_chipper_version", "components", "service_images",
  "settings_hash"}`.
  - `components` maps each role (`parser`, `converter`, `enricher.0`, …,
    `thumbnailer`) to `name=module:Class`.
  - `settings_hash` is SHA-256 over canonical JSON of the resolved settings of
    every component used, plus the parser kwargs and the applied enricher list.
    Secrets, URL/host/endpoint fields and `service_image_digest` are excluded,
    so identical output hashes the same in every trust zone.
  - `service_images` maps a component to its service's image digest, from
    `*_SERVICE_IMAGE_DIGEST` in the deployment. Requests cannot set it.

`stamp` embeds `token` in the `input` file and returns it as an `output` part
(same MIME type), with `{"ok": true, "stamper": "pdf"}`. `read_stamp` returns
`{"ok": true, "stamper": "pdf", "token": "…"}`, or `"token": null` for an
unstamped file.

- **The token is opaque.** The caller creates and signs it; the extractor never
  holds a key, so it cannot forge a stamp. It must be printable ASCII, at most
  4096 characters.
- **`stamper`** defaults to the registered stamper for `mime_type` (`pdf`,
  `docx`, `image`). Dotted class paths are refused.
- **`options`** are the stamper's settings (see
  [components.md](components.md#stampers)), for example
  `{"visible_mark": "banner", "visible_text": "Produced to Acme LLP"}` or
  `{"invisible_text": true}` for PDF. Unknown options are rejected.
- **Stamps never change content.** Text, token positions and structure stay
  the same, so a stamped copy lines up with the original's export. PDF's
  `invisible_text` is the exception: it adds the token to the text layer.
- **Deterministic.** The same bytes, token and options give the same output.
  Stamping a stamped file replaces the earlier stamp.
- **Metadata handling.** XML is matched by namespace, and DOCX stamp parts
  are found through relationships even after an office application renames
  them. PDF invisible stamps can be read after metadata stripping if the
  marked content streams remain intact; restamping removes earlier page
  marks even when their metadata is gone. Visible marks use the CropBox.
- **Limits.** DOCX is limited to 10,000 members, 64 MiB per uncompressed
  member and 256 MiB total. XML metadata is limited to 8 MiB; DTDs are
  unsupported. Violations are permanent errors.

Any failure returns this header, and the process keeps serving:

```json
{"ok": false,
 "error": {"type": "DocumentParsingError", "message": "…", "transient": false, "code": "encrypted"},
 "diagnostics": []}
```

- `transient` comes from `doc_chipper.classify_error`. The job worker makes its
  retry decisions with the same function.
- `code` is a diagnostic code, when known:
  - `encrypted`: a password-protected PDF, detected before any parser runs.
  - `corrupt`: pypdf cannot open the PDF and the parser failed too.
  - `unsupported`: no parser or converter handles the format.
  - Any code the failing component set.
- `diagnostics` holds what was reported before the failure.
- Requests that are well framed but malformed (a missing `input` part, an
  unknown op, bad options) get `ok: false` with `transient: false`.
- Frames the process cannot parse get one `ProtocolError` response
  (`transient: false`), and then the connection closes, because the stream is
  no longer aligned.
  - In stdio mode the process then exits 1, which distinguishes it from a
    normal recycle (exit 0).
  - The parts in one frame may total at most 4 GiB.

## Running it

```bash
# Local, stdio:
doc-chipper extractor --stdio

# Container, stdio, tmpfs temp dir:
docker build --target extractor -t doc-chipper-extractor .
docker run -i --rm --read-only --tmpfs /tmp doc-chipper-extractor          # --stdio --require-tmpfs

# Compose (Unix socket in the extractor-socket volume):
docker compose --profile extractor up --build
```

Parser endpoints (`DOCLING_PARSER_SERVICE_URL` and so on) come from the
environment, as in the service. See [components.md](components.md).
