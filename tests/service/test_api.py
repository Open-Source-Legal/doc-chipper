"""HTTP API: submit → access key → poll / subscribe, and the security edges."""

import json

import pytest
from fastapi.testclient import TestClient

from doc_chipper.service.app import create_app
from tests.helpers import SAMPLE_TXT_FILE_ONE_PATH, requires_spacy_model
from tests.service.conftest import PARAGRAPH_TEXT_SETTINGS, make_settings

SMALL_MODEL = "en_core_web_sm"
TEXT = b"First paragraph of the agreement.\n\nSecond paragraph with terms."


def _submit(
    client, data=TEXT, filename="contract.txt", options=None, content_type="text/plain", **form
):
    opts = {"settings": PARAGRAPH_TEXT_SETTINGS} if options is None else options
    return client.post(
        "/v1/jobs",
        files={"file": (filename, data, content_type)},
        data={"options": json.dumps(opts), **form},
    )


def _key(body):
    return {"X-Access-Key": body["access_key"]}


def test_submit_returns_job_id_and_access_key(api):
    client, store, _ = api
    response = _submit(client)
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "queued"
    assert len(body["job_id"]) == 32
    assert body["access_key"]
    assert body["links"]["events"] == f"/v1/jobs/{body['job_id']}/events"
    # Only the hash is stored.
    record = store.get_job(body["job_id"])
    assert body["access_key"] not in record.model_dump_json()


def test_poll_then_fetch_result(api):
    client, _, worker = api
    body = _submit(client, title="Agreement", document_id="ext-42").json()
    job_url = f"/v1/jobs/{body['job_id']}"

    queued = client.get(job_url, headers=_key(body)).json()
    assert queued["status"] == "queued"
    assert "access_key_hash" not in queued
    assert client.get(f"{job_url}/result", headers=_key(body)).status_code == 409

    assert worker.process_next(timeout_seconds=1)

    done = client.get(job_url, headers=_key(body)).json()
    assert done["status"] == "succeeded"
    assert done["parser"] == "text"
    assert done["page_count"] == 1
    export = client.get(f"{job_url}/result", headers=_key(body)).json()
    assert export["content"] == TEXT.decode()
    assert export["title"] == "Agreement"
    assert [a["annotationLabel"] for a in export["labelled_text"]] == ["PARAGRAPH", "PARAGRAPH"]


def test_access_key_via_query_param(api):
    client, _, _ = api
    body = _submit(client).json()
    response = client.get(f"/v1/jobs/{body['job_id']}?access_key={body['access_key']}")
    assert response.status_code == 200


def test_wrong_key_and_unknown_job_are_indistinguishable(api):
    client, _, _ = api
    body = _submit(client).json()
    wrong = client.get(f"/v1/jobs/{body['job_id']}", headers={"X-Access-Key": "nope"})
    missing_key = client.get(f"/v1/jobs/{body['job_id']}")
    unknown = client.get("/v1/jobs/" + "0" * 32, headers=_key(body))
    assert wrong.status_code == missing_key.status_code == unknown.status_code == 404
    assert wrong.json() == missing_key.json() == unknown.json()
    for path in ("result", "thumbnail", "events"):
        assert client.get(f"/v1/jobs/{body['job_id']}/{path}").status_code == 404
    assert client.delete(f"/v1/jobs/{body['job_id']}").status_code == 404


def test_one_jobs_key_does_not_open_another(api):
    client, _, _ = api
    first = _submit(client).json()
    second = _submit(client).json()
    response = client.get(f"/v1/jobs/{second['job_id']}", headers=_key(first))
    assert response.status_code == 404


def test_sse_stream_replays_and_ends_on_terminal_status(api):
    client, _, worker = api
    body = _submit(client).json()
    worker.process_next(timeout_seconds=1)
    with client.stream("GET", f"/v1/jobs/{body['job_id']}/events", headers=_key(body)) as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        text = "".join(response.iter_text())
    events = [
        json.loads(line[len("data: ") :]) for line in text.splitlines() if line.startswith("data: ")
    ]
    statuses = [e["status"] for e in events if e["type"] == "status"]
    assert statuses == ["queued", "running", "succeeded"]
    assert any(e["type"] == "progress" and e["data"]["stage"] == "parsing" for e in events)
    assert "id: 1\n" in text


def test_sse_resume_with_last_event_id(api):
    client, _, worker = api
    body = _submit(client).json()
    worker.process_next(timeout_seconds=1)
    headers = {**_key(body), "Last-Event-ID": "2"}
    with client.stream("GET", f"/v1/jobs/{body['job_id']}/events", headers=headers) as response:
        text = "".join(response.iter_text())
    ids = [int(line[4:]) for line in text.splitlines() if line.startswith("id: ")]
    assert ids and min(ids) == 3


def test_api_key_required_when_configured(store):
    app = create_app(settings=make_settings(api_keys=["secret-1"]), store=store)
    with TestClient(app) as client:
        assert _submit(client).status_code == 401
        ok = client.post(
            "/v1/jobs",
            files={"file": ("a.txt", TEXT, "text/plain")},
            headers={"Authorization": "Bearer secret-1"},
        )
        assert ok.status_code == 202
        # Reading a job needs its access key, not the API key.
        job = ok.json()
        assert client.get(f"/v1/jobs/{job['job_id']}", headers=_key(job)).status_code == 200


