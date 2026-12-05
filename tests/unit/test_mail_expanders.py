"""Mail containers return children without expanding them."""

import io
import mailbox
import struct
import sys
from datetime import UTC, datetime
from email import message_from_bytes, policy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import DocumentParsingError
from doc_chipper.expanders.email_expander import EmailExpander
from doc_chipper.options import PipelineOptions
from doc_chipper.pipeline import run_pipeline
from doc_chipper.registry import ComponentKind, get_component_class
from tests.unit.test_expanders import _email


def _expander(name, **settings):
    return get_component_class(ComponentKind.EXPANDER, name)(
        component_settings=settings, environ={}
    )


@pytest.fixture
def mbox_document(tmp_path):
    path = tmp_path / "mail.mbox"
    archive = mailbox.mbox(path)
    try:
        archive.add(_email())
        archive.add(b"Subject: Second\n\n>From a quoted line\n")
        archive.flush()
    finally:
        archive.close()
    return DocumentInput.from_path(path)


def test_mbox_returns_intact_messages_for_caller_to_expand(mbox_document):
    result = run_pipeline(mbox_document, PipelineOptions(expander="mbox"))
    assert result.expanded_by == "mbox" and result.parser == ""
    assert result.record["type"] == "mbox"
    assert len(result.children) == 2
    assert [entry["child"] for entry in result.record["messages"]] == [0, 1]
    first, second = result.children
    assert first.filename == "message-1.eml" and first.mime_type == "message/rfc822"
    assert first.metadata == {"container_path": first.filename}
    assert b">From a quoted line" in second.data
    email = EmailExpander(environ={}).expand(first)
    assert email.record["subject"] == "Signed agreement"
    assert len(email.children) == 2


@pytest.mark.parametrize("limit", ["max_children", "max_total_bytes"])
def test_mbox_limits_skip_large_messages_and_keep_later_small_ones(mbox_document, limit):
    settings = {limit: 1 if limit == "max_children" else 100}
    expander = _expander("mbox", **settings)
    result = expander.expand(mbox_document)
    kept = 0 if limit == "max_children" else 1
    assert len(result.children) == 1
    assert result.record["messages"][kept]["child"] == 0
    assert result.record["messages"][1 - kept]["skipped"] == "limit"
    assert [d.code for d in expander.diagnostics] == ["partial"]


def test_mbox_checks_limits_before_reading(monkeypatch, mbox_document):
    def unread(*args, **kwargs):
        pytest.fail("over-budget message was read")

    monkeypatch.setattr(mailbox._PartialFile, "read", unread)
    result = _expander("mbox").expand(mbox_document, max_total_bytes=0)
    assert result.children == []
    assert [entry["skipped"] for entry in result.record["messages"]] == ["limit", "limit"]


@pytest.mark.parametrize("data", [b"", b"not an mbox"])
def test_mbox_empty_or_corrupt(data):
    document = DocumentInput(data=data, filename="empty.mbox")
    if data:
        with pytest.raises(DocumentParsingError) as error:
            _expander("mbox").expand(document)
        assert error.value.code == "corrupt" and not error.value.is_transient
    else:
        result = _expander("mbox").expand(document)
        assert result.children == [] and result.record["messages"] == []


def _msg_bytes(html=False, forwarded_name="forwarded.msg"):
    pytest.importorskip("extract_msg")
    from extract_msg.ole_writer import OleWriter

    writer = OleWriter()
    for tag in ("0002", "0003", "0004"):
        writer.addEntry(["__nameid_version1.0", f"__substg1.0_{tag}0102"], b"")

    def add_message(prefix, embedded=False):
        writer.addEntry(prefix + ["__properties_version1.0"], bytes(24 if embedded else 32))
        strings = {
            "001A": "IPM.Note",
            "0037": "Signed agreement",
            "007D": "From: Alice <alice@example.com>\nTo: bob@example.com\n"
            "Cc: cc@example.com\nBcc: bcc@example.com\nReply-To: reply@example.com\n"
            "Date: Mon, 28 Sep 2026 09:00:00 +0000\nMessage-ID: <current@example.com>\n"
            "In-Reply-To: <parent@example.com>\nReferences: <root@example.com>\n",
        }
        if not html:
            strings["1000"] = "Please find the agreement."
        for tag, value in strings.items():
            writer.addEntry(prefix + [f"__substg1.0_{tag}001F"], value.encode("utf-16-le"))
        if html:
            writer.addEntry(
                prefix + ["__substg1.0_10130102"], "<p>Please find</p><p>caf\u00e9.</p>".encode()
            )

    add_message([])
    for index, name in enumerate(("../../note.txt", forwarded_name)):
        prefix = [f"__attach_version1.0_#{index:08X}"]
        method = 1 if index == 0 else 5
        writer.addEntry(
            prefix + ["__properties_version1.0"],
            bytes(8) + struct.pack("<IIQ", 0x37050003, 7, method),
        )
        writer.addEntry(prefix + ["__substg1.0_3707001F"], name.encode("utf-16-le"))
        if index == 0:
            writer.addEntry(prefix + ["__substg1.0_37010102"], b"attached")
        else:
            add_message(prefix + ["__substg1.0_3701000D"], embedded=True)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


