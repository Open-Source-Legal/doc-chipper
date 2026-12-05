"""The extractor request loop, driven in-process over a socketpair."""

import hashlib
import json
import os
import tempfile

import pytest

import doc_chipper
from doc_chipper.extractor.client import ExtractorError
from doc_chipper.extractor.protocol import Part, encode_frame, read_frame
from doc_chipper.extractor.server import ExtractorConfig

PARAGRAPHS = {"settings": {"text": {"chunkers": [{"name": "paragraph"}]}}}


def test_hello_extract_shutdown(run_extractor):
    running = run_extractor()
    client = running.client

    hello = client.hello()
    assert hello["ok"] is True
    assert hello["version"] == doc_chipper.__version__
    assert hello["protocol"] == 1
    assert hello["pid"] == os.getpid()
    assert "text" in {c["name"] for c in hello["components"]["parsers"]}

    result = client.extract(b"One.\n\nTwo.", "text/plain", filename="a.txt", options=PARAGRAPHS)
    assert result.header["parser"] == "text"
    assert result.export["content"] == "One.\n\nTwo."
    assert len(result.export["labelled_text"]) == 2
    assert result.thumbnail is None and result.converted_pdf is None
    assert result.diagnostics == [] and result.warnings == []
    assert "parse" in result.header["timings"]

    client.shutdown()
    assert running.finished()
    assert running.extractor.exit_code == 0


def test_extract_returns_thumbnail_and_converted_pdf_parts(run_extractor):
    client = run_extractor().client
    result = client.extract(
        b"legacy word bytes",
        "application/msword",
        filename="old.doc",
        options={
            "converter": "stubpdf",
            "parser": "echo",
            "thumbnail": True,
            "thumbnailer": "stubpng",
        },
    )
    assert result.header["converted_by"] == "stubpdf"
    assert result.converted_pdf is not None and result.converted_pdf.startswith(b"%PDF")
    assert result.thumbnail is not None
    assert result.thumbnail.data == b"\x89PNG-stub"
    assert result.thumbnail.type == "image/png"


def test_default_converter_applies_when_request_names_none(run_extractor):
    client = run_extractor(default_converter="stubpdf").client
    result = client.extract(
        b"x", "application/msword", filename="a.doc", options={"parser": "echo"}
    )
    assert result.header["converted_by"] == "stubpdf"


def test_permanent_error_carries_code_and_process_keeps_serving(run_extractor):
    client = run_extractor().client
    with pytest.raises(ExtractorError) as excinfo:
        client.extract(b"%PDF-1.7", "application/pdf", options={"parser": "encrypted"})
    err = excinfo.value
    assert err.type == "DocumentParsingError"
    assert err.transient is False
    assert err.code == "encrypted"
    assert err.header["diagnostics"] == []

    # Still serving.
    assert client.extract(b"ok", "text/plain", options={"parser": "echo"}).export["content"] == "ok"


def test_transient_error_is_flagged(run_extractor):
    with pytest.raises(ExtractorError) as excinfo:
        run_extractor().client.extract(b"x", "text/plain", options={"parser": "flaky"})
    assert excinfo.value.transient is True
    assert excinfo.value.code is None


@pytest.mark.parametrize(
    "options, error_type",
    [
        ({"parser": "nope"}, "ComponentNotFoundError"),
        ({"parser": "doc_chipper.parsers.oc_text_parser.TxtParser"}, "ComponentNotFoundError"),
        ({"allow_class_paths": True}, "InvalidOptions"),
        ({"settings": {"docling": {"service_url": "http://169.254.169.254"}}}, "SettingsRejected"),
    ],
)
def test_bad_requests_are_permanent_errors(run_extractor, options, error_type):
    with pytest.raises(ExtractorError) as excinfo:
        run_extractor().client.extract(b"x", "text/plain", options=options)
    assert excinfo.value.type == error_type
    assert excinfo.value.transient is False


def test_settings_policy_all_allows_network_settings(run_extractor):
    client = run_extractor(settings_policy="all").client
    options = {"parser": "echo", "settings": {"echo": {"anything_url": "http://x"}}}
    assert client.extract(b"x", "text/plain", options=options).export["content"] == "x"


def test_settings_policy_none_rejects_all_settings(run_extractor):
    with pytest.raises(ExtractorError, match="disabled"):
        run_extractor(settings_policy="none").client.extract(b"x", "text/plain", options=PARAGRAPHS)


@pytest.mark.parametrize(
    "header, parts, match",
    [
        ({"op": "extract", "mime_type": "text/plain"}, [], "'input' part"),
        ({"op": "extract", "mime_type": 3}, [Part("input", b"x")], "'mime_type' must be"),
        ({"op": "extract", "options": []}, [Part("input", b"x")], "'options' must be"),
        ({"op": "frobnicate"}, [], "Unknown op"),
    ],
)
def test_malformed_requests_get_error_frames(run_extractor, header, parts, match):
    client = run_extractor().client
    frame = client.request(header, parts)
    assert frame.header["ok"] is False
    assert match in frame.header["error"]["message"]
    assert frame.header["error"]["transient"] is False
    assert client.hello()["ok"] is True  # connection still aligned


