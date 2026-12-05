"""Out-of-line images (G6): hoist_images / inline_images."""

import base64
import hashlib
from copy import deepcopy

from doc_chipper.extraction import ImageOutput
from doc_chipper.images import hoist_images, image_ref, inline_images

PNG = b"\x89PNG\r\n\x1a\nfake-png"
JPEG = b"\xff\xd8\xfffake-jpeg"


def _image_token(data, fmt, content_hash=None):
    return {
        "x": 1,
        "y": 2,
        "width": 3,
        "height": 4,
        "text": "",
        "is_image": True,
        "format": fmt,
        "content_hash": content_hash or hashlib.sha256(data).hexdigest(),
        "base64_data": base64.b64encode(data).decode(),
        "image_type": "embedded",
    }


def _export():
    return {
        "content": "x",
        "pawls_file_content": [
            {
                "page": {"width": 1, "height": 1, "index": 0},
                "tokens": [
                    {"x": 0, "y": 0, "width": 1, "height": 1, "text": "x"},
                    _image_token(PNG, "png"),
                    _image_token(JPEG, "jpeg"),
                ],
            },
            {"page": {"width": 1, "height": 1, "index": 1}, "tokens": [_image_token(PNG, "png")]},
        ],
    }


def test_hoist_moves_bytes_out_and_dedupes():
    original = _export()
    hoisted, images = hoist_images(original)
    png_hash = hashlib.sha256(PNG).hexdigest()
    assert set(images) == {png_hash, hashlib.sha256(JPEG).hexdigest()}
    assert images[png_hash] == ImageOutput(data=PNG, format="png")
    tokens = [t for p in hoisted["pawls_file_content"] for t in p["tokens"] if t.get("is_image")]
    assert all("base64_data" not in t for t in tokens)
    assert tokens[0]["image_path"] == image_ref(png_hash) == f"doc-chipper-image:{png_hash}"
    # The input export is not modified.
    assert original == _export()


def test_round_trip_restores_the_original():
    original = _export()
    hoisted, images = hoist_images(original)
    assert inline_images(hoisted, images) == original
    raw = {h: image.data for h, image in images.items()}
    assert inline_images(hoisted, raw) == original


def test_wrong_hash_is_corrected_so_the_reference_names_the_bytes():
    export = _export()
    export["pawls_file_content"][0]["tokens"][1]["content_hash"] = "stale"
    hoisted, images = hoist_images(export)
    token = hoisted["pawls_file_content"][0]["tokens"][1]
    assert token["content_hash"] == hashlib.sha256(PNG).hexdigest()
    assert token["image_path"] == image_ref(token["content_hash"])


def test_externally_stored_and_undecodable_images_are_left_alone():
    export = _export()
    stored = export["pawls_file_content"][0]["tokens"][1]
    del stored["base64_data"]
    stored["image_path"] = "s3://bucket/a.png"
    export["pawls_file_content"][0]["tokens"][2]["base64_data"] = "!!not base64!!"
    before = deepcopy(export)
    hoisted, images = hoist_images(export)
    assert hoisted["pawls_file_content"][0] == before["pawls_file_content"][0]
    assert list(images) == [hashlib.sha256(PNG).hexdigest()]  # page 2 only


def test_missing_images_keep_their_reference_and_other_shapes_pass():
    hoisted, _ = hoist_images(_export())
    assert inline_images(hoisted, {}) == hoisted
    compact = {"content": "", "pawls_file_content": {"v": 2, "p": []}}
    assert hoist_images(compact) == (compact, {})
