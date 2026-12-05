"""Shared test helpers (ported from OpenContracts' tests/helpers.py + fixtures)."""

import io
import pathlib

import pytest
from pypdf import PdfWriter

from doc_chipper.core.document import DocumentInput

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
SAMPLE_TXT_FILE_ONE_PATH = FIXTURES / "sample_contract.txt"
SAMPLE_PDF_FILE_ONE_PATH = FIXTURES / "sample_contract.pdf"
SAMPLE_PDF = FIXTURES / "sample.pdf"


def make_test_pdf(num_pages: int) -> bytes:
    """Create a minimal valid PDF with the given number of blank pages."""
    writer = PdfWriter()
    for _ in range(num_pages):
        writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def pdf_document(data: bytes, filename: str = "test.pdf", **kwargs) -> DocumentInput:
    return DocumentInput(data=data, filename=filename, mime_type="application/pdf", **kwargs)


def text_document(text: str, filename: str = "test.txt", **kwargs) -> DocumentInput:
    return DocumentInput(
        data=text.encode("utf-8"), filename=filename, mime_type="text/plain", **kwargs
    )


def spacy_model_installed(model: str) -> bool:
    """Whether ``model`` is an installed spaCy package (checked without loading it)."""
    try:
        import spacy.util
    except ImportError:
        return False
    return spacy.util.is_package(model)


def requires_spacy_model(model: str):
    """Mark a test as needing ``model`` and skip it when that model is absent."""

    def decorator(func):
        func = pytest.mark.requires_spacy_model(func)
        return pytest.mark.skipif(
            not spacy_model_installed(model),
            reason=f"spaCy model '{model}' is not installed",
        )(func)

    return decorator