def test_upload_limits(store):
    app = create_app(settings=make_settings(max_upload_bytes=10), store=store)
    with TestClient(app) as client:
        assert _submit(client, data=b"x" * 11).status_code == 413
        assert _submit(client, data=b"").status_code == 400


@pytest.mark.parametrize(
    "options, status",
    [
        ({"parser": "nope"}, 422),
        ({"enrichers": ["nope"]}, 422),
        ({"parser": "doc_chipper.parsers.oc_text_parser.TxtParser"}, 422),
        ({"settings": {"docling": {"service_url": "http://169.254.169.254"}}}, 422),
        ({"settings": {"llamaparse": {"api_key": "x"}}}, 422),
        ({"thumbnail": "yes please"}, 422),
    ],
)
def test_bad_options_rejected(api, options, status):
    client, _, _ = api
    assert _submit(client, options=options).status_code == status


def test_malformed_options_json(api):
    client, _, _ = api
    response = client.post(
        "/v1/jobs", files={"file": ("a.txt", TEXT, "text/plain")}, data={"options": "{not json"}
    )
    assert response.status_code == 422


def test_allowed_parsers(store):
    app = create_app(settings=make_settings(allowed_parsers=["text"]), store=store)
    with TestClient(app) as client:
        assert _submit(client, options={"parser": "markdown"}).status_code == 403
        assert _submit(client, options={"parser": "text"}).status_code == 202


def test_private_callback_url_rejected(api):
    client, _, _ = api
    response = _submit(client, callback_url="http://127.0.0.1:9/hook")
    assert response.status_code == 400
    assert "non-public" in response.json()["detail"]


def test_thumbnail(api):
    client, _, worker = api
    body = _submit(client, options={"thumbnail": True, "settings": PARAGRAPH_TEXT_SETTINGS}).json()
    worker.process_next(timeout_seconds=1)
    status = client.get(f"/v1/jobs/{body['job_id']}", headers=_key(body)).json()
    assert status["has_thumbnail"] is True
    image = client.get(f"/v1/jobs/{body['job_id']}/thumbnail", headers=_key(body))
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/png"
    assert image.content.startswith(b"\x89PNG")


def test_no_thumbnail_requested(api):
    client, _, worker = api
    body = _submit(client).json()
    worker.process_next(timeout_seconds=1)
    assert client.get(f"/v1/jobs/{body['job_id']}/thumbnail", headers=_key(body)).status_code == 404


def test_failed_job_reports_error(api):
    client, _, worker = api
    body = _submit(
        client,
        filename="data.bin",
        data=b"\x00\x01",
        options={},
        content_type="application/octet-stream",
    ).json()
    worker.process_next(timeout_seconds=1)
    status = client.get(f"/v1/jobs/{body['job_id']}", headers=_key(body)).json()
    assert status["status"] == "failed"
    assert status["error"]["transient"] is False
    result = client.get(f"/v1/jobs/{body['job_id']}/result", headers=_key(body))
    assert result.status_code == 409
    assert result.json()["error"]["type"] == "DocumentParsingError"


def test_cancel_queued_job_then_delete(api):
    client, store, worker = api
    body = _submit(client).json()
    url = f"/v1/jobs/{body['job_id']}"
    assert client.delete(url, headers=_key(body)).json()["status"] == "cancelled"
    worker.process_next(timeout_seconds=1)  # the worker skips cancelled jobs
    assert client.get(url, headers=_key(body)).json()["status"] == "cancelled"
    assert client.delete(url, headers=_key(body)).json()["status"] == "deleted"
    assert client.get(url, headers=_key(body)).status_code == 404


@requires_spacy_model(SMALL_MODEL)
def test_real_contract_text_sentence_chunked(api):
    client, _, worker = api
    options = {"settings": {"text": {"chunkers": [{"name": "sentence", "model": SMALL_MODEL}]}}}
    body = _submit(client, data=SAMPLE_TXT_FILE_ONE_PATH.read_bytes(), options=options).json()
    worker.process_next(timeout_seconds=1)
    export = client.get(f"/v1/jobs/{body['job_id']}/result", headers=_key(body)).json()
    assert len(export["labelled_text"]) > 10


def test_components_and_health(api):
    client, _, _ = api
    catalog = client.get("/v1/components").json()
    assert {c["name"] for c in catalog["parsers"]} >= {"docling", "text", "markdown"}
    assert catalog["defaults"]["parsers"]["pdf"] == "docling"
    assert client.get("/healthz").json()["status"] == "ok"
    assert client.get("/readyz").status_code == 200


def test_mime_type_from_extension_beats_generic_content_type(api):
    client, store, _ = api
    response = client.post(
        "/v1/jobs",
        files={"file": ("notes.md", b"# Title", "application/octet-stream")},
    )
    record = store.get_job(response.json()["job_id"])
    assert record.mime_type == "text/markdown"
