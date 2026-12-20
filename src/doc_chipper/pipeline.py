"""End-to-end document pipeline: (expand →) convert → parse → enrich → thumbnail.

This is the orchestration the job worker runs, and the one-call entry point
for library users::

    from doc_chipper import DocumentInput
    from doc_chipper.pipeline import PipelineOptions, run_pipeline

    result = run_pipeline(
        DocumentInput.from_path("contract.pdf"),
        PipelineOptions(enrichers=["pdf_outline"], thumbnail=True),
    )
    result.export  # OpenContractDocExport
    result.converted_pdf  # the converter's PDF, when one ran

Only parsing is fatal. Conversion is fatal when a converter was requested or
the document needs one to be parseable. Enrichment and thumbnailing are
additive: failures are recorded in ``result.warnings`` and skipped.
"""

from __future__ import annotations

import dataclasses
import logging
import time
from collections.abc import Callable
from typing import Any, Optional, cast

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.enricher import BaseEnricher
from doc_chipper.core.exceptions import (
    ComponentNotFoundError,
    DocChipperError,
    DocumentParsingError,
    FileConversionError,
)
from doc_chipper.core.expander import BaseExpander, Expansion
from doc_chipper.core.file_converter import BaseFileConverter
from doc_chipper.core.file_types import FileTypeEnum
from doc_chipper.core.parser import BaseParser
from doc_chipper.core.thumbnailer import BaseThumbnailGenerator
from doc_chipper.extraction import (
    CompactDocExport,
    Diagnostic,
    Extraction,
    ImageOutput,
    PipelineResult,
    Provenance,
)
from doc_chipper.images import hoist_images
from doc_chipper.options import IMAGES_SEPARATE, PipelineOptions
from doc_chipper.provenance import UsedComponents, build_provenance
from doc_chipper.registry import ComponentKind, get_component_class
from doc_chipper.types.dicts import OpenContractDocExport
from doc_chipper.utils.compact_pawls import compact_pawls_pages
from doc_chipper.utils.pdf_checks import inspect_pdf
from doc_chipper.utils.token_offsets import assign_token_offsets

logger = logging.getLogger(__name__)

# (stage, detail) progress callback. Stages: expanding, converting, parsing,
# enriching, thumbnailing.
ProgressCallback = Callable[[str, dict[str, Any]], None]

__all__ = [
    "Extraction",
    "PipelineOptions",
    "PipelineResult",
    "ProgressCallback",
    "extract",
    "resolve_parser_name",
    "run_enrichers",
    "run_pipeline",
]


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
            code="unsupported",
        )
    return options.default_parsers[file_type.value]


def _collect(component: Any, name: str, diagnostics: Optional[list[Diagnostic]]) -> None:
    """Move a component's reported diagnostics into the run's list."""
    if diagnostics is None:
        return
    for diagnostic in getattr(component, "diagnostics", None) or []:
        if isinstance(diagnostic, Diagnostic):
            diagnostics.append(
                diagnostic
                if diagnostic.component
                else dataclasses.replace(diagnostic, component=name)
            )


def _partial(name: str, message: str, diagnostics: Optional[list[Diagnostic]]) -> None:
    if diagnostics is not None:
        diagnostics.append(Diagnostic(code="partial", detail=message, component=name))


def run_enrichers(
    enrichers: list[str],
    document: DocumentInput,
    export_data: OpenContractDocExport,
    *,
    options: Optional[PipelineOptions] = None,
    warnings: Optional[list[str]] = None,
    input_kwargs: Optional[dict[str, Any]] = None,
    diagnostics: Optional[list[Diagnostic]] = None,
    used: Optional[UsedComponents] = None,
) -> tuple[OpenContractDocExport, list[str]]:
    """Run an ordered enricher chain; return (export, names applied).

    Each enricher receives the previous one's output. Enrichment is additive
    and OPTIONAL: an enricher that will not load, is not a ``BaseEnricher``,
    does not support the document, or raises is logged and skipped, and the
    chain continues with the last good export. A failure also adds a
    ``partial`` diagnostic when ``diagnostics`` is given.
    """
    options = options or PipelineOptions()
    current = export_data
    applied: list[str] = []
    kwargs = input_kwargs or {}
    for name in enrichers:
        enricher = None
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
            if used is not None:
                used[f"enricher.{len(applied)}"] = (name, enricher)
            applied.append(name)
        except Exception as e:
            message = f"Enricher '{name}' failed; skipped: {e}"
            logger.warning(message, exc_info=True)
            if warnings is not None:
                warnings.append(message)
            _partial(name, message, diagnostics)
        finally:
            _collect(enricher, name, diagnostics)
    return current, applied


