"""PST folder paths and RFC 822 message children, using optional libpff bindings."""

from __future__ import annotations

import email
import email.policy
import io
import posixpath
from dataclasses import dataclass
from email.utils import format_datetime, formataddr
from typing import Any, ClassVar

from doc_chipper.core.document import DocumentInput, guess_mime_type
from doc_chipper.core.exceptions import DocumentParsingError
from doc_chipper.core.expander import BaseExpander, Expansion
from doc_chipper.expanders._limits import Budget, max_children_field, max_total_bytes_field
from doc_chipper.expanders.email_expander import _fill_headers, _safe_filename


def _property(source, tag):
    """Read a MAPI string property using the stable libpff record API."""
    if source.number_of_record_sets:
        for entry in source.get_record_set(0).entries:
            if entry.entry_type == tag:
                return entry.data_as_string
    return None


class PstExpander(BaseExpander):
    title = "PST Expander"
    description = "Returns PST messages as RFC 822 children with folder paths. Requires [pst]."
    author = "Open Source Legal"
    supported_mime_types: ClassVar[list[str]] = [
        "application/vnd.ms-outlook-pst",
        "application/x-pst",
    ]
    supported_extensions: ClassVar[list[str]] = ["pst"]

    @dataclass
    class Settings:
        max_children: int = max_children_field("DOC_CHIPPER_PST_MAX_CHILDREN")
        max_total_bytes: int = max_total_bytes_field("DOC_CHIPPER_PST_MAX_TOTAL_BYTES")

    def _expand_impl(self, document: DocumentInput, **all_kwargs: Any) -> Expansion:
        try:
            import pypff
        except ImportError as e:
            raise DocumentParsingError(
                "Install doc-chipper[pst]", is_transient=False, code="unsupported"
            ) from e
        budget = Budget.from_settings(self.settings, all_kwargs)
        result = Expansion(record={"type": "pst", "folders": [], "messages": []})
        archive = pypff.file()
        try:
            archive.open_file_object(io.BytesIO(document.data))
        except (OSError, ValueError) as e:
            raise DocumentParsingError("Unreadable PST", is_transient=False, code="corrupt") from e
        try:
            stack = [(archive.get_root_folder(), "")]
            seen = set()
            while stack:
                folder, parent = stack.pop()
                if folder is None or folder.identifier in seen:
                    continue
                seen.add(folder.identifier)
                path = posixpath.join(parent, _safe_filename(folder.name)).rstrip("/")
                if path:
                    result.record["folders"].append(path)
                for index in range(folder.number_of_sub_messages):
                    self._add_message(result, budget, folder, index, path)
                stack.extend(
                    (folder.get_sub_folder(index), path)
                    for index in reversed(range(folder.number_of_sub_folders))
                )
        except (OSError, ValueError) as e:
            raise DocumentParsingError(
                "Unreadable PST folders", is_transient=False, code="corrupt"
            ) from e
        finally:
            archive.close()
        if budget.skipped:
            self.report("partial", f"{len(budget.skipped)} message(s) skipped: limits")
        return result

    def _add_message(self, result, budget, folder, index, path):
        name = f"message-{index + 1}.eml"
        path = posixpath.join(path, name)
        entry = {"path": path}
        result.record["messages"].append(entry)
        try:
            if budget.children >= budget.max_children or not budget.remaining_bytes():
                raise OverflowError
            data = self._message_bytes(folder.get_sub_message(index), budget.remaining_bytes())
        except OverflowError:
            budget.admit(path, budget.remaining_bytes() + 1)
            entry["skipped"] = "limit"
            return
        except (OSError, ValueError) as e:
            entry["skipped"] = "corrupt"
            self.report("corrupt", f"PST message unreadable ({type(e).__name__})")
            return
        if not budget.admit(path, len(data)):
            entry["skipped"] = "limit"
            return
        entry.update(size=len(data), child=len(result.children))
        result.children.append(
            DocumentInput(
                data=data,
                filename=name,
                mime_type="message/rfc822",
                metadata={"container_path": path},
            )
        )

    @staticmethod
    def _message_bytes(source, limit: int) -> bytes:
        headers = source.transport_headers or ""
        message = email.message_from_string(headers, policy=email.policy.default)
        charset = message.get_content_charset() or "utf-8"
        message.clear_content()
        sender = _property(source, 0x5D01) or _property(source, 0x0C1F)
        _fill_headers(
            message,
            {
                "Subject": source.subject,
                "From": formataddr((source.sender_name or "", sender))
                if sender
                else source.sender_name,
                **{
                    name: _property(source, tag)
                    for name, tag in (
                        ("To", 0x0E04),
                        ("Cc", 0x0E03),
                        ("Bcc", 0x0E02),
                        ("Message-ID", 0x1035),
                        ("In-Reply-To", 0x1042),
                        ("References", 0x1039),
                    )
                },
            },
        )
        if "Date" not in message and source.client_submit_time:
            message["Date"] = format_datetime(source.client_submit_time)
        bodies = [
            (data, subtype, encoding)
            for data, subtype, encoding in (
                (source.plain_text_body, "plain", "utf-8"),
                (source.html_body, "html", charset),
            )
            if data
        ] or [(b"", "plain", "utf-8")]
        remaining = limit - len(headers.encode("utf-8")) - sum(len(data) for data, _, _ in bodies)
        if remaining < 0:
            raise OverflowError
        for index, (data, subtype, encoding) in enumerate(bodies):
            add = message.add_alternative if index else message.set_content
            add(data, maintype="text", subtype=subtype, params={"charset": encoding})
        for index, attachment in enumerate(source.attachments, 1):
            size = attachment.size
            if size > remaining:
                raise OverflowError
            data = attachment.read_buffer(size + 1)
            if len(data) != size:
                raise ValueError("PST attachment size mismatch")
            remaining -= size
            name = (
                _safe_filename(_property(attachment, 0x3707) or _property(attachment, 0x3704))
                or f"attachment-{index}"
            )
            maintype, subtype = guess_mime_type(name).split("/", 1)
            message.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
        data = message.as_bytes()
        if len(data) > limit:
            raise OverflowError
        return data
