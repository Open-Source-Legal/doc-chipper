"""The result contract shared by every Doc Chipper front end.

:func:`doc_chipper.pipeline.run_pipeline` returns an :class:`Extraction`. The job
service (``doc_chipper.service``) stores it; the stateless extractor
(``doc_chipper.extractor``) frames it onto a pipe. Both front ends classify
failures with :func:`classify_error`, so the service's retry decisions and the
extractor's error responses cannot drift apart.

``Extraction.export`` is an :class:`OpenContractDocExport` unless the pipeline
compacts its PAWLS layer. Diagnostics, provenance and out-of-line images
live beside it, never inside it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, NotRequired, Optional, get_args

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import ComponentNotFoundError, DocChipperError
from doc_chipper.types.dicts import (
    CompactPawlsType,
    OpenContractDocExport,
    OpenContractsDocAnnotations,
)


class CompactDocExport(OpenContractsDocAnnotations):
    """Extractor output before expanding PAWLS for OpenContracts import."""

    title: str
    content: str
    description: str | None
    custom_meta: NotRequired[dict[str, Any] | None]
    pawls_file_content: CompactPawlsType
    page_count: int
    file_type: NotRequired[str | None]
    structural_set_hash: NotRequired[str | None]
    pdf_file_hash: NotRequired[str | None]


# Machine-readable reasons a document was not (fully) extracted.
DiagnosticCode = Literal[
    "encrypted",  # password-protected; no content was read
    "corrupt",  # the file is damaged or not what its type claims
    "unsupported",  # no component handles this format or feature
    "partial",  # extraction succeeded but a step was skipped or failed
    "ocr_low_confidence",  # text came from OCR the engine was unsure of
    "hidden_content",  # tracked changes, comments or hidden text are present
    "leaky_redaction",  # a redaction box covers text that is still extractable
]
DIAGNOSTIC_CODES: frozenset[str] = frozenset(get_args(DiagnosticCode))


@dataclass(frozen=True)
class Diagnostic:
    """One coded observation about a document, from a component or the pipeline."""

    code: DiagnosticCode
    detail: str
    page: Optional[int] = None
    component: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "detail": self.detail,
            "page": self.page,
            "component": self.component,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Diagnostic:
        return cls(
            code=data["code"],
            detail=data.get("detail", ""),
            page=data.get("page"),
            component=data.get("component"),
        )


@dataclass(frozen=True)
class ImageOutput:
    """An image moved out of the export by :func:`doc_chipper.images.hoist_images`."""

    data: bytes
    format: str  # "jpeg" | "png"


@dataclass(frozen=True)
class Provenance:
    """What produced an extraction, for reproducibility and stage versioning."""

    doc_chipper_version: str
    # role -> "name=module:Class", e.g. {"parser": "docling=doc_chipper.parsers...:DoclingParser"}
    components: dict[str, str]
    # component -> service image digest, when the deployment configured one.
    service_images: dict[str, str]
    # sha256 over canonical JSON of resolved, non-secret, non-network settings.
    settings_hash: str

    def to_dict(self) -> dict:
        return {
            "doc_chipper_version": self.doc_chipper_version,
            "components": dict(self.components),
            "service_images": dict(self.service_images),
            "settings_hash": self.settings_hash,
        }


@dataclass
class Extraction:
    """Everything one pipeline run produced for one document."""

    export: OpenContractDocExport | CompactDocExport
    parser: str
    converted_by: Optional[str] = None
    enrichers_applied: list[str] = field(default_factory=list)
    thumbnail: Optional[tuple[bytes, str]] = None
    warnings: list[str] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)
    # The converter's PDF output (set only when a converter ran).
    converted_pdf: Optional[bytes] = None
    # Out-of-line images keyed by content hash (``images="separate"``).
    images: dict[str, ImageOutput] = field(default_factory=dict)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    provenance: Optional[Provenance] = None
    # Set when an expander opened a container document (G3). ``export`` is
    # then the parsed body, or an empty export if the container has none.
    # The caller extracts each child itself.
    expanded_by: Optional[str] = None
    record: Optional[dict[str, Any]] = None
    children: list[DocumentInput] = field(default_factory=list)


# Deprecated alias; kept for one release.
PipelineResult = Extraction


def classify_error(exc: BaseException) -> tuple[bool, Optional[str]]:
    """``(transient, code)`` for a failed run.

    Component errors say whether a retry could help. Unknown component names
    and programming errors (``ValueError``/``TypeError``) will not improve on
    retry. Anything else, such as a network blip surfacing as a generic
    exception, is treated as transient.
    """
    if isinstance(exc, DocChipperError):
        return exc.is_transient, exc.code
    transient = not isinstance(exc, (ComponentNotFoundError, ValueError, TypeError))
    return transient, None