def run_pipeline(
    document: DocumentInput,
    options: Optional[PipelineOptions] = None,
    progress: Optional[ProgressCallback] = None,
) -> Extraction:
    """Run the full pipeline for one document.

    Raises:
        DocumentParsingError / FileConversionError: On fatal failures, with
            ``is_transient`` and, where known, ``code`` set. The diagnostics
            collected before the failure ride along on ``exc.diagnostics``.
        ComponentNotFoundError: For unknown component names.
    """
    options = options or PipelineOptions()
    notify = progress or (lambda stage, detail: None)
    warnings: list[str] = []
    diagnostics: list[Diagnostic] = []
    timings: dict[str, float] = {}
    used: UsedComponents = {}
    converted_by: Optional[str] = None
    converted_pdf: Optional[bytes] = None
    expansion: Optional[Expansion] = None

    try:
        # 0. Expand containers: the record and children go back to the caller;
        # only the container's body (if any) continues down the pipeline.
        if options.expander:
            expander = _instantiate(ComponentKind.EXPANDER, options.expander, options)
            if not isinstance(expander, BaseExpander):  # pragma: no cover
                raise ComponentNotFoundError(f"'{options.expander}' is not an expander")
            if expander.can_expand(document):
                notify("expanding", {"expander": options.expander})
                started = time.monotonic()
                try:
                    expansion = expander.expand(document)
                finally:
                    _collect(expander, options.expander, diagnostics)
                timings["expand"] = time.monotonic() - started
                used["expander"] = (options.expander, expander)
                if expansion.body is None:
                    return _container_extraction(
                        document, options, expansion, diagnostics, used, warnings, timings
                    )
                document = expansion.body

        # 1. Convert unsupported formats to PDF.
        if options.converter:
            converter = _instantiate(ComponentKind.CONVERTER, options.converter, options)
            if not isinstance(converter, BaseFileConverter):  # pragma: no cover
                raise ComponentNotFoundError(f"'{options.converter}' is not a converter")
            if converter.can_convert(document):
                notify("converting", {"converter": options.converter})
                started = time.monotonic()
                try:
                    document = converter.convert(document)
                finally:
                    _collect(converter, options.converter, diagnostics)
                timings["convert"] = time.monotonic() - started
                converted_by = options.converter
                converted_pdf = document.data
                used["converter"] = (options.converter, converter)
            elif document.file_type is None:
                raise FileConversionError(
                    f"Converter '{options.converter}' does not handle "
                    f"'{document.filename}' and no parser supports "
                    f"'{document.mime_type}'",
                    is_transient=False,
                    code="unsupported",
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
                code="unsupported",
            )
        pdf_problem = inspect_pdf(document.data) if document.file_type is FileTypeEnum.PDF else None
        if pdf_problem == "encrypted":
            raise DocumentParsingError(
                "PDF is password-protected; no content can be extracted",
                is_transient=False,
                code="encrypted",
            )
        notify("parsing", {"parser": parser_name})
        started = time.monotonic()
        try:
            export = parser.parse_document(document, **options.parser_kwargs)
        except DocChipperError as e:
            if pdf_problem == "corrupt" and e.code is None:
                e.code = "corrupt"
            raise
        finally:
            _collect(parser, parser_name, diagnostics)
        timings["parse"] = time.monotonic() - started
        used["parser"] = (parser_name, parser)
    except DocChipperError as e:
        e.diagnostics = [*diagnostics, *e.diagnostics]
        raise

    if options.token_offsets:
        assign_token_offsets(export)

    # 3. Enrich (non-fatal).
    applied: list[str] = []
    if options.enrichers:
        notify("enriching", {"enrichers": list(options.enrichers)})
        started = time.monotonic()
        export, applied = run_enrichers(
            options.enrichers,
            document,
            export,
            options=options,
            warnings=warnings,
            diagnostics=diagnostics,
            used=used,
        )
        timings["enrich"] = time.monotonic() - started

    # 4. Output shape: the last export transforms, so enrichers see the
    # familiar inline, full-PAWLs export.
    images: dict[str, ImageOutput] = {}
    if options.images == IMAGES_SEPARATE:
        export, images = hoist_images(export)
    output: OpenContractDocExport | CompactDocExport = export
    pages = export.get("pawls_file_content")
    if options.compact_pawls and isinstance(pages, list) and pages:
        layer = compact_pawls_pages(pages)
        if isinstance(layer, dict):
            output = {**export, "pawls_file_content": layer}

    # 5. Thumbnail (non-fatal).
    thumbnail: Optional[tuple[bytes, str]] = None
    if options.thumbnail:
        thumbnail = _render_thumbnail(
            document, options, warnings, notify, timings, diagnostics, used
        )

    return Extraction(
        export=output,
        parser=parser_name,
        converted_by=converted_by,
        converted_pdf=converted_pdf,
        enrichers_applied=applied,
        thumbnail=thumbnail,
        images=images,
        diagnostics=diagnostics,
        provenance=_provenance(used, options, applied, warnings),
        warnings=warnings,
        timings=timings,
        **_expansion_fields(options, expansion),
    )


