import io
import struct

import pytest

from doc_chipper.extractor.protocol import (
    MAX_HEADER_BYTES,
    Part,
    ProtocolError,
    encode_frame,
    read_frame,
)


def test_round_trip_with_binary_parts():
    parts = [Part("input", b"\x00\xffbinary", "application/pdf"), Part("empty", b"")]
    stream = io.BytesIO(encode_frame({"id": "1", "op": "extract", "x": "é"}, parts) * 2)
    for _ in range(2):
        frame = read_frame(stream)
        assert frame.header["op"] == "extract" and frame.header["x"] == "é"
        assert frame.header["parts"] == [
            {"name": "input", "length": 8, "type": "application/pdf"},
            {"name": "empty", "length": 0, "type": "application/octet-stream"},
        ]
        assert frame.part("input").data == b"\x00\xffbinary"
        assert frame.part("empty").data == b""
        assert frame.part("missing") is None
    assert read_frame(stream) is None  # clean EOF between frames


def test_header_json_never_carries_base64():
    raw = encode_frame({"op": "extract"}, [Part("input", b"\x01\x02\x03")])
    assert raw.endswith(b"\x01\x02\x03")


def _raw(header: bytes) -> io.BytesIO:
    return io.BytesIO(struct.pack(">I", len(header)) + header)


@pytest.mark.parametrize(
    "stream, match",
    [
        (io.BytesIO(b"\x00\x00"), "mid-frame"),
        (io.BytesIO(struct.pack(">I", 10) + b"{}"), "mid-frame"),
        (io.BytesIO(struct.pack(">I", MAX_HEADER_BYTES + 1)), "exceeds"),
        (_raw(b"\xff"), "UTF-8 JSON"),
        (_raw(b"[1]"), "JSON object"),
        (_raw(b'{"parts": {}}'), "must be a list"),
        (_raw(b'{"parts": [{"name": "a", "length": -1}]}'), "must be a list"),
        (_raw(b'{"parts": [{"name": "a", "length": true}]}'), "must be a list"),
        (_raw(b'{"parts": [{"name": "a", "length": 5}]}'), "mid-frame"),
    ],
)
def test_malformed_frames(stream, match):
    with pytest.raises(ProtocolError, match=match):
        read_frame(stream)