@pytest.mark.parametrize("html", [False, True])
def test_msg_real_ole_headers_body_and_attachments(html):
    document = DocumentInput(data=_msg_bytes(html), filename="outlook.msg", document_id="123")
    result = _expander("msg").expand(document)
    assert result.record["type"] == "email"
    assert result.record["subject"] == "Signed agreement"
    assert result.record["from"] == "Alice <alice@example.com>"
    for header in (
        "to",
        "cc",
        "bcc",
        "reply_to",
        "date",
        "message_id",
        "in_reply_to",
        "references",
    ):
        assert result.record[header]
    assert result.record["message_id"] == "<current@example.com>"
    assert result.record["in_reply_to"] == "<parent@example.com>"
    assert result.body.text().strip() == (
        "Please find\ncaf\u00e9." if html else "Please find the agreement."
    )
    assert result.body.document_id == "123" and result.body.title == "Signed agreement"
    attachment, forwarded = result.children
    assert attachment.filename == "note.txt" and attachment.data == b"attached"
    assert forwarded.mime_type == "application/vnd.ms-outlook"
    assert forwarded.data.startswith(bytes.fromhex("D0CF11E0A1B11AE1"))
    assert _expander("msg").expand(forwarded).record["subject"] == "Signed agreement"


@pytest.mark.parametrize("settings", [{"max_children": 1}, {"max_total_bytes": 8}])
def test_msg_limits(settings):
    expander = _expander("msg", **settings)
    result = expander.expand(DocumentInput(data=_msg_bytes(), filename="outlook.msg"))
    assert [child.filename for child in result.children] == ["note.txt"]
    assert result.record["attachments"][1]["skipped"] == "limit"
    assert [d.code for d in expander.diagnostics] == ["partial"]


def test_msg_fills_missing_transport_headers(monkeypatch):
    source = SimpleNamespace(
        header=message_from_bytes(b"X-Test: 1\n", policy=policy.default),
        sender="alice@example.com",
        to="bob@example.com",
        cc="cc@example.com",
        bcc="bcc@example.com",
        subject="Partial\r\n reply",
        date=datetime(2026, 9, 27, tzinfo=UTC),
        messageId="<id@example.com>",
        inReplyTo="<parent@example.com>",
        body="hello",
        listDir=Mock(return_value=[]),
        close=Mock(),
    )
    from contextlib import closing

    monkeypatch.setitem(
        sys.modules, "extract_msg", SimpleNamespace(openMsg=lambda *a, **kw: closing(source))
    )
    result = _expander("msg").expand(DocumentInput(data=b"msg", filename="mail.msg"))
    assert result.record["from"] == "alice@example.com"
    assert result.record["subject"] == "Partial reply"
    assert result.record["to"] == "bob@example.com"
    assert result.record["cc"] == "cc@example.com" and result.record["bcc"] == "bcc@example.com"
    assert result.record["message_id"] == "<id@example.com>" and result.record["date"]
    source.close.assert_called_once()


def test_msg_count_limit_prevents_attachment_reads(monkeypatch):
    extract_msg = pytest.importorskip("extract_msg")
    get_stream = extract_msg.MSGFile.getStream

    def bounded_read(source, path, *args, **kwargs):
        if "__attach" in str(path) and "37010102" in str(path):
            pytest.fail("over-budget attachment was read")
        return get_stream(source, path, *args, **kwargs)

    monkeypatch.setattr(extract_msg.MSGFile, "getStream", bounded_read)
    result = _expander("msg", max_children=0).expand(
        DocumentInput(data=_msg_bytes(), filename="mail.msg")
    )
    assert result.children == []
    assert [part["skipped"] for part in result.record["attachments"]] == ["limit", "limit"]


def test_msg_bad_attachment_keeps_message_and_siblings(monkeypatch):
    extract_msg = pytest.importorskip("extract_msg")

    def broken(*args, **kwargs):
        raise extract_msg.exceptions.StandardViolationError("bad attachment")

    monkeypatch.setattr(extract_msg.Attachment, "__init__", broken)
    expander = _expander("msg")
    result = expander.expand(DocumentInput(data=_msg_bytes(), filename="mail.msg"))
    assert result.body.text().strip() == "Please find the agreement."
    assert [child.filename for child in result.children] == ["forwarded.msg"]
    assert result.record["attachments"][0]["skipped"] == "corrupt"
    assert [d.code for d in expander.diagnostics] == ["corrupt"]