def test_max_documents_exits_cleanly_after_the_last_response(run_extractor):
    running = run_extractor(max_documents=2)
    client = running.client
    client.hello()  # hello does not count
    client.extract(b"a", "text/plain", options={"parser": "echo"})
    with pytest.raises(ExtractorError):
        client.extract(b"b", "text/plain", options={"parser": "flaky"})  # failures count too
    assert running.finished()
    assert running.extractor.exit_code == 0
    assert running.extractor.documents_handled == 2


def test_per_request_tempdir_is_removed_before_the_response(run_extractor, base_tmpdir):
    client = run_extractor().client
    before = tempfile.gettempdir()

    result = client.extract(b"secret plaintext", "text/plain", options={"parser": "tempfile"})
    leaked = result.export["temp_file"]
    assert leaked.startswith(str(base_tmpdir))
    assert not os.path.exists(leaked)
    assert not os.path.exists(os.path.dirname(leaked))
    assert list(base_tmpdir.iterdir()) == []

    # Each request gets its own directory, and the process temp dir is restored.
    second = client.extract(b"x", "text/plain", options={"parser": "echo"})
    assert second.export["tempdir"] != os.path.dirname(leaked)
    assert tempfile.gettempdir() == before


def test_temp_cleanup_failure_stops_the_process(run_extractor, monkeypatch):
    from doc_chipper.extractor import server

    def refuse(path):
        raise OSError("read-only")

    monkeypatch.setattr(server.shutil, "rmtree", refuse)
    running = run_extractor()
    frame = running.client.request({"op": "extract"}, [Part("input", b"x")])
    assert frame.header["error"]["type"] == "TempCleanupError"
    assert running.finished()
    assert running.extractor.exit_code == 1


def test_truncated_frame_closes_the_connection(run_extractor):
    running = run_extractor()
    raw = encode_frame({"id": "1", "op": "extract"}, [Part("input", b"0123456789")])
    running.client._writer.write(raw[:-4])
    running.client._writer.flush()
    running.client._socket.shutdown(1)  # SHUT_WR: the peer sees EOF mid-part
    frame = read_frame(running.client._reader)
    assert frame is not None and frame.header["error"]["type"] == "ProtocolError"
    assert running.finished()


def test_garbage_header_gets_protocol_error(run_extractor):
    running = run_extractor()
    running.client._writer.write(b"\x00\x00\x00\x03{x}")
    running.client._writer.flush()
    frame = read_frame(running.client._reader)
    assert frame.header["ok"] is False
    assert frame.header["error"]["type"] == "ProtocolError"
    assert running.finished()


def test_export_part_is_compact_json(run_extractor):
    client = run_extractor().client
    frame = client.request(
        {"op": "extract", "mime_type": "text/plain", "options": {"parser": "echo"}},
        [Part("input", b"x")],
    )
    export = frame.part("export")
    assert export.type == "application/json"
    assert b": " not in export.data
    assert json.loads(export.data)["content"] == "x"


def test_config_validation():
    with pytest.raises(ValueError):
        ExtractorConfig(settings_policy="lax")
    with pytest.raises(ValueError):
        ExtractorConfig(max_documents=0)


def test_extractor_defaults_separate_images_compact_pawls_and_offsets(run_extractor):
    from tests.extractor.stubs import PNG

    result = run_extractor().client.extract(
        b"%PDF", "application/pdf", options={"parser": "images"}
    )
    png_hash = hashlib.sha256(PNG).hexdigest()
    assert set(result.images) == {png_hash}
    assert result.images[png_hash].data == PNG
    assert result.images[png_hash].type == "image/png"
    page = result.export["pawls_file_content"]["p"][0]
    assert page["o"] == [0, 6, None]
    assert page["t"][2][5]["p"] == f"doc-chipper-image:{png_hash}"
    assert b"base64" not in json.dumps(result.export).encode()
    assert result.diagnostics == [
        {
            "code": "ocr_low_confidence",
            "detail": "low OCR confidence",
            "page": 0,
            "component": "images",
        }
    ]
    provenance = result.provenance
    assert provenance["components"]["parser"] == "images=tests.extractor.stubs:ImageParser"
    assert len(provenance["settings_hash"]) == 64


def test_request_can_opt_back_into_the_classic_export(run_extractor):
    options = {
        "parser": "images",
        "images": "inline",
        "compact_pawls": False,
        "token_offsets": False,
    }
    result = run_extractor().client.extract(b"%PDF", "application/pdf", options=options)
    assert result.images == {}
    tokens = result.export["pawls_file_content"][0]["tokens"]
    assert "base64_data" in tokens[2] and "char_start" not in tokens[0]


def test_error_response_carries_diagnostics(run_extractor):
    with pytest.raises(ExtractorError) as excinfo:
        run_extractor().client.extract(b"x", "text/plain", options={"parser": "reportfail"})
    err = excinfo.value
    assert err.code == "corrupt"
    assert err.diagnostics == [
        {"code": "partial", "detail": "page 2 unreadable", "page": 1, "component": "reportfail"}
    ]


