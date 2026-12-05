"""Per-token character offsets into ``export["content"]`` (G5).

Each PAWLs text token gains ``char_start``/``char_end`` such that
``content[char_start:char_end] == token["text"]``. A caller can then map any
span of the text back to its tokens and bounding boxes without re-deriving
the parser's join rules.

Offsets are found by aligning tokens, in page and reading order, against the
content:

- A token matches **strictly** when it occurs at or after the cursor and the
  skipped gap is short and holds no letters or digits. That is always the
  case when the parser built ``content`` by joining its tokens, as the
  pdfplumber and chunked paths do.
- Otherwise the token may **resync** further ahead, within a bounded window,
  but only when the following token also matches strictly right after it.
  This covers content with extra markup, such as headings or table pipes,
  without guessing from a single common word.
- A token that matches neither way gets no offsets. It never gets wrong ones.

A parser that knows exact offsets may set the fields itself. Tokens that
already carry them are kept, and they move the cursor.
"""

from __future__ import annotations

from typing import Any, Optional

from doc_chipper.types.dicts import OpenContractDocExport

MAX_STRICT_GAP = 16
RESYNC_WINDOW = 2000


def _gap_ok(content: str, start: int, end: int) -> bool:
    if end - start > MAX_STRICT_GAP:
        return False
    return not any(ch.isalnum() for ch in content[start:end])


def _strict(content: str, text: str, cursor: int) -> Optional[int]:
    index = content.find(text, cursor, cursor + MAX_STRICT_GAP + len(text))
    if index < 0 or not _gap_ok(content, cursor, index):
        return None
    return index


def _text_tokens(export: OpenContractDocExport) -> list[dict[str, Any]]:
    pages = export.get("pawls_file_content")
    if not isinstance(pages, list):
        return []
    tokens: list[dict[str, Any]] = []
    for page in pages:
        if not isinstance(page, dict):
            continue
        for token in page.get("tokens") or []:
            if not isinstance(token, dict) or token.get("is_image"):
                continue
            text = token.get("text")
            if isinstance(text, str) and text.strip():
                tokens.append(token)
    return tokens


def assign_token_offsets(export: OpenContractDocExport) -> int:
    """Set ``char_start``/``char_end`` on the export's text tokens in place.

    Returns:
        How many tokens have offsets afterwards.
    """
    content = export.get("content")
    if not isinstance(content, str) or not content:
        return 0
    tokens = _text_tokens(export)
    cursor = 0
    assigned = 0
    for i, token in enumerate(tokens):
        text = token["text"]
        start = token.get("char_start")
        if (
            isinstance(start, int)
            and not isinstance(start, bool)
            and 0 <= start <= len(content) - len(text)
            and content[start : start + len(text)] == text
        ):
            token["char_end"] = start + len(text)
            cursor = max(cursor, start + len(text))
            assigned += 1
            continue
        token.pop("char_start", None)
        token.pop("char_end", None)
        index = _strict(content, text, cursor)
        if index is None:
            index = _resync(content, tokens, i, cursor)
        if index is None:
            continue
        token["char_start"] = index
        token["char_end"] = index + len(text)
        cursor = index + len(text)
        assigned += 1
    return assigned


def _resync(content: str, tokens: list[dict[str, Any]], i: int, cursor: int) -> Optional[int]:
    text = tokens[i]["text"]
    following = tokens[i + 1]["text"] if i + 1 < len(tokens) else None
    limit = min(len(content), cursor + RESYNC_WINDOW)
    index = content.find(text, cursor, limit)
    while index >= 0:
        end = index + len(text)
        if following is None:
            # The last token: accept only if nothing but separators follows.
            return index if not any(ch.isalnum() for ch in content[end:]) else None
        if _strict(content, following, end) is not None:
            return index
        index = content.find(text, index + 1, limit)
    return None
