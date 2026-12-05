"""RFC 822 email (.eml): headers as the record, the text as the body, attachments as children."""

from __future__ import annotations

import binascii
import email
import email.policy
import posixpath
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from email.message import EmailMessage
from functools import partial
from html.parser import HTMLParser
from typing import Any, ClassVar, Optional

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import DocumentParsingError
from doc_chipper.core.expander import BaseExpander, Expansion
from doc_chipper.expanders._limits import Budget, max_children_field, max_total_bytes_field

# Malformed parts a message can carry; they skip that part, not the message.
_DECODE_ERRORS = (LookupError, UnicodeError, ValueError, binascii.Error)
_HEADERS = (
    "from",
    "to",
    "cc",
    "bcc",
    "reply-to",
    "subject",
    "date",
    "message-id",
    "in-reply-to",
    "references",
    "thread-index",
    "thread-topic",
)


class _TextExtractor(HTMLParser):
    """Visible text of an HTML body (scripts and styles dropped)."""

    _SKIP = {"script", "style", "head"}
    _BREAKS = {"p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skipping += 1
        elif tag in self._BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP and self._skipping:
            self._skipping -= 1

    def handle_data(self, data):
        if not self._skipping:
            self.parts.append(data)

    def text(self) -> str:
        lines = [" ".join(line.split()) for line in "".join(self.parts).splitlines()]
        return "\n".join(line for line in lines if line)


def _safe_filename(name: Optional[str]) -> str:
    """The last path component of an attachment name (never ``../x`` or ``/x``)."""
    if not name:
        return ""
    base = posixpath.basename(name.replace("\\", "/")).strip()
    return "" if base in (".", "..") else base


def html_to_text(html: str) -> str:
    extractor = _TextExtractor()
    extractor.feed(html)
    extractor.close()
    return extractor.text()


def _fill_headers(message: EmailMessage, values: dict[str, Any]) -> None:
    for name, value in values.items():
        if value and not message.get(name):
            if name in message:
                del message[name]
            message[name] = " ".join(str(value).split())  # CR/LF is illegal in a header


class EmailExpander(BaseExpander):
    title = "Email Expander"
    description = (
        "Opens an RFC 822 email: headers as the record, the message text as the "
        "document body, attachments (including forwarded messages) as children."
    )
    author = "Open Source Legal"
    supported_mime_types: ClassVar[list[str]] = ["message/rfc822"]
    supported_extensions: ClassVar[list[str]] = ["eml"]

    @dataclass
    class Settings:
        max_children: int = max_children_field("DOC_CHIPPER_EMAIL_MAX_CHILDREN")
        max_total_bytes: int = max_total_bytes_field("DOC_CHIPPER_EMAIL_MAX_TOTAL_BYTES")

    def _expand_impl(self, document: DocumentInput, **all_kwargs: Any) -> Expansion:
        budget = Budget.from_settings(self.settings, all_kwargs)
        message = email.message_from_bytes(document.data, policy=email.policy.default)
        if not isinstance(message, EmailMessage) or not message.keys():
            raise DocumentParsingError(
                "Not an RFC 822 message (no headers)", is_transient=False, code="corrupt"
            )
        parts = (
            (part.get_filename(), part.get_content_type(), partial(self._part_bytes, part))
            for part in message.iter_attachments()
        )
        return self._expand_message(document, message, budget, parts)

    def _expand_message(
        self,
        document: DocumentInput,
        message: EmailMessage,
        budget: Budget,
        parts: Iterable[tuple[Optional[str], str, Callable[[], bytes]]],
    ) -> Expansion:
        record: dict[str, Any] = {"type": "email"}
        for name in _HEADERS:
            value = message.get(name)
            if value is not None:
                record[name.replace("-", "_")] = str(value)

        children: list[DocumentInput] = []
        attachments: list[dict[str, Any]] = []
        for index, (name, mime_type, read) in enumerate(parts):
            filename = _safe_filename(name) or f"attachment-{index + 1}"
            entry: dict[str, Any] = {"filename": filename, "mime_type": mime_type}
            attachments.append(entry)
            if budget.children >= budget.max_children:
                budget.admit(filename, 0)
                entry["skipped"] = "limit"
                continue
            try:
                data = read()
            except (*_DECODE_ERRORS, OSError, NotImplementedError) as e:
                code = "unsupported" if isinstance(e, NotImplementedError) else "corrupt"
                entry["skipped"] = code
                self.report(code, f"Attachment '{filename}' unreadable ({type(e).__name__})")
                continue
            entry["size"] = len(data)
            if not budget.admit(filename, len(data)):
                entry["skipped"] = "limit"
                continue
            entry["child"] = len(children)
            children.append(
                DocumentInput(
                    data=data,
                    filename=filename,
                    mime_type=mime_type,
                    title=filename,
                    metadata={"container_path": filename},
                )
            )
        record["attachments"] = attachments
        if budget.skipped:
            self.report("partial", f"{len(budget.skipped)} attachment(s) skipped: limits")
        try:
            body = self._body(message, document)
        except _DECODE_ERRORS as e:
            self.report("corrupt", f"Message body undecodable ({type(e).__name__})")
            body = None
        return Expansion(record=record, children=children, body=body)

    @staticmethod
    def _part_bytes(part: EmailMessage) -> bytes:
        if part.get_content_type() == "message/rfc822":
            inner = part.get_payload()
            if isinstance(inner, list) and inner:
                return inner[0].as_bytes()
        payload = part.get_payload(decode=True)
        return payload if isinstance(payload, bytes) else b""

    @staticmethod
    def _body(message: EmailMessage, document: DocumentInput) -> Optional[DocumentInput]:
        part = message.get_body(preferencelist=("plain", "html"))
        if part is None:
            return None
        try:
            text = part.get_content()
        except LookupError:
            # An unknown charset: keep the text, replacing undecodable bytes.
            payload = part.get_payload(decode=True) or b""
            text = payload.decode("utf-8", "replace")
        if part.get_content_type() == "text/html":
            text = html_to_text(text)
        stem = document.filename.rsplit(".", 1)[0] or "email"
        return DocumentInput(
            data=text.encode("utf-8"),
            filename=f"{stem}.txt",
            mime_type="text/plain",
            title=document.title or str(message.get("subject") or ""),
            document_id=document.document_id,
        )
