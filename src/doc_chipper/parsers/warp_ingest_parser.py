"""Warp-Ingest PDF parser (REST client).

Delegates PDF parsing to a `Warp-Ingest <https://github.com/Open-Source-Legal/Warp-Ingest>`_
microservice via its REST API. Warp-Ingest is a deterministic, rule-based PDF
parser (pdfplumber word boxes + font/graphics heuristics, optional RapidOCR for
scanned pages) that renders directly to the OpenContracts structural export
format — PAWLS word tokens, per-block structural annotations, and a heading
hierarchy expressed as ``parent_id`` links + explicit relationships.

This mirrors the :class:`~doc_chipper.parsers.docling_parser_rest.DoclingParser`
pattern: the heavy parsing dependencies live in an isolated container (run the
official ``ghcr.io/open-source-legal/warp-ingest`` image, see
the Warp-Ingest README) and Doc Chipper talks to it over HTTP, so no PDF-parsing
dependencies are installed locally.

Unlike Docling, Warp-Ingest is **not** chunked here: it is CPU-only (no per-page
GPU layout model) and its native API accepts a whole PDF, and it performs
cross-page structure joining (heading hierarchies, tables and lists that span
page boundaries) that page-range chunking would fragment. The whole document is
sent in a single request, matching :class:`DocxodusServiceParser`'s non-chunked
REST shape.
"""

import logging
import re
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any, Optional, cast

import requests
from requests.exceptions import ConnectionError, RequestException, Timeout

from doc_chipper.constants import (
    BYTES_PER_MEGABYTE,
    PDF_MIME_TYPE,
    REMOTE_SERVICE_ERROR_SNIPPET_CHARS,
    WARP_INGEST_MAX_FILE_SIZE_MB,
    WARP_INGEST_PARSER_REQUEST_TIMEOUT_SECONDS,
)
from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import DocumentParsingError
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.core.parser import BaseParser
from doc_chipper.core.settings_schema import (
    PipelineSetting,
    SettingType,
    service_image_digest_setting,
)
from doc_chipper.types.dicts import OpenContractDocExport
from doc_chipper.utils.cloud import maybe_add_cloud_run_auth

logger = logging.getLogger(__name__)

# Header Warp-Ingest reads the API key from. We send the key here (rather than
# ``Authorization: Bearer <key>``, which Warp-Ingest also accepts) so the
# ``Authorization`` header stays free for a Google Cloud Run IAM id_token when
# the service runs behind Cloud Run IAM (see ``maybe_add_cloud_run_auth``).
WARP_INGEST_API_KEY_HEADER = "X-API-Key"

# render_format the client requests: Warp-Ingest emits an OpenContractDocExport
# directly under the ``result`` key for this value.
WARP_INGEST_RENDER_FORMAT = "opencontracts"