def test_msg_unnamed_embedded_message_still_routes_to_msg():
    expander = _expander("msg")
    result = expander.expand(DocumentInput(data=_msg_bytes(forwarded_name=""), filename="mail.msg"))
    child = result.children[1]
    assert child.mime_type == "application/vnd.ms-outlook"
    assert child.filename == "attachment-2.msg" and expander.can_expand(child)


@pytest.mark.parametrize("name,module", [("msg", "extract_msg"), ("pst", "pypff")])
def test_optional_mail_dependencies_missing(monkeypatch, name, module):
    monkeypatch.setitem(sys.modules, module, None)
    with pytest.raises(DocumentParsingError, match=rf"\[{name}\]") as error:
        _expander(name).expand(DocumentInput(data=b"", filename=f"mail.{name}"))
    assert error.value.code == "unsupported" and not error.value.is_transient


@pytest.mark.parametrize("name,module", [("msg", "extract_msg"), ("pst", "pypff")])
def test_real_optional_reader_rejects_corrupt_input(name, module):
    pytest.importorskip(module)
    with pytest.raises(DocumentParsingError) as error:
        _expander(name).expand(DocumentInput(data=b"broken", filename=f"mail.{name}"))
    assert error.value.code == "corrupt" and not error.value.is_transient


def _pst_message(**overrides):
    return SimpleNamespace(
        **{
            "transport_headers": "From: alice@example.com\nTo: bob@example.com\n"
            "Subject: Agreement\nMessage-ID: <pst@example.com>\n"
            "In-Reply-To: <parent@example.com>\nContent-Type: multipart/mixed; boundary=old\n",
            "subject": "Agreement",
            "sender_name": "Alice",
            "client_submit_time": None,
            "plain_text_body": b"Please sign.",
            "html_body": None,
            "attachments": [],
            "number_of_record_sets": 0,
            "recipients": None,
            **overrides,
        }
    )


def _pst_folder(name="", messages=(), folders=()):
    folder = SimpleNamespace(
        name=name,
        number_of_sub_messages=len(messages),
        number_of_sub_folders=len(folders),
        get_sub_message=Mock(side_effect=lambda index: messages[index]),
        get_sub_folder=Mock(side_effect=lambda index: folders[index]),
    )
    folder.identifier = id(folder)
    return folder


def _pst_properties(values):
    return SimpleNamespace(
        entries=[
            SimpleNamespace(entry_type=tag, data_as_string=value) for tag, value in values.items()
        ]
    )


@pytest.fixture
def pst_source(monkeypatch):
    attachment = SimpleNamespace(
        number_of_record_sets=1,
        get_record_set=lambda index: _pst_properties({0x3707: "../note.txt"}),
        size=8,
        read_buffer=Mock(return_value=b"attached"),
    )
    nested = _pst_folder("Nested", [_pst_message(attachments=[attachment])])
    inbox = _pst_folder("Inbox", [_pst_message()], [nested])
    archive = SimpleNamespace(
        open_file_object=Mock(),
        close=Mock(),
        get_root_folder=Mock(return_value=_pst_folder(folders=[inbox])),
    )
    monkeypatch.setitem(sys.modules, "pypff", SimpleNamespace(file=lambda: archive))
    return archive, inbox, nested, attachment


def test_pst_folder_paths_messages_and_attachments(pst_source):
    archive, _, _, attachment = pst_source
    result = run_pipeline(
        DocumentInput(data=b"pst", filename="mail.pst"), PipelineOptions(expander="pst")
    )
    assert result.parser == "" and result.record["type"] == "pst"
    assert result.record["folders"] == ["Inbox", "Inbox/Nested"]
    assert [c.metadata["container_path"] for c in result.children] == [
        "Inbox/message-1.eml",
        "Inbox/Nested/message-1.eml",
    ]
    message = EmailExpander(environ={}).expand(result.children[1])
    assert message.record["message_id"] == "<pst@example.com>"
    assert message.record["in_reply_to"] == "<parent@example.com>"
    assert message.body.text().strip() == "Please sign."
    assert message.children[0].data == b"attached" and message.children[0].filename == "note.txt"
    attachment.read_buffer.assert_called_once_with(9)
    archive.close.assert_called_once()


