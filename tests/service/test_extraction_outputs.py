"""Service opt-ins built on the Extraction contract: converted PDF, out-of-line
images, diagnostics, provenance and coded errors."""

import pytest

from doc_chipper.core.exceptions import DocumentParsingError
from doc_chipper.extraction import Diagnostic, Extraction, ImageOutput, Provenance
from doc_chipper.service.models import JobOptions, JobRecord, JobStatus
from doc_chipper.service.store import BLOB_CONVERTED, image_blob
from doc_chipper.service.worker import Worker, pipeline_options_for
from tests.service.conftest import make_settings
from tests.service.test_api import _key, _submit
from tests.service.test_worker import _queue_job

PDF = b"%PDF-1.7 converted"
IMAGE = b"\x89PNG-bytes"
PROVENANCE = Provenance(
    doc_chipper_version="0.1.0",
    components={"parser": "stub=x:Stub"},
    service_images={"stub": "sha256:abc"},
    settings_hash="f" * 64,
)


def _rich_result(document, options, progress):
    return Extraction(
        export={"content": document.text(), "page_count": 1},
        parser="stub",
        converted_by="gotenberg",
        converted_pdf=PDF,
        images={"h1": ImageOutput(data=IMAGE, format="png")},
        diagnostics=[Diagnostic("ocr_low_confidence", "meh", page=0, component="stub")],
        provenance=PROVENANCE,
    )


def _encrypted(document, options, progress):
    raise DocumentParsingError(
        "encrypted",
        is_transient=False,
        code="encrypted",
        diagnostics=[Diagnostic("encrypted", "needs a password", component="stub")],
    )


def test_worker_stores_converted_pdf_images_diagnostics_and_provenance(store):
    _queue_job(store)
    Worker(store, make_settings(), runner=_rich_result).process_next(0.1)
    record = store.get_job("job1")
    assert record.status == JobStatus.SUCCEEDED
    assert record.has_converted is True
    assert store.get_blob("job1", BLOB_CONVERTED) == PDF
    assert record.images == {"h1": "png"}
    assert store.get_blob("job1", image_blob("h1")) == IMAGE
    assert record.diagnostics == [
        {"code": "ocr_low_confidence", "detail": "meh", "page": 0, "component": "stub"}
    ]
    assert record.provenance == PROVENANCE.to_dict()

    store.delete_job("job1")
    assert store.get_blob("job1", image_blob("h1")) is None
    assert store.get_blob("job1", BLOB_CONVERTED) is None


def test_failure_keeps_code_and_diagnostics(store):
    _queue_job(store)
    Worker(store, make_settings(), runner=_encrypted).process_next(0.1)
    record = store.get_job("job1")
    assert record.status == JobStatus.FAILED
    assert record.error.code == "encrypted"
    assert record.error.transient is False
    assert record.diagnostics == [
        {"code": "encrypted", "detail": "needs a password", "page": None, "component": "stub"}
    ]


def test_api_serves_converted_pdf_and_images(api):
    client, store, _ = api
    body = _submit(client).json()
    Worker(store, make_settings(), runner=_rich_result).process_next(0.1)
    job = f"/v1/jobs/{body['job_id']}"

    status = client.get(job, headers=_key(body)).json()
    assert status["links"]["converted"] == f"{job}/converted"
    assert status["images"] == {"h1": "png"}
    assert status["provenance"]["settings_hash"] == "f" * 64

    converted = client.get(f"{job}/converted", headers=_key(body))
    assert converted.status_code == 200
    assert converted.headers["content-type"] == "application/pdf"
    assert converted.content == PDF

    image = client.get(f"{job}/images/h1", headers=_key(body))
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/png"
    assert image.content == IMAGE

    assert client.get(f"{job}/images/nope", headers=_key(body)).status_code == 404
    # A wrong key is the uniform 404.
    assert client.get(f"{job}/converted", headers={"X-Access-Key": "x"}).status_code == 404


def test_converted_is_404_without_a_converter_and_409_before_success(api):
    client, store, worker = api
    body = _submit(client).json()
    job = f"/v1/jobs/{body['job_id']}"
    assert client.get(f"{job}/converted", headers=_key(body)).status_code == 409
    worker.process_next(0.1)  # real pipeline, text parser: no conversion
    assert client.get(f"{job}/converted", headers=_key(body)).status_code == 404


def test_output_shape_options_reach_the_pipeline():
    record = JobRecord(
        job_id="j",
        access_key_hash="h",
        filename="a.pdf",
        mime_type="application/pdf",
        size_bytes=1,
        options=JobOptions(images="separate", compact_pawls=True, token_offsets=True),
    )
    options = pipeline_options_for(record, make_settings())
    assert (options.images, options.compact_pawls, options.token_offsets) == (
        "separate",
        True,
        True,
    )
    default = pipeline_options_for(
        record.model_copy(update={"options": JobOptions()}), make_settings()
    )
    assert (default.images, default.compact_pawls, default.token_offsets) == (
        "inline",
        False,
        False,
    )


@pytest.mark.parametrize(
    "options",
    [
        {"images": "sideways"},
        {"settings": {"docling": {"service_image_digest": "sha256:spoofed"}}},
    ],
)
def test_submit_rejects_bad_output_options_and_deployment_settings(api, options):
    client, _, _ = api
    assert _submit(client, options=options).status_code == 422


def test_separate_images_end_to_end_via_real_pipeline(api):
    """The real worker with a text document: opting in is harmless without PAWLs."""
    client, _, worker = api
    from tests.service.conftest import PARAGRAPH_TEXT_SETTINGS

    options = {"settings": PARAGRAPH_TEXT_SETTINGS, "images": "separate", "token_offsets": True}
    body = _submit(client, options=options).json()
    worker.process_next(0.1)
    status = client.get(f"/v1/jobs/{body['job_id']}", headers=_key(body)).json()
    assert status["status"] == "succeeded"
    assert status["images"] == {}
    assert status["provenance"]["components"]["parser"].startswith("text=")
