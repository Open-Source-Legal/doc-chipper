"""Optional sink for images extracted from PDFs.

By default Doc Chipper embeds extracted image crops inline in their PAWLs image
tokens (``base64_data``), which keeps the service stateless and the export
self-contained. An embedding application that would rather store images in
its own object storage can register an :class:`ImageStore`; tokens then carry
an ``image_path`` reference instead. When no store is registered, or a save
fails, extraction falls back to inline base64.
"""

from __future__ import annotations

from typing import Optional, Protocol, runtime_checkable


@runtime_checkable
class ImageStore(Protocol):
    def save(self, path: str, data: bytes) -> Optional[str]:
        """Persist ``data`` at ``path``; return the stored path or None."""

    def load(self, path: str) -> Optional[bytes]:
        """Return bytes previously saved at ``path``, or None."""


_image_store: Optional[ImageStore] = None


def set_image_store(store: Optional[ImageStore]) -> None:
    """Register (or with None, clear) the process-wide image store."""
    global _image_store
    _image_store = store


def get_image_store() -> Optional[ImageStore]:
    return _image_store