class WarpIngestParser(BaseParser):
    """Parse PDFs via a Warp-Ingest microservice and return an OpenContractDocExport.

    Settings resolve from explicit ``component_settings`` > the ``env_var`` named
    on each field > the dataclass default (see ``PipelineComponentBase``).
    """

    title = "Warp-Ingest Parser (REST)"
    description = (
        "Parses PDF documents using a Warp-Ingest microservice — a deterministic, "
        "rule-based parser that renders directly to the OpenContracts format."
    )
    author = "OpenContracts Team"
    dependencies = ["requests"]
    supported_file_types = [FileTypeEnum.PDF]

    @dataclass
    class Settings:
        """Configuration schema for WarpIngestParser."""

        service_url: str = field(
            default="http://warp-ingest:5001/api/parse",
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.REQUIRED,
                    required=True,
                    description="URL of the Warp-Ingest /api/parse endpoint",
                    env_var="WARP_INGEST_PARSER_SERVICE_URL",
                )
            },
        )
        service_image_digest: str = service_image_digest_setting("WARP_INGEST_SERVICE_IMAGE_DIGEST")
        api_key: str = field(
            default="",
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.SECRET,
                    description=(
                        "API key sent in the X-API-Key header; must match the "
                        "Warp-Ingest service's WARP_API_KEY (which itself defaults "
                        "to 'abc123'). Warp-Ingest always requires a key, so a "
                        "blank value here yields a 401 from the service."
                    ),
                    env_var="WARP_INGEST_API_KEY",
                )
            },
        )
        request_timeout: int = field(
            default=WARP_INGEST_PARSER_REQUEST_TIMEOUT_SECONDS,
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description="Request timeout in seconds",
                    env_var="WARP_INGEST_PARSER_TIMEOUT",
                )
            },
        )
        use_cloud_run_iam_auth: bool = field(
            default=False,
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description="Force Google Cloud Run IAM authentication",
                    env_var="WARP_INGEST_USE_CLOUD_RUN_IAM_AUTH",
                )
            },
        )
        apply_ocr: bool = field(
            default=False,
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description=(
                        "Force OCR on every page. Leave False to let Warp-Ingest "
                        "auto-detect pages that lack an embedded text layer."
                    ),
                    env_var="WARP_INGEST_APPLY_OCR",
                )
            },
        )
        disable_ocr: bool = field(
            default=False,
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description="Disable OCR entirely (mutually exclusive with apply_ocr)",
                    env_var="WARP_INGEST_DISABLE_OCR",
                )
            },
        )
        semantic_units: bool = field(
            default=False,
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description="Append Warp-Ingest's Semantic-Unit clause annotation layer",
                    env_var="WARP_INGEST_SEMANTIC_UNITS",
                )
            },
        )
        include_images: bool = field(
            default=False,
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description=(
                        "Embed extracted images in the export for multimodal "
                        "processing (increases payload size)."
                    ),
                    env_var="WARP_INGEST_INCLUDE_IMAGES",
                )
            },
        )
        max_file_size_mb: int = field(
            default=WARP_INGEST_MAX_FILE_SIZE_MB,
            metadata={
                "pipeline_setting": PipelineSetting(
                    setting_type=SettingType.OPTIONAL,
                    description=(
                        "Maximum PDF size in MB. The whole file is buffered in "
                        "memory and POSTed in one request (this parser does not "
                        "chunk), so this caps a worker's peak memory per parse."
                    ),
                    env_var="WARP_INGEST_MAX_FILE_SIZE_MB",
                )
            },
        )

    def __init__(self, **kwargs):
        """Initialize the Warp-Ingest REST parser from its resolved settings."""
        super().__init__(**kwargs)  # Resolves settings via PipelineComponentBase
        s = self.settings if self.settings is not None else self.Settings()

        self.service_url = s.service_url
        self.api_key = s.api_key
        self.request_timeout = s.request_timeout
        self.use_cloud_run_iam_auth = s.use_cloud_run_iam_auth
        self.apply_ocr = s.apply_ocr
        self.disable_ocr = s.disable_ocr
        self.semantic_units = s.semantic_units
        self.include_images = s.include_images
        self.max_file_size_mb = s.max_file_size_mb

        logger.info(
            f"WarpIngestParser initialized with service URL: {self.service_url}, "
            f"apply_ocr={self.apply_ocr}, disable_ocr={self.disable_ocr}, "
            f"semantic_units={self.semantic_units}, include_images={self.include_images}, "
            f"max_file_size_mb={self.max_file_size_mb}"
        )

    def _parse_document_impl(
        self, document: DocumentInput, **all_kwargs
    ) -> Optional[OpenContractDocExport]:
        """Send a PDF to the Warp-Ingest microservice and return the parsed export.

        Args:
            document: The PDF to parse.
            **all_kwargs: Effective settings + call-time overrides
                (``apply_ocr``, ``disable_ocr``, ``semantic_units``,
                ``include_images``).

        Returns:
            OpenContractDocExport with structural annotations, relationships and
            PAWLS tokens produced by Warp-Ingest.
        """
        logger.info(f"WarpIngestParser - Parsing doc {document.label}")

        if not document.data:
            raise DocumentParsingError(
                f"Document {document.label} has no PDF content",
                is_transient=False,
            )

        return self.parse_pdf_bytes(bytes(document.data), document=document, **all_kwargs)

    def parse_pdf_bytes(
        self,
        pdf_bytes: bytes,
        *,
        document: Optional[DocumentInput] = None,
        **all_kwargs,
    ) -> OpenContractDocExport:
        """POST ``pdf_bytes`` (the payload of ``document``) to Warp-Ingest.

        ``document`` supplies the log label and upload filename; it is
        synthesised from ``pdf_bytes`` when omitted, as in BaseChunkedParser.
        """
        if document is None:
            document = DocumentInput(data=pdf_bytes, filename="document.pdf")
        label = document.label
        # Resolve per-call overrides on top of the component settings.
        apply_ocr = all_kwargs.get("apply_ocr", self.apply_ocr)
        disable_ocr = all_kwargs.get("disable_ocr", self.disable_ocr)
        semantic_units = all_kwargs.get("semantic_units", self.semantic_units)
        include_images = all_kwargs.get("include_images", self.include_images)

        # Warp-Ingest returns 422 when both are set; fail fast with a clear,
        # non-transient message instead of round-tripping to the service.
        if apply_ocr and disable_ocr:
            raise DocumentParsingError(
                f"WarpIngestParser misconfigured for document {label}: "
                "apply_ocr and disable_ocr are mutually exclusive.",
                is_transient=False,
            )

        # Guard peak memory: the whole PDF is buffered and POSTed in one
        # request (no chunking). Fails permanently (no retry).
        file_size_mb = len(pdf_bytes) / BYTES_PER_MEGABYTE
        if file_size_mb > self.max_file_size_mb:
            raise DocumentParsingError(
                f"PDF for document {label} is {file_size_mb:.1f} MB, exceeding "
                f"the {self.max_file_size_mb} MB Warp-Ingest limit. Adjust "
                f"WARP_INGEST_MAX_FILE_SIZE_MB to raise it.",
                is_transient=False,
            )

        # A ``.pdf`` filename + explicit content type satisfy Warp-Ingest's
        # media-type check (it returns 415 for non-PDF uploads).
        filename = self._safe_pdf_filename(document.title, document.document_id or "upload")

        params = {
            "render_format": WARP_INGEST_RENDER_FORMAT,
            # Serialize as lowercase strings so FastAPI's bool coercion is
            # unambiguous ("true"/"false").
            "apply_ocr": str(apply_ocr).lower(),
            "disable_ocr": str(disable_ocr).lower(),
            "semantic_units": str(semantic_units).lower(),
            "include_images": str(include_images).lower(),
        }

        headers: dict[str, str | bytes] = {}
        if self.api_key:
            headers[WARP_INGEST_API_KEY_HEADER] = self.api_key
        # Attach a Cloud Run IAM id_token when the service runs behind Cloud Run
        # IAM (or when forced). This sets ``Authorization``; the API key rides on
        # its own ``X-API-Key`` header so the two never collide.
        headers = maybe_add_cloud_run_auth(
            self.service_url, headers, force=self.use_cloud_run_iam_auth
        )

        logger.info(f"Sending PDF (doc {label}) to Warp-Ingest parser service: {self.service_url}")
        try:
            response = requests.post(
                self.service_url,
                params=params,
                files={"file": (filename, pdf_bytes, PDF_MIME_TYPE)},
                # ``requests`` types headers as MutableMapping[str, str | bytes];
                # cast widens our narrower dict for the call (see docling parser).
                headers=cast(Any, headers),
                timeout=self.request_timeout,
            )
            response.raise_for_status()
        except Timeout as e:
            msg = (
                f"Request to Warp-Ingest parser service timed out after "
                f"{self.request_timeout}s for document {label}"
            )
            logger.error(msg)
            raise DocumentParsingError(msg, is_transient=True) from e
        except ConnectionError as e:
            msg = (
                f"Failed to connect to Warp-Ingest parser service at "
                f"{self.service_url} for document {label}"
            )
            logger.error(msg)
            raise DocumentParsingError(msg, is_transient=True) from e
        except RequestException as e:
            # 4xx (bad request, unsupported media type, auth) are permanent;
            # 5xx (server error, unavailable) are transient and worth retrying.
            is_transient = True
            status_code = None
            response_text = ""
            if hasattr(e, "response") and e.response is not None:
                status_code = e.response.status_code
                response_text = e.response.text[:REMOTE_SERVICE_ERROR_SNIPPET_CHARS]
                if HTTPStatus.BAD_REQUEST <= status_code < HTTPStatus.INTERNAL_SERVER_ERROR:
                    is_transient = False

            msg = f"Request to Warp-Ingest parser service failed for document {label}: {e}"
            if status_code:
                msg += f" (status={status_code})"
            if response_text:
                msg += f" - Response: {response_text}"

            logger.error(msg)
            raise DocumentParsingError(msg, is_transient=is_transient) from e

        # A 200 with a truncated/corrupt body would otherwise raise a raw,
        # unclassified JSONDecodeError; wrap it so the failure is a classified
        # (transient) DocumentParsingError like every other error path here.
        try:
            payload = response.json()
        except ValueError as e:
            msg = f"Warp-Ingest returned a malformed (non-JSON) response for document {label}: {e}"
            logger.error(msg)
            raise DocumentParsingError(msg, is_transient=True) from e

        export = self._extract_export(payload, label)

        logger.info(
            f"Successfully processed document {label} through Warp-Ingest service "
            f"({export.get('page_count')} pages, "
            f"{len(export.get('labelled_text', []))} annotations, "
            f"{len(export.get('relationships', []))} relationships)"
        )
        return export

    @staticmethod
    def _safe_pdf_filename(title: Optional[str], fallback_id: str) -> str:
        """Build a safe multipart filename ending in ``.pdf``.

        ``DocumentInput.title`` is caller/user-controlled and flows into the multipart
        part's ``Content-Disposition`` header, so strip CR/LF, other control
        characters, quotes and path separators that could smuggle header-like
        content into that MIME part (defense-in-depth; modern urllib3 also
        guards this). Falls back to ``doc_{fallback_id}.pdf`` when the title is empty or
        sanitizes to nothing.
        """
        raw = (title or "").strip()
        # Replace control chars (incl. CR/LF via \x00-\x1f), DEL, quotes and
        # path separators — anything that could break out of the header value.
        cleaned = re.sub(r'[\x00-\x1f\x7f"\\/]+', "_", raw).strip("_ ").strip()
        if not cleaned:
            cleaned = f"doc_{fallback_id}"
        if not cleaned.lower().endswith(".pdf"):
            cleaned = f"{cleaned}.pdf"
        return cleaned

    @staticmethod
    def _extract_export(response_data: Any, label: str) -> OpenContractDocExport:
        """Pull the OpenContractDocExport out of a Warp-Ingest response.

        Warp-Ingest wraps the export as ``{"page_dim": ..., "num_pages": ...,
        "result": <OpenContractDocExport>}`` for ``render_format=opencontracts``.
        We read ``result`` but fall back to the top-level body if a future API
        revision returns the export unwrapped. Either way we run a lightweight
        sanity check that the payload *resembles* an export — i.e. carries at
        least one recognized export key (``content`` / ``pawls_file_content`` /
        ``labelled_text``) — so an obviously-wrong body (e.g. an error envelope
        with only ``page_dim``/``num_pages``) surfaces as a clear parse error
        instead of a silently empty document. It is deliberately shallow:
        export consumers (e.g. the OpenContracts importer) read every field via
        ``.get()`` with defaults, so a partial export is tolerated; this guard only distinguishes "an export"
        from "not an export at all".

        The export already uses the OpenContracts field names (snake_case
        top-level keys, camelCase ``annotationLabel``/``rawText`` within
        annotations), so no key normalization is required.
        """
        if not isinstance(response_data, dict):
            raise DocumentParsingError(
                f"Warp-Ingest returned a non-object response for document {label}",
                is_transient=False,
            )

        export = response_data.get("result", response_data)

        if not isinstance(export, dict) or not any(
            key in export for key in ("content", "pawls_file_content", "labelled_text")
        ):
            snippet = str(response_data)[:REMOTE_SERVICE_ERROR_SNIPPET_CHARS]
            raise DocumentParsingError(
                f"Warp-Ingest response for document {label} is missing the "
                f"OpenContracts export payload. Response: {snippet}",
                is_transient=False,
            )

        return cast(OpenContractDocExport, export)
