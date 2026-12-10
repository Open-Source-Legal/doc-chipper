"""Webhook delivery and the Python client (against an in-process app + worker)."""

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from doc_chipper.client import DocChipperClient, DocChipperJobFailed
from doc_chipper.service import webhooks
from doc_chipper.service.app import create_app
from doc_chipper.service.models import JobError, JobRecord, JobStatus
from doc_chipper.service.security import sign_payload
from doc_chipper.service.store import MemoryJobStore
from tests.service.conftest import PARAGRAPH_TEXT_SETTINGS, make_settings


def _finished(callback_url="https://93.184.215.14/hook", **fields):
    return JobRecord(
        job_id="j1",
        access_key_hash="h",
        filename="a.txt",
        mime_type="text/plain",
        size_bytes=1,
        status=JobStatus.FAILED,
        callback_url=callback_url,
        finished_at=time.time(),
        error=JobError(message="boom"),
        **fields,
    )


class _Recorder:
    def __init__(self, status=200, exc=None):
        self.calls = []
        self.status = status
        self.exc = exc

    def __call__(self, url, content, headers, timeout, follow_redirects):
        self.calls.append({"url": url, "content": content, "headers": headers})
        if self.exc:
            raise self.exc
        return httpx.Response(self.status)


def test_webhook_signed_and_carries_no_secrets(monkeypatch):
    recorder = _Recorder()
    monkeypatch.setattr(httpx, "post", recorder)
    settings = make_settings(webhook_secret="s3cret")
    assert webhooks.deliver(_finished(), settings) is True
    call = recorder.calls[0]
    body = json.loads(call["content"])
    assert body == {
        "event": "job.finished",
        "job_id": "j1",
        "status": "failed",
        "document_id": "",
        "finished_at": body["finished_at"],
        "error": {"message": "boom", "transient": False, "type": "Error", "code": None},
    }
    timestamp = call["headers"]["X-Doc-Chipper-Timestamp"]
    assert call["headers"]["X-Doc-Chipper-Signature"] == sign_payload(
        "s3cret", timestamp, call["content"]
    )


def test_webhook_unsigned_without_secret(monkeypatch):
    recorder = _Recorder()
    monkeypatch.setattr(httpx, "post", recorder)
    webhooks.deliver(_finished(), make_settings())
    assert "X-Doc-Chipper-Signature" not in recorder.calls[0]["headers"]


@pytest.mark.parametrize(
    "record, settings",
    [
        (_finished(callback_url=None), make_settings()),
        (_finished(), make_settings(webhooks_enabled=False)),
        (_finished(callback_url="http://127.0.0.1/hook"), make_settings()),
    ],
)
def test_webhook_not_sent(monkeypatch, record, settings):
    recorder = _Recorder()
    monkeypatch.setattr(httpx, "post", recorder)
    assert webhooks.deliver(record, settings) is False
    assert recorder.calls == []


@pytest.mark.parametrize(
    "recorder", [_Recorder(status=500), _Recorder(exc=httpx.ConnectError("down"))]
)
def test_webhook_failures_are_swallowed(monkeypatch, recorder):
    monkeypatch.setattr(httpx, "post", recorder)
    assert webhooks.deliver(_finished(), make_settings()) is False


# Headers that describe the body as the server framed it; httpx reframes the rebuilt one.
_FRAMING_HEADERS = {"content-encoding", "content-length", "transfer-encoding"}


class _TestClientTransport(httpx.BaseTransport):
    """Carry the client's httpx requests through Starlette's test client.

    The test client speaks httpx2 when that package is installed, and its own
    transport then returns httpx2 streams, which an httpx client rejects. This
    forwards each request to the test client and rebuilds the response in httpx.
    """

    def __init__(self, http: TestClient) -> None:
        self._http = http

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        response = self._http.request(
            request.method,
            str(request.url),
            headers=request.headers.multi_items(),
            content=request.read(),
            follow_redirects=False,
        )
        headers = [
            (name, value)
            for name, value in response.headers.multi_items()
            if name.lower() not in _FRAMING_HEADERS
        ]
        return httpx.Response(
            response.status_code, headers=headers, content=response.content, request=request
        )


@pytest.fixture
def live_client():
    store = MemoryJobStore(3600, 30)
    app = create_app(settings=make_settings(worker_concurrency=1), store=store, run_worker=True)
    with TestClient(app) as http:
        client = DocChipperClient("http://testserver", transport=_TestClientTransport(http))
        yield client
        client.close()


def test_client_submit_wait_events_and_cancel(live_client, tmp_path):
    path = tmp_path / "contract.txt"
    path.write_bytes(b"Alpha.\n\nBeta.")
    job = live_client.submit(path, settings=PARAGRAPH_TEXT_SETTINGS, thumbnail=True)
    export = live_client.wait(job, timeout=10, poll_interval=0.05)
    assert export["content"] == "Alpha.\n\nBeta."
    assert live_client.status(job)["status"] == "succeeded"
    assert live_client.thumbnail(job).startswith(b"\x89PNG")
    events = list(live_client.events(job))
    assert events[-1]["status"] == "succeeded"
    assert live_client.cancel(job)["status"] == "deleted"


def test_client_raises_on_failed_job(live_client):
    job = live_client.submit(b"\x00\x01", filename="blob.bin")
    with pytest.raises(DocChipperJobFailed) as excinfo:
        live_client.wait(job, timeout=10, poll_interval=0.05)
    assert excinfo.value.status["error"]["transient"] is False


def test_client_components(live_client):
    assert "parsers" in live_client.components()


def test_client_output_shape_options_and_artifact_endpoints(live_client):
    job = live_client.submit(
        b"Alpha.\n\nBeta.",
        filename="a.txt",
        settings=PARAGRAPH_TEXT_SETTINGS,
        images="separate",
        compact_pawls=True,
        token_offsets=True,
    )
    live_client.wait(job, timeout=10, poll_interval=0.05)
    options = live_client.status(job)["options"]
    assert (options["images"], options["compact_pawls"], options["token_offsets"]) == (
        "separate",
        True,
        True,
    )
    for fetch in (lambda: live_client.converted(job), lambda: live_client.image(job, "nope")):
        with pytest.raises(httpx.HTTPStatusError) as excinfo:
            fetch()
        assert excinfo.value.response.status_code == 404
