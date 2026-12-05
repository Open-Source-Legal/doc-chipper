import socket
import threading

import pytest

from doc_chipper.extractor.client import ExtractorClient
from doc_chipper.extractor.server import Extractor, ExtractorConfig
from tests.extractor.stubs import register_stubs


@pytest.fixture(autouse=True)
def _stubs(monkeypatch):
    register_stubs(monkeypatch.setattr)


@pytest.fixture
def base_tmpdir(tmp_path):
    path = tmp_path / "extractor-tmp"
    path.mkdir()
    return path


class Running:
    """An Extractor serving one end of a socketpair on a thread."""

    def __init__(self, config: ExtractorConfig, tmpdir: str):
        self.extractor = Extractor(config, tmpdir=tmpdir)
        server_sock, client_sock = socket.socketpair()
        self._server_sock = server_sock
        self._reader = server_sock.makefile("rb")
        self._writer = server_sock.makefile("wb")
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        self.client = ExtractorClient(
            client_sock.makefile("rb"), client_sock.makefile("wb"), sock=client_sock
        )

    def _run(self) -> None:
        try:
            self.extractor.serve(self._reader, self._writer)
        finally:
            self._reader.close()
            self._writer.close()
            self._server_sock.close()

    def finished(self, timeout: float = 5) -> bool:
        self.thread.join(timeout)
        return not self.thread.is_alive()


@pytest.fixture
def run_extractor(base_tmpdir):
    started: list[Running] = []

    def start(**config) -> Running:
        running = Running(ExtractorConfig(**config), str(base_tmpdir))
        started.append(running)
        return running

    yield start
    for running in started:
        running.client.close()
        running.finished()
