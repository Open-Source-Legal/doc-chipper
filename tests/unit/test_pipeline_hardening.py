"""Transient/permanent error classification for Doc Chipper components.

Ported from OpenContracts' ``test_pipeline_hardening.py``. Only the
``DocumentParsingError`` tests apply to Doc Chipper; they are parametrized over
every :class:`DocChipperError` subclass since all component errors share the
``is_transient`` contract. The Docling timeout/5xx classification tests live
with the Docling parser tests; the rest of the original module covered
Django/Celery document-state bookkeeping that Doc Chipper does not have.
"""

import pytest

from doc_chipper.core.exceptions import (
    ComponentNotFoundError,
    DocChipperError,
    DocumentEnrichmentError,
    DocumentParsingError,
    DocumentThumbnailError,
    FileConversionError,
    is_transient_http_status,
)

ERROR_CLASSES = [
    DocChipperError,
    DocumentParsingError,
    FileConversionError,
    DocumentThumbnailError,
    DocumentEnrichmentError,
]


@pytest.mark.parametrize("error_cls", ERROR_CLASSES)
def test_transient_error_default(error_cls):
    """is_transient defaults to True."""
    error = error_cls("Test error")
    assert error.is_transient is True
    assert str(error) == "Test error"


@pytest.mark.parametrize("error_cls", ERROR_CLASSES)
def test_transient_error_explicit_true(error_cls):
    assert error_cls("Network timeout", is_transient=True).is_transient is True


@pytest.mark.parametrize("error_cls", ERROR_CLASSES)
def test_permanent_error(error_cls):
    assert error_cls("Invalid file format", is_transient=False).is_transient is False


@pytest.mark.parametrize("error_cls", ERROR_CLASSES)
def test_error_inheritance(error_cls):
    error = error_cls("Test")
    assert isinstance(error, Exception)
    assert isinstance(error, DocChipperError)


@pytest.mark.parametrize("error_cls", ERROR_CLASSES[1:])
def test_subclasses_are_distinct(error_cls):
    """Catching one component family's error does not catch another's."""
    others = [c for c in ERROR_CLASSES[1:] if c is not error_cls]
    with pytest.raises(error_cls):
        try:
            raise error_cls("boom")
        except tuple(others):  # pragma: no cover - must not match
            pytest.fail("caught by an unrelated error class")


def test_component_not_found_is_lookup_error():
    """Registry misses are LookupErrors, not component (retryable) errors."""
    error = ComponentNotFoundError("nope")
    assert isinstance(error, LookupError)
    assert not isinstance(error, DocChipperError)


@pytest.mark.parametrize(
    ("status", "transient"),
    [(408, True), (429, True)]
    + [(status, False) for status in (400, 401, 403, 404, 413, 415, 422)]
    + [(status, True) for status in (500, 502, 503, 504)],
)
def test_is_transient_http_status(status, transient):
    """A busy service (408/429) is retryable; other 4xx are not; 5xx is."""
    assert is_transient_http_status(status) is transient