def _expansion_fields(options: PipelineOptions, expansion: Optional[Expansion]) -> dict[str, Any]:
    if expansion is None:
        return {}
    return {
        "expanded_by": options.expander,
        "record": expansion.record,
        "children": list(expansion.children),
    }


def _container_extraction(
    document: DocumentInput,
    options: PipelineOptions,
    expansion: Expansion,
    diagnostics: list[Diagnostic],
    used: UsedComponents,
    warnings: list[str],
    timings: dict[str, float],
) -> Extraction:
    """The result for a container with no body of its own: nothing is parsed."""
    export = cast(
        OpenContractDocExport,
        {
            "title": document.title,
            "description": document.description,
            "content": "",
            "page_count": 0,
            "pawls_file_content": [],
            "labelled_text": [],
            "doc_labels": [],
        },
    )
    return Extraction(
        export=export,
        parser="",
        diagnostics=diagnostics,
        provenance=_provenance(used, options, [], warnings),
        warnings=warnings,
        timings=timings,
        **_expansion_fields(options, expansion),
    )


def _provenance(
    used: UsedComponents, options: PipelineOptions, applied: list[str], warnings: list[str]
) -> Optional[Provenance]:
    try:
        return build_provenance(used, options.parser_kwargs, applied)
    except Exception as e:  # e.g. a plugin whose settings do not serialize
        logger.warning("Could not build provenance", exc_info=True)
        warnings.append(f"Provenance unavailable: {e}")
        return None


def extract(
    document: DocumentInput,
    options: Optional[PipelineOptions] = None,
    progress: Optional[ProgressCallback] = None,
) -> Extraction:
    """Extract one document: :func:`run_pipeline` under its contract name."""
    return run_pipeline(document, options, progress)


def _render_thumbnail(
    document: DocumentInput,
    options: PipelineOptions,
    warnings: list[str],
    notify: ProgressCallback,
    timings: dict[str, float],
    diagnostics: Optional[list[Diagnostic]] = None,
    used: Optional[UsedComponents] = None,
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
    thumbnailer = None
    try:
        thumbnailer = _instantiate(ComponentKind.THUMBNAILER, name, options)
        if not isinstance(thumbnailer, BaseThumbnailGenerator):  # pragma: no cover
            raise TypeError(f"'{name}' is not a thumbnailer")
        result = thumbnailer.generate_thumbnail(document)
        if result is None:
            warnings.append(f"Thumbnailer '{name}' produced no image")
        elif used is not None:
            used["thumbnailer"] = (name, thumbnailer)
        return result
    except Exception as e:
        message = f"Thumbnailer '{name}' failed; skipped: {e}"
        logger.warning(message, exc_info=True)
        warnings.append(message)
        _partial(name, message, diagnostics)
        return None
    finally:
        _collect(thumbnailer, name, diagnostics)
        timings["thumbnail"] = time.monotonic() - started
