"""Tests for the MarkdownParser (no-op parser for .md / .caml files)."""

from doc_chipper.core.document import DocumentInput
from doc_chipper.parsers.oc_markdown_parser import MarkdownParser


def _make_document(content: bytes = b"# Hello\nWorld", **kwargs) -> DocumentInput:
    kwargs.setdefault("title", "test.md")
    kwargs.setdefault("description", "A test markdown document")
    return DocumentInput(data=content, filename="test.md", **kwargs)


def test_parse_returns_expected_dict():
    """Successful parse returns title, content, and empty annotation lists."""
    result = MarkdownParser().parse_document(_make_document(b"# My Article\nSome body text."))

    assert result["title"] == "test.md"
    assert result["content"] == "# My Article\nSome body text."
    assert result["description"] == "A test markdown document"
    assert result["pawls_file_content"] == []
    assert result["page_count"] == 1
    assert result["doc_labels"] == []
    assert result["labelled_text"] == []


def test_parse_decodes_utf8_bytes():
    """Non-ASCII UTF-8 bytes are decoded into the export content."""
    content = "Unicode content: éàü"
    result = MarkdownParser().parse_document(_make_document(content.encode("utf-8")))
    assert result["content"] == content


def test_parse_empty_document_returns_empty_content():
    """Empty input is a valid (empty) markdown document, not a failure."""
    result = MarkdownParser().parse_document(_make_document(b""))
    assert result["content"] == ""
    assert result["labelled_text"] == []


def test_parse_missing_description_defaults_to_empty_string():
    """Without a description, the result uses an empty string."""
    result = MarkdownParser().parse_document(
        _make_document(b"content", title="no-desc.md", description="")
    )
    assert result["description"] == ""
