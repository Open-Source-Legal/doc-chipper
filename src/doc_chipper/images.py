"""Move extracted images out of the export, and back.

Parsers embed image crops inline as ``base64_data`` in PAWLs image tokens,
which already carry ``content_hash`` and ``format``. :func:`hoist_images`
runs as the last export transform, after enrichers, when a caller asks for
``images="separate"``. It replaces each inline image with the reference
``image_path = "doc-chipper-image:<content_hash>"`` and returns the bytes
separately, deduplicated by hash. :func:`inline_images` reverses it.

This leaves parsers, the chunked parser's thread pool and
``pdf_token_extraction`` untouched. The cost is holding the base64 in memory
for the duration of one request.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
from copy import deepcopy
from typing import Any

from doc_chipper.extraction import ImageOutput
from doc_chipper.types.dicts import OpenContractDocExport

logger = logging.getLogger(__name__)

IMAGE_REF_PREFIX = "doc-chipper-image:"


def image_ref(content_hash: str) -> str:
    return f"{IMAGE_REF_PREFIX}{content_hash}"


def _image_tokens(export: OpenContractDocExport):
    pages = export.get("pawls_file_content")
    if not isinstance(pages, list):  # absent, or already compact
        return
    for page in pages:
        if not isinstance(page, dict):
            continue
        for token in page.get("tokens") or []:
            if isinstance(token, dict) and token.get("is_image"):
                yield token


def hoist_images(
    export: OpenContractDocExport,
) -> tuple[OpenContractDocExport, dict[str, ImageOutput]]:
    """Return a copy of ``export`` without inline image data, plus the images.

    Tokens that already reference external storage (``image_path`` without
    ``base64_data``) are left alone. A token whose ``content_hash`` is missing
    or does not match its bytes gets the hash of its actual bytes, so the
    reference always identifies the returned image.
    """
    result: OpenContractDocExport = deepcopy(export)
    images: dict[str, ImageOutput] = {}
    for token in _image_tokens(result):
        encoded = token.get("base64_data")
        if not encoded:
            continue
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            logger.warning("Image token with undecodable base64_data left inline")
            continue
        content_hash = hashlib.sha256(data).hexdigest()
        if token.get("content_hash") not in (None, content_hash):
            logger.warning("Image token content_hash did not match its bytes; corrected")
        token["content_hash"] = content_hash
        images.setdefault(content_hash, ImageOutput(data=data, format=token.get("format", "")))
        del token["base64_data"]
        token["image_path"] = image_ref(content_hash)
    return result, images


def inline_images(export: OpenContractDocExport, images: dict[str, Any]) -> OpenContractDocExport:
    """Reverse :func:`hoist_images`: embed referenced images as base64 again.

    ``images`` maps content hash to :class:`ImageOutput` or raw bytes. Tokens
    whose image is missing keep their reference.
    """
    result: OpenContractDocExport = deepcopy(export)
    for token in _image_tokens(result):
        path = token.get("image_path") or ""
        if not path.startswith(IMAGE_REF_PREFIX):
            continue
        image = images.get(path[len(IMAGE_REF_PREFIX) :])
        if image is None:
            continue
        data = image.data if isinstance(image, ImageOutput) else image
        token["base64_data"] = base64.b64encode(data).decode("ascii")
        del token["image_path"]
    return result
