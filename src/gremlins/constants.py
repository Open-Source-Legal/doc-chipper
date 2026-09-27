"""Central constants for Gremlins.

Values that were hard-coded or scattered across the OpenContracts constants
package live here so every parser, converter and service module draws from a
single source of truth.
"""

# --- MIME types --------------------------------------------------------------
PDF_MIME_TYPE = "application/pdf"
OCTET_STREAM_MIME_TYPE = "application/octet-stream"
TEXT_MIME_TYPE = "text/plain"
MARKDOWN_MIME_TYPE = "text/markdown"
DOCX_MIME_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)

# Label type each MIME type's structural annotations anchor to. PDF parsers
# emit token-anchored annotations; text-like formats emit character spans.
TOKEN_LABEL = "TOKEN_LABEL"
SPAN_LABEL = "SPAN_LABEL"
RELATIONSHIP_LABEL = "RELATIONSHIP_LABEL"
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
COMPACT_PAWLS_VERSION = 2
COMPACT_PAWLS_COORDINATE_PRECISION = 1
COMPACT_PAWLS_MAX_TOKENS_PER_PAGE = 100_000