@pytest.mark.parametrize("limit", ["max_children", "max_total_bytes"])
def test_pst_limits_before_reading(pst_source, limit):
    archive, inbox, nested, attachment = pst_source
    expander = _expander("pst", **{limit: 0})
    result = expander.expand(DocumentInput(data=b"pst", filename="mail.pst"))
    assert result.children == []
    assert [entry["skipped"] for entry in result.record["messages"]] == ["limit", "limit"]
    assert [d.code for d in expander.diagnostics] == ["partial"]
    inbox.get_sub_message.assert_not_called()
    nested.get_sub_message.assert_not_called()
    attachment.read_buffer.assert_not_called()
    archive.close.assert_called_once()


def test_pst_oversized_attachment_is_not_read(pst_source):
    _, _, _, attachment = pst_source
    attachment.size = 10_000
    expander = _expander("pst", max_total_bytes=1_000)
    result = expander.expand(DocumentInput(data=b"pst", filename="mail.pst"))
    assert len(result.children) == 1
    assert result.record["messages"][1]["skipped"] == "limit"
    attachment.read_buffer.assert_not_called()
    assert [d.code for d in expander.diagnostics] == ["partial"]


def test_pst_bad_message_does_not_lose_siblings(pst_source):
    archive, inbox, _, _ = pst_source
    inbox.get_sub_message.side_effect = OSError("bad message")
    expander = _expander("pst")
    result = expander.expand(DocumentInput(data=b"pst", filename="mail.pst"))
    assert len(result.children) == 1
    assert result.record["messages"][0]["skipped"] == "corrupt"
    assert [d.code for d in expander.diagnostics] == ["corrupt"]
    archive.close.assert_called_once()


def test_pst_bounds_serialized_size(pst_source):
    document = DocumentInput(data=b"pst", filename="mail.pst")
    first_size = len(_expander("pst").expand(document).children[0].data)
    expander = _expander("pst", max_total_bytes=first_size - 1)
    result = expander.expand(document)
    assert result.children == []
    assert [entry["skipped"] for entry in result.record["messages"]] == ["limit", "limit"]


@pytest.mark.parametrize("limit", ["max_children", "max_total_bytes"])
def test_pst_budget_is_shared_across_folders(pst_source, limit):
    _, _, nested, attachment = pst_source
    document = DocumentInput(data=b"pst", filename="mail.pst")
    first = _expander("pst").expand(document).children[0]
    nested.get_sub_message.reset_mock()
    attachment.read_buffer.reset_mock()
    expander = _expander("pst", **{limit: 1 if limit == "max_children" else len(first.data)})
    result = expander.expand(document)
    assert [c.data for c in result.children] == [first.data]
    assert result.record["messages"][1]["skipped"] == "limit"
    assert [d.code for d in expander.diagnostics] == ["partial"]
    nested.get_sub_message.assert_not_called()
    attachment.read_buffer.assert_not_called()


def test_pst_metadata_without_transport_headers(pst_source):
    _, inbox, _, _ = pst_source
    values = {
        0x0C1F: "alice@example.com",
        0x0E04: "Bob <bob@example.com>",
        0x1035: "<id@example.com>",
        0x1042: "<parent@example.com>",
    }
    inbox.get_sub_message.side_effect = None
    inbox.get_sub_message.return_value = _pst_message(
        transport_headers=None,
        client_submit_time=datetime(2026, 9, 27, tzinfo=UTC),
        number_of_record_sets=1,
        get_record_set=lambda index: _pst_properties(values),
    )
    result = _expander("pst").expand(DocumentInput(data=b"pst", filename="mail.pst"))
    email = EmailExpander(environ={}).expand(result.children[0])
    assert email.record["from"] == "Alice <alice@example.com>"
    assert email.record["to"] == "Bob <bob@example.com>"
    assert email.record["message_id"] == "<id@example.com>"
    assert email.record["in_reply_to"] == "<parent@example.com>"
    assert email.record["subject"] == "Agreement" and email.record["date"]


@pytest.mark.parametrize("plain", [None, "Plain caf\u00e9".encode()])
def test_pst_preserves_body_alternatives_and_encodings(pst_source, plain):
    _, inbox, _, _ = pst_source
    inbox.get_sub_message.side_effect = None
    inbox.get_sub_message.return_value = _pst_message(
        transport_headers="Subject: Bodies\nContent-Type: text/html; charset=windows-1252\n",
        plain_text_body=plain,
        html_body=b"<p>HTML caf\xe9</p>",
    )
    result = _expander("pst").expand(DocumentInput(data=b"pst", filename="mail.pst"))
    message = message_from_bytes(result.children[0].data, policy=policy.default)
    assert message.get_body(("html",)).get_content() == "<p>HTML caf\u00e9</p>"
    if plain:
        assert message.get_body(("plain",)).get_content() == "Plain caf\u00e9"
