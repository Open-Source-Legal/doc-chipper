"""The extractor as a real process: stdio framing, stdout protection, sockets."""

import os
import pathlib
import subprocess
import sys
import time

import pytest

from doc_chipper.extractor.client import ExtractorClient, ExtractorError
from doc_chipper.extractor.server import MEMORY_FILESYSTEMS, filesystem_type

REPO = pathlib.Path(__file__).resolve().parents[2]


def _env(tmpdir) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("DOC_CHIPPER_")}
    env["PYTHONPATH"] = os.pathsep.join([str(REPO), env.get("PYTHONPATH", "")])
    env["DOC_CHIPPER_TMPDIR"] = str(tmpdir)
    return env


def _spawn(tmp_path, *args) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", "tests.extractor.bootstrap", *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_env(tmp_path),
        cwd=REPO,
    )


def test_printing_component_does_not_corrupt_frames(tmp_path):
    process = _spawn(tmp_path, "--stdio")
    client = ExtractorClient(process.stdout, process.stdin, process=process)
    assert client.hello()["ok"]
    result = client.extract(b"x", "text/plain", options={"parser": "noisy"})
    assert result.export["content"] == "noisy"
    # The next frame still parses, so nothing leaked onto the frame stream.
    assert client.extract(b"y", "text/plain", options={"parser": "echo"}).export["content"] == "y"
    client.shutdown()
    assert client.close() == 0
    stderr = process.stderr.read()
    assert b"print() from a component" in stderr
    assert b"raw bytes on fd 1" in stderr


def test_max_documents_exits_zero(tmp_path):
    process = _spawn(tmp_path, "--max-documents", "1")
    client = ExtractorClient(process.stdout, process.stdin, process=process)
    client.extract(b"x", "text/plain", options={"parser": "echo"})
    assert process.wait(timeout=10) == 0
    client.close()


def test_eof_exits_zero(tmp_path):
    process = _spawn(tmp_path, "--stdio")
    process.stdin.close()
    assert process.wait(timeout=10) == 0


def test_require_tmpfs_refuses_disk_tempdir(tmp_path):
    # The process exits before creating anything, so pointing at the checkout is safe.
    disk = next(
        (p for p in (tmp_path, REPO) if filesystem_type(str(p)) not in MEMORY_FILESYSTEMS),
        None,
    )
    if disk is None:
        pytest.skip("no disk-backed directory available")
    process = _spawn(tmp_path, "--require-tmpfs", "--tmpdir", str(disk))
    assert process.wait(timeout=10) == 2
    assert b"not tmpfs" in process.stderr.read()


def test_spawn_helper_runs_the_real_entry_point(tmp_path):
    with ExtractorClient.spawn(env=_env(tmp_path), stderr=subprocess.DEVNULL) as client:
        with pytest.raises(ExtractorError) as excinfo:
            client.extract(b"x", "application/x-unknown")
        assert excinfo.value.transient is False


def test_unix_socket_serves_sequential_connections(tmp_path):
    sock_path = tmp_path / "x.sock"
    process = subprocess.Popen(
        [sys.executable, "-m", "tests.extractor.bootstrap", "--socket", str(sock_path)],
        stderr=subprocess.PIPE,
        env=_env(tmp_path),
        cwd=REPO,
    )
    try:
        deadline = time.time() + 20
        while not sock_path.exists() and time.time() < deadline:
            time.sleep(0.05)
        assert sock_path.exists()
        assert oct(sock_path.stat().st_mode & 0o777) == "0o600"
        with ExtractorClient.connect(str(sock_path)) as first:
            assert first.extract(b"1", "text/plain", options={"parser": "echo"}).export
        with ExtractorClient.connect(str(sock_path)) as second:
            second.shutdown()
        assert process.wait(timeout=10) == 0
        assert not sock_path.exists()
    finally:
        if process.poll() is None:
            process.kill()


def test_doc_chipper_cli_dispatches_to_extractor():
    result = subprocess.run(
        [sys.executable, "-m", "doc_chipper.cli", "extractor", "--help"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0
    assert "--max-documents" in result.stdout
