"""The input every Doc Chipper pipeline component operates on.

OpenContracts components loaded a ``Document`` row by primary key and read its
file from Django storage. Doc Chipper components are storage-agnostic: callers
hand them a :class:`DocumentInput` carrying the raw bytes plus the metadata the
parsers need (filename for extension sniffing, MIME type for routing, an
optional human title that some remote services use as the upload filename).
"""

from __future__ import annotations

import mimetypes
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from doc_chipper.constants import OCTET_STREAM_MIME_TYPE
from doc_chipper.core.file_types import FileTypeEnum


@dataclass(frozen=True)
class DocumentInput:
    """Raw document bytes plus the metadata components route on.

    Attributes:
        data: The file contents.
        filename: Original filename (used for extension sniffing and as the
            multipart upload name for remote parsers).
        mime_type: MIME type. When omitted it is inferred from ``filename``.
        title: Optional human-readable title.
        description: Optional description carried into the export's
            ``description`` field.
        document_id: Opaque caller-supplied identifier used only in log lines
            and derived filenames (``doc_<id>.pdf``). Never dereferenced.
        metadata: Free-form caller metadata carried through untouched.
    """

    data: bytes
    filename: str = "document"
    mime_type: str = ""
    title: str = ""
    description: str = ""
    document_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.data, (bytes, bytearray, memoryview)):
            raise TypeError("DocumentInput.data must be bytes")
        if self.mime_type:
            normalized = self.mime_type.split(";")[0].strip().lower()
            object.__setattr__(self, "mime_type", normalized)
        else:
            object.__setattr__(self, "mime_type", guess_mime_type(self.filename))

    @classmethod
    def from_path(
        cls, path: str | os.PathLike[str], mime_type: str = "", **kwargs: Any
    ) -> "DocumentInput":
        """Build a DocumentInput from a file on disk."""
        p = Path(path)
        return cls(data=p.read_bytes(), filename=p.name, mime_type=mime_type, **kwargs)

    @property
    def size(self) -> int:
        return len(self.data)

    @property
    def file_type(self) -> Optional[FileTypeEnum]:
        """The :class:`FileTypeEnum` for this document's MIME type, if known."""
        return FileTypeEnum.from_mimetype(self.mime_type)

    @property
    def label(self) -> str:
        """Short identifier for log lines."""
        return self.document_id or self.filename

    @property
    def stem(self) -> str:
        """Filename without extension, falling back to ``doc_<id>``."""
        stem = os.path.splitext(os.path.basename(self.filename))[0].strip()
        return stem or f"doc_{self.document_id or 'upload'}"

    def text(self, encoding: str = "utf-8") -> str:
        """Decode the payload as text, replacing undecodable bytes."""
        return bytes(self.data).decode(encoding, errors="replace")

    def with_data(self, data: bytes, *, filename: str, mime_type: str) -> "DocumentInput":
        """Return a copy carrying new bytes (used after file conversion)."""
        return DocumentInput(
            data=data,
            filename=filename,
            mime_type=mime_type,
            title=self.title,
            description=self.description,
            document_id=self.document_id,
            metadata=dict(self.metadata),
        )


# Extensions the stdlib ``mimetypes`` table misses or maps inconsistently
# across platforms.
_EXTRA_MIME_TYPES = {
    ".msg": "application/vnd.ms-outlook",
    ".mbox": "application/mbox",
    ".pst": "application/vnd.ms-outlook-pst",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".caml": "text/markdown",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def guess_mime_type(filename: str) -> str:
    """Best-effort MIME type from a filename's extension."""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext in _EXTRA_MIME_TYPES:
        return _EXTRA_MIME_TYPES[ext]
    guessed, _ = mimetypes.guess_type(filename or "")
    return guessed or OCTET_STREAM_MIME_TYPE
