"""Outlook MSG: the email contract, with embedded messages left as MSG children."""

from __future__ import annotations

import email
import email.policy
from dataclasses import dataclass
from email.utils import format_datetime
from functools import partial
from typing import Any, ClassVar

from doc_chipper.core.document import DocumentInput, guess_mime_type
from doc_chipper.core.exceptions import DocumentParsingError
from doc_chipper.core.expander import Expansion
from doc_chipper.expanders._limits import Budget, max_children_field, max_total_bytes_field
from doc_chipper.expanders.email_expander import EmailExpander, _fill_headers


class MsgExpander(EmailExpander):
    title = "MSG Expander"
    description = "Opens Outlook MSG emails and returns attachments as children. Requires [msg]."
    supported_mime_types: ClassVar[list[str]] = ["application/vnd.ms-outlook"]
    supported_extensions: ClassVar[list[str]] = ["msg"]

    @dataclass
    class Settings:
        max_children: int = max_children_field("DOC_CHIPPER_MSG_MAX_CHILDREN")
        max_total_bytes: int = max_total_bytes_field("DOC_CHIPPER_MSG_MAX_TOTAL_BYTES")

    def _expand_impl(self, document: DocumentInput, **all_kwargs: Any) -> Expansion:
        try:
            import extract_msg
        except ImportError as e:
            raise DocumentParsingError(
                "Install doc-chipper[msg]", is_transient=False, code="unsupported"
            ) from e
        budget = Budget.from_settings(self.settings, all_kwargs)
        try:
            with extract_msg.openMsg(bytes(document.data), delayAttachments=True) as source:
                message = email.message_from_string(
                    source.header.as_string(), policy=email.policy.default
                )
                charset = message.get_content_charset() or "utf-8"
                message.clear_content()
                _fill_headers(
                    message,
                    {
                        name: getattr(source, attr, None)
                        for name, attr in (
                            ("From", "sender"),
                            ("To", "to"),
                            ("Cc", "cc"),
                            ("Bcc", "bcc"),
                            ("Subject", "subject"),
                            ("Message-ID", "messageId"),
                            ("In-Reply-To", "inReplyTo"),
                        )
                    },
                )
                if source.date:
                    _fill_headers(message, {"Date": format_datetime(source.date)})
                if source.body:
                    message.set_content(source.body)
                elif source.htmlBody:
                    message.set_content(
                        source.htmlBody,
                        maintype="text",
                        subtype="html",
                        params={"charset": charset},
                    )
                return self._expand_message(document, message, budget, self._parts(source))
        except Exception as e:
            raise DocumentParsingError(
                f"Unreadable MSG ({type(e).__name__})",
                is_transient=False,
                code="unsupported" if isinstance(e, NotImplementedError) else "corrupt",
            ) from e

    @staticmethod
    def _parts(source):
        # source.attachments eagerly reads every payload, including over-budget ones.
        directories = dict.fromkeys(
            path[0] for path in source.listDir(False, True, False) if path[0].startswith("__attach")
        )
        for index, directory in enumerate(directories, 1):
            name = source.getStringStream(
                [directory, "__substg1.0_3707"]
            ) or source.getStringStream([directory, "__substg1.0_3704"])
            mime = source.getStringStream([directory, "__substg1.0_370E"]) or guess_mime_type(
                name or ""
            )
            if source.exists([directory, "__substg1.0_3701000D", "__properties_version1.0"]):
                name = name or f"attachment-{index}.msg"
                mime = "application/vnd.ms-outlook"
            yield name, mime, partial(MsgExpander._attachment_bytes, source, directory)

    @staticmethod
    def _attachment_bytes(source, directory) -> bytes:
        try:
            data = source.initAttachmentFunc(source, directory).data
            if isinstance(data, bytes):
                return data
            if hasattr(data, "exportBytes"):
                try:
                    return data.exportBytes()
                finally:
                    data.close()
            raise NotImplementedError("Unsupported MSG attachment")
        except NotImplementedError:
            raise
        except Exception as e:
            raise ValueError("Unreadable MSG attachment") from e
