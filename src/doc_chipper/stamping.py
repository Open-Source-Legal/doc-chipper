"""Stamp documents and read stamps back, picking the stamper by MIME type.

::

    from doc_chipper.stamping import read_stamp, stamp_document

    stamped = stamp_document(document, token, visible_mark="banner",
                             visible_text="Produced to Acme LLP")
    assert read_stamp(stamped) == token

See :mod:`doc_chipper.core.stamper` for what a stamp is and the rules stampers
follow. The extractor exposes the same calls as its ``stamp`` and
``read_stamp`` ops.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import ComponentNotFoundError
from doc_chipper.core.stamper import BaseStamper, DocumentStampError
from doc_chipper.registry import ComponentKind, get_component_class, list_components


def get_stamper(
    document: DocumentInput,
    name: Optional[str] = None,
    *,
    allow_class_paths: bool = True,
    component_settings: Optional[Mapping[str, Any]] = None,
) -> tuple[str, BaseStamper]:
    """The stamper named ``name``, or the first registered one for the document's type.

    Returns:
        ``(name, instance)``.

    Raises:
        ComponentNotFoundError: ``name`` does not resolve.
        DocumentStampError: No stamper handles the document (code ``unsupported``).
    """
    if name:
        cls = get_component_class(ComponentKind.STAMPER, name, allow_class_paths=allow_class_paths)
        stamper: BaseStamper = cls(component_settings=component_settings)  # type: ignore[assignment]
        if not stamper.supports(document):
            raise DocumentStampError(
                f"Stamper '{name}' does not handle {document.mime_type}",
                is_transient=False,
                code="unsupported",
            )
        return name, stamper
    for registered, info in sorted(list_components(ComponentKind.STAMPER).items()):
        try:
            cls = info.load()
        except ComponentNotFoundError:
            continue
        stamper = cls(component_settings=component_settings)  # type: ignore[assignment]
        if stamper.supports(document):
            return registered, stamper
    raise DocumentStampError(
        f"No stamper handles {document.mime_type}", is_transient=False, code="unsupported"
    )


def stamp_document(
    document: DocumentInput, token: str, *, stamper: Optional[str] = None, **options: Any
) -> DocumentInput:
    """``document`` with ``token`` embedded. ``options`` are the stamper's settings."""
    return get_stamper(document, stamper)[1].stamp(document, token, **options)


def read_stamp(document: DocumentInput, *, stamper: Optional[str] = None) -> Optional[str]:
    """The token stamped into ``document``, or None."""
    return get_stamper(document, stamper)[1].read(document)
