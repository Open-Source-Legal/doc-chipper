"""End-to-end document pipeline: convert → parse → enrich → thumbnail.

This is the orchestration the job worker runs, and the one-call entry point
for library users::

    from gremlins import DocumentInput
    from gremlins.pipeline import PipelineOptions, run_pipeline

    result = run_pipeline(
        DocumentInput.from_path("contract.pdf"),
        PipelineOptions(enrichers=["pdf_outline"], thumbnail=True),
    )
    result.export  # OpenContractDocExport

Only parsing is fatal. Conversion is fatal when a converter was requested or
the document needs one to be parseable. Enrichment and thumbnailing are
additive: failures are recorded in ``result.warnings`` and skipped.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Optional

from gremlins.constants import DEFAULT_PARSERS, DEFAULT_THUMBNAILERS
from gremlins.core.document import DocumentInput
from gremlins.core.enricher import BaseEnricher
from gremlins.core.exceptions import (
    ComponentNotFoundError,
    DocumentParsingError,
    FileConversionError,
)
from gremlins.core.file_converter import BaseFileConverter
from gremlins.core.parser import BaseParser
from gremlins.core.thumbnailer import BaseThumbnailGenerator
from gremlins.registry import ComponentKind, get_component_class
from gremlins.types.dicts import OpenContractDocExport

logger = logging.getLogger(__name__)

# (stage, detail) progress callback. Stages: converting, parsing, enriching,
# thumbnailing.
ProgressCallback = Callable[[str, dict[str, Any]], None]


@dataclass
class PipelineOptions:
    """What to run for one document.

    Attributes:
        parser: Registered parser name; None routes by file type.
        converter: Registered converter name, or None for no conversion.
        enrichers: Ordered enricher chain.
        thumbnail: Whether to render a thumbnail.
        thumbnailer: Registered thumbnailer name; None routes by file type.
        settings: Per-component settings overrides keyed by component name.
        parser_kwargs: Call-time kwargs passed to ``parse_document``.
        default_parsers / default_thumbnailers: File-type routing tables.
        allow_class_paths: Whether names may be dotted class paths (library
            use). The HTTP service sets this False.
    """

    parser: Optional[str] = None
    converter: Optional[str] = None
    enrichers: list[str] = field(default_factory=list)
    thumbnail: bool = False
    thumbnailer: Optional[str] = None
    settings: dict[str, dict[str, Any]] = field(default_factory=dict)
    parser_kwargs: dict[str, Any] = field(default_factory=dict)
    default_parsers: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_PARSERS))
    default_thumbnailers: Mapping[str, str] = field(
        default_factory=lambda: dict(DEFAULT_THUMBNAILERS)
    )
    allow_class_paths: bool = True


@dataclass
class PipelineResult:
    export: OpenContractDocExport
    parser: str
    converted_by: Optional[str] = None
    enrichers_applied: list[str] = field(default_factory=list)
    thumbnail: Optional[tuple[bytes, str]] = None
    warnings: list[str] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)


def _instantiate(kind: ComponentKind, name: str, options: PipelineOptions) -> Any:
    cls = get_component_class(kind, name, allow_class_paths=options.allow_class_paths)
    return cls(component_settings=options.settings.get(name))


def resolve_parser_name(document: DocumentInput, options: PipelineOptions) -> str:
    """Parser for ``document``: explicit choice, else the file-type default."""
    if options.parser:
        return options.parser
    file_type = document.file_type
    if file_type is None or file_type.value not in options.default_parsers:
        raise DocumentParsingError(
            f"No parser configured for MIME type '{document.mime_type}' "
            f"({document.label}); pass a converter or an explicit parser",
            is_transient=False,
        )
    return options.default_parsers[file_type.value]


def run_enrichers(
    enrichers: list[str],
    document: DocumentInput,
    export_data: OpenContractDocExport,
    *,
    options: Optional[PipelineOptions] = None,
    warnings: Optional[list[str]] = None,
    input_kwargs: Optional[dict[str, Any]] = None,
) -> tuple[OpenContractDocExport, list[str]]:
    """Run an ordered enricher chain; return (export, names applied).

    Each enricher receives the previous one's output. Enrichment is additive
    and OPTIONAL: an enricher that will not load, is not a ``BaseEnricher``,
    does not support the document, or raises is logged and skipped, and the
    chain continues with the last good export.
    """
    options = options or PipelineOptions()
    current = export_data
    applied: list[str] = []
    kwargs = input_kwargs or {}
    for name in enrichers:
        try:
            enricher = _instantiate(ComponentKind.ENRICHER, name, options)
            if not isinstance(enricher, BaseEnricher):  # pragma: no cover - registry guards
                raise TypeError(f"'{name}' is not a BaseEnricher")
            if enricher.supported_file_types and not enricher.supports(document):
                logger.info("Enricher '%s' skipped: unsupported file type", name)
                continue
            result = enricher.enrich_document(document, current, **kwargs)
            if result is not None:
                current = result
            applied.append(name)
        except Exception as e:
            message = f"Enricher '{name}' failed; skipped: {e}"
            logger.warning(message, exc_info=True)
            if warnings is not None:
                warnings.append(message)
    return current, applied


def run_pipeline(
    document: DocumentInput,
    options: Optional[PipelineOptions] = None,
    progress: Optional[ProgressCallback] = None,
) -> PipelineResult:
    """Run the full pipeline for one document.

    Raises:
        DocumentParsingError / FileConversionError: On fatal failures, with
            ``is_transient`` set.
        ComponentNotFoundError: For unknown component names.
    """
    options = options or PipelineOptions()
    notify = progress or (lambda stage, detail: None)
    warnings: list[str] = []
    timings: dict[str, float] = {}
    converted_by: Optional[str] = None

    # 1. Convert unsupported formats to PDF.
    if options.converter:
        converter = _instantiate(ComponentKind.CONVERTER, options.converter, options)
        if not isinstance(converter, BaseFileConverter):  # pragma: no cover
            raise ComponentNotFoundError(f"'{options.converter}' is not a converter")
        if converter.can_convert(document):
            notify("converting", {"converter": options.converter})
            started = time.monotonic()
            document = converter.convert(document)
            timings["convert"] = time.monotonic() - started
            converted_by = options.converter
        elif document.file_type is None:
            raise FileConversionError(
                f"Converter '{options.converter}' does not handle "
                f"'{document.filename}' and no parser supports "
                f"'{document.mime_type}'",
                is_transient=False,
            )

    # 2. Parse.
    parser_name = resolve_parser_name(document, options)
    parser = _instantiate(ComponentKind.PARSER, parser_name, options)
    if not isinstance(parser, BaseParser):  # pragma: no cover
        raise ComponentNotFoundError(f"'{parser_name}' is not a parser")
    if parser.supported_file_types and not parser.supports(document):
        raise DocumentParsingError(
            f"Parser '{parser_name}' does not support '{document.mime_type}'",
            is_transient=False,
        )
    notify("parsing", {"parser": parser_name})
    started = time.monotonic()
    export = parser.parse_document(document, **options.parser_kwargs)
    timings["parse"] = time.monotonic() - started

    # 3. Enrich (non-fatal).
    applied: list[str] = []
    if options.enrichers:
        notify("enriching", {"enrichers": list(options.enrichers)})
        started = time.monotonic()
        export, applied = run_enrichers(
            options.enrichers, document, export, options=options, warnings=warnings
        )
        timings["enrich"] = time.monotonic() - started

    # 4. Thumbnail (non-fatal).
    thumbnail: Optional[tuple[bytes, str]] = None
    if options.thumbnail:
        thumbnail = _render_thumbnail(document, options, warnings, notify, timings)

    return PipelineResult(
        export=export,
        parser=parser_name,
        converted_by=converted_by,
        enrichers_applied=applied,
        thumbnail=thumbnail,
        warnings=warnings,
        timings=timings,
    )


def _render_thumbnail(
    document: DocumentInput,
    options: PipelineOptions,
    warnings: list[str],
    notify: ProgressCallback,
    timings: dict[str, float],
) -> Optional[tuple[bytes, str]]:
    name = options.thumbnailer
    if name is None:
        file_type = document.file_type
        name = options.default_thumbnailers.get(file_type.value) if file_type else None
    if name is None:
        warnings.append(f"No thumbnailer for '{document.mime_type}'")
        return None
    notify("thumbnailing", {"thumbnailer": name})
    started = time.monotonic()
    try:
        thumbnailer = _instantiate(ComponentKind.THUMBNAILER, name, options)
        if not isinstance(thumbnailer, BaseThumbnailGenerator):  # pragma: no cover
            raise TypeError(f"'{name}' is not a thumbnailer")
        result = thumbnailer.generate_thumbnail(document)
        if result is None:
            warnings.append(f"Thumbnailer '{name}' produced no image")
        return result
    except Exception as e:
        message = f"Thumbnailer '{name}' failed; skipped: {e}"
        logger.warning(message, exc_info=True)
        warnings.append(message)
        return None
    finally:
        timings["thumbnail"] = time.monotonic() - started
