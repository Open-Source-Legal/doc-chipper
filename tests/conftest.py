import pytest


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    """Keep ambient DOC_CHIPPER_/service env vars from leaking into component settings."""
    import os

    for key in list(os.environ):
        if key.startswith(
            ("DOC_CHIPPER_", "DOCLING_", "LLAMAPARSE_", "WARP_INGEST_", "DOCXODUS_", "GOTENBERG_")
        ):
            monkeypatch.delenv(key, raising=False)
