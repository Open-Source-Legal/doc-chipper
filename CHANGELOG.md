# Changelog

## 0.4.1

- Doc Chipper now requires `contract-data-model>=0.1.1,<0.2` and re-exports
  the shared compact PAWLS v2 types. The extractor keeps its existing JSON
  format, offset handling and expanded fallback for oversized pages.

## 0.4.0

### Changed

- **The export types come from `contract-data-model`.**
  `doc_chipper/types/dicts.py` was a hand-kept copy of OpenContracts'
  `types/dicts.py`. Both projects now depend on
  [`contract-data-model`](https://github.com/Open-Source-Legal/contract-data-model)
  (`>=0.1,<0.2`), and `doc_chipper.types.dicts` and `doc_chipper.types.enums`
  re-export it, so every import path and type name still works. No shape
  changes. `tests/unit/test_shared_types.py` checks text, Markdown and PDF
  pipeline output against the JSON Schema that package ships.
  Installing Doc Chipper now installs `contract-data-model`; an application
  that pins both must pin a `0.1` release of it.

## 0.3.1

### Fixed

- **A PDF with no pages is a permanent error.** 0.3.0's
  `BaseChunkedParser.parse_pdf_bytes` raised a bare `IndexError` on one,
  which a host reads as an unexpected failure and retries.
  `BaseChunkedParser.plan_chunks` now raises a permanent
  `DocumentParsingError`, so the whole-document parse and a host that fans
  chunks out fail the same way, before any request to the parser service.

## 0.3.0

### Added

- **A host can fan chunks out itself.** `BaseChunkedParser.plan_chunks`,
  `parse_chunk` and `reassemble_chunks` make the same parse as
  `parse_pdf_bytes`, for an application that runs each chunk as its own task.
  `parse_chunk` applies the component settings and makes one attempt;
  `reassemble_chunks` accepts a generator, so results can be loaded one at a
  time.
- **A host can set the image limits.**
  `utils/pdf_token_extraction.py::configure_image_limits` replaces the
  per-image and per-document size limits and the garbage-collection interval
  read from `DOC_CHIPPER_*` environment variables.

## 0.2.0

### Fixed

- **A busy parser or converter service no longer fails a document for good.**
  Docling, Docxodus, Warp-Ingest and Gotenberg treated every 4xx as permanent.
  408 and 429 are now transient, through the shared
  `core/exceptions.py::is_transient_http_status`. Docling's content-failure
  signatures apply to 5xx bodies only.
- **Secrets stay out of logs.** Docling, the text parser and the PDF and text
  thumbnailers logged their kwargs unredacted. A `SECRET` settings field also
  appeared in the `Settings` repr unless declared with `repr=False`;
  `PipelineComponentBase` now drops it when the subclass is defined.

Both fixes were made in OpenContracts after the pipeline was extracted.

### Changed

- pypdf 7 is allowed (`pypdf>=6.0,<8`). OpenContracts requires `pypdf>=7.2`.

## 0.1.0

### Renamed to Doc Chipper

- The project was called Gremlins and had no release under that name. Every
  name changed with it:
  - distribution `doc-chipper`, import package `doc_chipper`, command
    `doc-chipper`;
  - entry-point groups `doc_chipper.<kind>`;
  - environment variables `DOC_CHIPPER_*`;
  - `DocChipperError`, `DocChipperClient`, `DocChipperJobFailed`;
  - webhook headers `X-Doc-Chipper-Signature` and `X-Doc-Chipper-Timestamp`;
  - image paths `doc-chipper-image:<content_hash>`;
  - provenance key `doc_chipper_version`.

### License

- Doc Chipper is now MIT-licensed. It was AGPL-3.0-only. MIT projects such as
  OpenContracts can import it as a library. `NOTICE` lists the licences of the
  optional `[msg]` and `[pst]` dependencies.

### Mail containers ([#3](https://github.com/Open-Source-Legal/doc-chipper/issues/3))

- `mbox`, `msg` and `pst` expanders return bounded children without running
  extraction on them. PST preserves folder paths; MSG shares email metadata
  and body handling. MSG and PST readers are optional `[msg]` / `[pst]` extras.

### Stampers ([#2](https://github.com/Open-Source-Legal/doc-chipper/issues/2))

- **A new component kind, `doc_chipper.stampers`,** marks exported files so a
  leaked copy can be traced back to its export. `stamp(document, token,
  **options)` embeds a caller-signed, opaque token; `read(document)` returns it.
  - `pdf`: XMP and Info entries as an incremental update. Optional invisible
    text, and an optional visible `banner` or `diagonal` mark drawn as an
    annotation.
  - `docx`: a custom XML part and a custom document property.
  - `image`: a PNG `tEXt` chunk or a JPEG XMP segment, pixel data untouched.
- Stamps never change text, token positions or structure, and are
  deterministic. Restamping replaces the earlier stamp.
- Library: `doc_chipper.stamping.stamp_document` / `read_stamp`. Extractor: new
  `stamp` and `read_stamp` ops, with `ExtractorClient.stamp` / `read_stamp`.
- Restamping handles XML namespace aliases and office-renamed DOCX parts.
  DOCX reads and copies are bounded; invisible PDF stamps remain readable
  after metadata stripping, and visible marks respect cropped pages.

### Stateless extraction for embedders ([#1](https://github.com/Open-Source-Legal/doc-chipper/issues/1))

- **Stateless extractor (G1).** `doc-chipper extractor` is a warm worker process
  that talks over stdio or a Unix socket and persists nothing. It returns the
  export, the thumbnail and the converted PDF. See [docs/extractor.md](docs/extractor.md).
- **Coded diagnostics (G2).** `diagnostics: [{code, page?, detail}]` sits next
  to `warnings`. The codes are `encrypted`, `corrupt`, `unsupported`, `partial`
  and `ocr_low_confidence`.
- **Offsets and provenance (G5).** PAWLs tokens can carry their character span
  in `content`. Each result records the Doc Chipper version, the components used,
  the parser service image digests and a hash of the settings (secrets excluded).
- **Images out of line (G6).** Images can come back as separate outputs instead
  of base64 inside tokens, and PAWLs can be compacted. Both are on by default in
  the extractor.
- **Flagging enrichers (G7).** `repeated_header_footer`, `hyphen_join` and
  `language` add annotations and leave `content` unchanged.
- **Expanders (G3).** A new component kind with `email` (`.eml`) and `zip`.
  Each returns the container's record plus its children, and the caller drives
  any recursion. MSG, MBOX and PST are tracked in
  [#3](https://github.com/Open-Source-Legal/doc-chipper/issues/3).
- **Hidden content and redactions (G4).** `docx_hidden_content` flags tracked
  changes, comments and hidden text at document level (`doc_labels` plus a
  diagnostic). Span-level flags wait on Docxodus emitting revision offsets.
  `pdf_redaction` flags redactions that leak and labels the tokens under them
  `LEAKY_REDACTION`.