def test_expanded_container_returns_record_and_child_parts(run_extractor):
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("a.txt", b"alpha")
        archive.writestr("sub/b.txt", b"beta")
    result = run_extractor().client.extract(
        buf.getvalue(), "application/zip", filename="x.zip", options={"expander": "zip"}
    )
    assert result.header["expanded_by"] == "zip"
    assert result.record["type"] == "zip"
    assert [(meta["filename"], data) for meta, data in result.children] == [
        ("a.txt", b"alpha"),
        ("b.txt", b"beta"),
    ]
    assert result.children[1][0]["metadata"] == {"container_path": "sub/b.txt"}
    assert result.children[0][0]["mime_type"] == "text/plain"


def test_protocol_errors_are_permanent_and_exit_nonzero(run_extractor):
    running = run_extractor()
    running.client._writer.write(b"\x00\x00\x00\x03{x}")
    running.client._writer.flush()
    frame = read_frame(running.client._reader)
    assert frame.header["error"]["transient"] is False
    assert running.finished()
    assert running.extractor.exit_code == 1


def test_oversized_declared_part_is_a_protocol_error(run_extractor):
    running = run_extractor()
    header = json.dumps({"op": "extract", "parts": [{"name": "input", "length": 2**70}]})
    running.client._writer.write(len(header).to_bytes(4, "big") + header.encode())
    running.client._writer.flush()
    frame = read_frame(running.client._reader)
    assert frame.header["error"]["type"] == "ProtocolError"
    assert running.finished()


def test_orphaned_request_dirs_are_swept_but_locked_ones_kept(base_tmpdir):
    import subprocess
    import sys
    import time

    from doc_chipper.extractor.server import LOCK_FILE, Extractor

    # Left by a SIGKILLed process: lock file present, nobody holds it.
    orphan = base_tmpdir / "doc-chipper-req-dead"
    orphan.mkdir()
    (orphan / LOCK_FILE).touch()
    (orphan / "plaintext.txt").write_text("secret")
    # A crash before the lock existed, long ago.
    old = base_tmpdir / "doc-chipper-req-old"
    old.mkdir()
    os.utime(old, (time.time() - 3600, time.time() - 3600))
    # Just created by a sibling that is about to lock it.
    fresh = base_tmpdir / "doc-chipper-req-fresh"
    fresh.mkdir()
    # In use by a live sibling process (another PID namespace would look the same).
    busy = base_tmpdir / "doc-chipper-req-busy"
    busy.mkdir()
    (busy / LOCK_FILE).touch()
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import fcntl, os, sys; fd = os.open(sys.argv[1], os.O_RDONLY); "
            "fcntl.flock(fd, fcntl.LOCK_EX); print('locked', flush=True); sys.stdin.read()",
            str(busy / LOCK_FILE),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "locked"
        unrelated = base_tmpdir / "keep-me"
        unrelated.mkdir()
        Extractor(ExtractorConfig(), tmpdir=str(base_tmpdir))
        assert not orphan.exists() and not old.exists()
        assert busy.exists() and fresh.exists() and unrelated.exists()
    finally:
        holder.stdin.close()
        holder.wait(5)


def test_request_dir_is_locked_while_in_use(base_tmpdir):
    from doc_chipper.extractor.server import _in_use, request_tempdir

    with request_tempdir(str(base_tmpdir)) as path:
        assert _in_use(path)
    assert not os.path.exists(path)


def test_stamp_and_read_stamp_round_trip(run_extractor):
    from tests.unit.test_stampers import _png

    running = run_extractor(max_documents=3)
    client = running.client
    assert "image" in {c["name"] for c in client.hello()["components"]["stampers"]}
    original = _png()
    assert client.read_stamp(original, "image/png") is None

    stamped = client.stamp(original, "image/png", "tok-1", filename="a.png")
    assert stamped != original
    assert client.read_stamp(stamped, "image/png", stamper="image") == "tok-1"
    # Stamp requests count towards --max-documents.
    assert running.finished()


def test_stamp_rejects_bad_requests_and_keeps_serving(run_extractor):
    from tests.unit.test_stampers import _png

    client = run_extractor().client
    with pytest.raises(ExtractorError) as excinfo:
        client.stamp(_png(), "image/png", "tok", options={"visible_mark": "banner"})
    assert excinfo.value.type == "InvalidRequest"
    with pytest.raises(ExtractorError) as excinfo:
        client.stamp(b"hi", "text/plain", "tok")
    assert excinfo.value.code == "unsupported" and excinfo.value.transient is False
    with pytest.raises(ExtractorError) as excinfo:
        client.stamp(_png(), "image/png", "bad\ntoken")
    assert excinfo.value.type == "DocumentStampError"
    with pytest.raises(ExtractorError) as excinfo:
        client.stamp(
            _png(), "image/png", "tok", stamper="doc_chipper.stampers.pdf_stamper.PdfStamper"
        )
    assert excinfo.value.type == "ComponentNotFoundError"
    assert client.read_stamp(client.stamp(_png(), "image/png", "ok"), "image/png") == "ok"
