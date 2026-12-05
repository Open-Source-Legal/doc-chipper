"""ZIP archives: every file member becomes a child document."""

from __future__ import annotations

import io
import posixpath
import zipfile
import zlib
from dataclasses import dataclass
from typing import Any, ClassVar

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import DocumentParsingError
from doc_chipper.core.expander import BaseExpander, Expansion
from doc_chipper.expanders._limits import Budget, max_children_field, max_total_bytes_field

_ENCRYPTED_FLAG = 0x1
_IGNORED_PREFIXES = ("__MACOSX/",)


class ZipExpander(BaseExpander):
    title = "ZIP Expander"
    description = "Returns each file in a ZIP archive as a child document."
    author = "Open Source Legal"
    supported_mime_types: ClassVar[list[str]] = [
        "application/zip",
        "application/x-zip-compressed",
    ]
    supported_extensions: ClassVar[list[str]] = ["zip"]

    @dataclass
    class Settings:
        max_children: int = max_children_field("DOC_CHIPPER_ZIP_MAX_CHILDREN")
        max_total_bytes: int = max_total_bytes_field("DOC_CHIPPER_ZIP_MAX_TOTAL_BYTES")

    def _expand_impl(self, document: DocumentInput, **all_kwargs: Any) -> Expansion:
        budget = Budget.from_settings(self.settings, all_kwargs)
        try:
            archive = zipfile.ZipFile(io.BytesIO(document.data))
        except zipfile.BadZipFile as e:
            raise DocumentParsingError(
                f"Not a readable ZIP archive: {e}", is_transient=False, code="corrupt"
            ) from e
        members: list[dict[str, Any]] = []
        children: list[DocumentInput] = []
        with archive:
            for info in archive.infolist():
                if info.is_dir() or info.filename.startswith(_IGNORED_PREFIXES):
                    continue
                entry = {"path": info.filename, "size": info.file_size}
                members.append(entry)
                if info.flag_bits & _ENCRYPTED_FLAG:
                    entry["skipped"] = "encrypted"
                    self.report("encrypted", f"Archive member '{info.filename}' is encrypted")
                    continue
                if not budget.admit(info.filename, info.file_size):
                    entry["skipped"] = "limit"
                    continue
                try:
                    data = self._read_bounded(archive, info, budget)
                except (zipfile.BadZipFile, zlib.error, EOFError) as e:
                    self._reject(budget, info, entry, "corrupt", e)
                    continue
                except (NotImplementedError, RuntimeError) as e:
                    # AES (method 99), an unsupported compression method...
                    self._reject(budget, info, entry, "unsupported", e)
                    continue
                if data is None:
                    entry["skipped"] = "limit"
                    continue
                entry["child"] = len(children)
                children.append(
                    DocumentInput(
                        data=data,
                        filename=posixpath.basename(info.filename) or "member",
                        title=posixpath.basename(info.filename),
                        metadata={"container_path": info.filename},
                    )
                )
        if budget.skipped:
            self.report("partial", f"{len(budget.skipped)} archive member(s) skipped: limits")
        return Expansion(record={"type": "zip", "members": members}, children=children)

    def _reject(
        self, budget: Budget, info: zipfile.ZipInfo, entry: dict, code: str, exc: Exception
    ) -> None:
        """Skip an unreadable member but keep the rest of the archive."""
        budget.children -= 1
        budget.total_bytes -= info.file_size
        entry["skipped"] = code
        self.report(code, f"Archive member '{info.filename}' unreadable ({type(exc).__name__})")

    @staticmethod
    def _read_bounded(archive: zipfile.ZipFile, info: zipfile.ZipInfo, budget: Budget):
        """Read a member without trusting its declared size."""
        # admit() already counted the declared size; allow exactly that much.
        allowance = info.file_size
        with archive.open(info) as member:
            data = member.read(allowance + 1)
        if len(data) > allowance:
            budget.skipped.append(f"{info.filename}: larger than its declared size")
            budget.children -= 1
            budget.total_bytes -= info.file_size
            return None
        return data
