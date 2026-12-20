"""Central constants for Doc Chipper.

Values that were hard-coded or scattered across the OpenContracts constants
package live here so every parser, converter and service module draws from a
single source of truth.
"""

from typing import Final

# --- MIME types --------------------------------------------------------------
PDF_MIME_TYPE = "application/pdf"
OCTET_STREAM_MIME_TYPE = "application/octet-stream"
TEXT_MIME_TYPE = "text/plain"
MARKDOWN_MIME_TYPE = "text/markdown"
DOCX_MIME_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

# Label type each MIME type's structural annotations anchor to. PDF parsers
# emit token-anchored annotations; text-like formats emit character spans.
TOKEN_LABEL = "TOKEN_LABEL"
SPAN_LABEL = "SPAN_LABEL"
RELATIONSHIP_LABEL = "RELATIONSHIP_LABEL"
DOC_TYPE_LABEL = "DOC_TYPE_LABEL"
# Every valid ``annotation_type`` value (the values of OpenContracts' ``LABEL_TYPES`` choices).
VALID_ANNOTATION_TYPES = frozenset({RELATIONSHIP_LABEL, DOC_TYPE_LABEL, TOKEN_LABEL, SPAN_LABEL})
ANNOTATION_LABELS = {
    PDF_MIME_TYPE: TOKEN_LABEL,
    "application/txt": SPAN_LABEL,
    TEXT_MIME_TYPE: SPAN_LABEL,
    MARKDOWN_MIME_TYPE: SPAN_LABEL,
    "text/x-python": SPAN_LABEL,
    DOCX_MIME_TYPE: SPAN_LABEL,
}

# --- Remote service timeouts ---------------------------------------------------
GOTENBERG_CONVERTER_REQUEST_TIMEOUT_SECONDS = 300
DEFAULT_GOTENBERG_SERVICE_URL = "http://gotenberg:3000"
DOCLING_PARSER_REQUEST_TIMEOUT_SECONDS = 600
WARP_INGEST_PARSER_REQUEST_TIMEOUT_SECONDS = 3600
DOCXODUS_PARSER_REQUEST_TIMEOUT_SECONDS = 120

# 4xx statuses that mean "busy, try again" and not "this request is wrong".
TRANSIENT_HTTP_CLIENT_ERROR_STATUSES = frozenset({408, 429})

# --- Remote parser payload limits ----------------------------------------------
BYTES_PER_MEGABYTE = 1024 * 1024
WARP_INGEST_MAX_FILE_SIZE_MB = 200
DOCXODUS_MAX_FILE_SIZE_MB = 50
# Characters of a failed remote-service response body quoted in error messages.
REMOTE_SERVICE_ERROR_SNIPPET_CHARS = 500

# --- Chunked (page-range) PDF parsing -------------------------------------------
DEFAULT_MAX_PAGES_PER_CHUNK = 50
DEFAULT_MIN_PAGES_FOR_CHUNKING = 75
DEFAULT_CHUNK_OVERLAP = 2
DEFAULT_MAX_CONCURRENT_CHUNKS = 3
DEFAULT_CHUNK_RETRY_LIMIT = 1
MAX_CHUNK_RETRY_BACKOFF_SECONDS = 30

# --- Text chunking ------------------------------------------------------------
DEFAULT_SENTENCE_CHUNKER_MODEL = "en_core_web_lg"
DEFAULT_SLIDING_WINDOW_SIZE = 1000
DEFAULT_SLIDING_WINDOW_OVERLAP = 200
MAX_WORD_BOUNDARY_SCAN_CHARS = 512

# --- PDF image extraction ------------------------------------------------------
DEFAULT_IMAGE_EXTRACTION_DPI = 150

# --- Annotations ----------------------------------------------------------------
OC_SECTION_LABEL = "OC_SECTION"
DOCUMENT_ANNOTATION_INDEX_LIMIT = 500
DOCUMENT_ANNOTATION_INDEX_MAX_DEPTH = 6
PDF_OUTLINE_FUZZY_MATCH_THRESHOLD = 0.82
PDF_OUTLINE_MAX_ENTRIES = DOCUMENT_ANNOTATION_INDEX_LIMIT
PDF_OUTLINE_MAX_DEPTH = DOCUMENT_ANNOTATION_INDEX_MAX_DEPTH
PDF_OUTLINE_FIRST_WORD_PREFILTER_RATIO = 0.6
PDF_OUTLINE_WALK_ITEM_MULTIPLIER = 4
COMPACT_JSON_MAX_RANGE_SPAN = 10_000
COMPACT_JSON_MAX_TOTAL_TOKENS = 50_000

# --- Compact PAWLs ----------------------------------------------------------------
COMPACT_PAWLS_VERSION: Final = 2
COMPACT_PAWLS_COORDINATE_PRECISION = 1
COMPACT_PAWLS_MAX_TOKENS_PER_PAGE = 100_000

# --- Default component routing (FileTypeEnum value -> registered name) ---------
DEFAULT_PARSERS = {"pdf": "docling", "docx": "docxodus", "txt": "text", "md": "markdown"}
DEFAULT_THUMBNAILERS = {"pdf": "pdf", "docx": "docx", "txt": "text", "md": "text"}

# --- PDF first-page thumbnails ---------------------------------------------------
PDF_THUMBNAIL_RENDER_DPI = 100
PDF_THUMBNAIL_RENDER_WIDTH_PX = 600
# Grayscale cutoff separating ink from paper when locating the content box.
PDF_THUMBNAIL_INK_THRESHOLD = 128
# Fraction of the content box added back as margin around the crop.
PDF_THUMBNAIL_MARGIN_RATIO = 0.05
