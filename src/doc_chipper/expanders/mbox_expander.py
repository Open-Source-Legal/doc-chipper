"""MBOX archives: one intact RFC 822 child per message."""

from __future__ import annotations

import mailbox
import tempfile
from contextlib import closing
from dataclasses import dataclass
from typing import Any, ClassVar

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import DocumentParsingError
from doc_chipper.core.expander import BaseExpander, Expansion
from doc_chipper.expanders._limits import Budget, max_children_field, max_total_bytes_field


class MboxExpander(BaseExpander):
    title = "MBOX Expander"
    description = "Returns each MBOX message as an RFC 822 child."
    author = "Open Source Legal"
    supported_mime_types: ClassVar[list[str]] = ["application/mbox", "application/x-mbox"]
    supported_extensions: ClassVar[list[str]] = ["mbox"]

    @dataclass
    class Settings:
        max_children: int = max_children_field("DOC_CHIPPER_MBOX_MAX_CHILDREN")
        max_total_bytes: int = max_total_bytes_field("DOC_CHIPPER_MBOX_MAX_TOTAL_BYTES")

    def _expand_impl(self, document: DocumentInput, **all_kwargs: Any) -> Expansion:
        if document.data and not document.data.startswith(b"From "):
            raise DocumentParsingError("Not an MBOX archive", is_transient=False, code="corrupt")
        budget = Budget.from_settings(self.settings, all_kwargs)
        result = Expansion(record={"type": "mbox", "messages": []})
        with tempfile.NamedTemporaryFile(suffix=".mbox") as source:
            source.write(document.data)
            source.flush()
            with closing(mailbox.mbox(source.name, create=False)) as archive:
                for index, key in enumerate(archive.iterkeys(), 1):
                    name = f"message-{index}.eml"
                    with archive.get_file(key) as member:
                        member.seek(0, 2)
                        size = member.tell()
                        entry = {"path": name, "size": size}
                        result.record["messages"].append(entry)
                        if not budget.admit(name, size):
                            entry["skipped"] = "limit"
                            continue
                        member.seek(0)
                        entry["child"] = len(result.children)
                        result.children.append(
                            DocumentInput(
                                data=member.read(size),
                                filename=name,
                                mime_type="message/rfc822",
                                metadata={"container_path": name},
                            )
                        )
        if budget.skipped:
            self.report("partial", f"{len(budget.skipped)} message(s) skipped: limits")
        return result
