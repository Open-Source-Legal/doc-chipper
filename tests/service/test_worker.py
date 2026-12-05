"""Worker: success, retries, permanent failures, cancellation, webhooks."""

import time

import pytest

from doc_chipper.core.exceptions import DocumentParsingError
from doc_chipper.pipeline import PipelineResult
from doc_chipper.service import webhooks
from doc_chipper.service.models import JobOptions, JobRecord, JobStatus
from doc_chipper.service.security import hash_access_key
from doc_chipper.service.store import BLOB_INPUT, BLOB_RESULT
from doc_chipper.service.worker import Worker, pipeline_options_for
from tests.service.conftest import make_settings


def _queue_job(store, job_id="job1", data=b"hello", **fields):
    record = JobRecord(
        job_id=job_id,
        access_key_hash=hash_access_key("k"),
        filename="a.txt",
        mime_type="text/plain",
        size_bytes=len(data),
        **fields,
    )
    store.save_job(record)
    store.put_blob(job_id, BLOB_INPUT, data)
    store.enqueue(job_id)
    return record


def _ok_result(document, options, progress):
    progress("parsing", {"parser": "stub"})
    return PipelineResult(export={"content": document.text(), "page_count": 1}, parser="stub")


@pytest.fixture
def delivered(monkeypatch):
    calls = []
    monkeypatch.setattr(webhooks, "deliver", lambda record, settings: calls.append(record))
    return calls


def test_success(store, delivered):
    _queue_job(store, callback_url="https://example.com/hook")
    worker = Worker(store, make_settings(), runner=_ok_result)
    assert worker.process_next(0.1)
    record = store.get_job("job1")
    assert record.status == JobStatus.SUCCEEDED
    assert record.attempts == 1
    assert record.result_bytes and record.finished_at
    assert store.get_blob("job1", BLOB_RESULT) == b'{"content":"hello","page_count":1}'
    assert store.get_blob("job1", BLOB_INPUT) is None  # input dropped after success
    assert [e.type for e in store.get_events("job1")] == ["status", "progress", "status"]
    assert [r.status for r in delivered] == [JobStatus.SUCCEEDED]


def test_empty_queue(store):
    assert Worker(store, make_settings(), runner=_ok_result).process_next(0.05) is False


def test_transient_failure_retries_then_fails(store, delivered):
    _queue_job(store)
    calls = []

    def flaky(document, options, progress):
        calls.append(1)
        raise DocumentParsingError("service down", is_transient=True)

    worker = Worker(store, make_settings(max_attempts=2), runner=flaky)
    worker.process_next(0.1)
    record = store.get_job("job1")
    assert record.status == JobStatus.QUEUED
    assert record.error.transient is True
    worker.process_next(0.5)
    record = store.get_job("job1")
    assert record.status == JobStatus.FAILED
    assert record.attempts == 2
    assert len(calls) == 2
    assert len(delivered) == 1


def test_retry_then_succeed(store, delivered):
    _queue_job(store)
    attempts = []

    def once_flaky(document, options, progress):
        attempts.append(1)
        if len(attempts) == 1:
            raise ConnectionError("blip")
        return _ok_result(document, options, progress)

    worker = Worker(store, make_settings(), runner=once_flaky)
    worker.process_next(0.1)
    worker.process_next(0.5)
    record = store.get_job("job1")
    assert record.status == JobStatus.SUCCEEDED
    assert record.error is None


def test_retry_uses_backoff_delay(store):
    _queue_job(store)

    def flaky(document, options, progress):
        raise DocumentParsingError("down", is_transient=True)

    worker = Worker(store, make_settings(retry_backoff_seconds=0.3), runner=flaky)
    worker.process_next(0.1)
    assert worker.process_next(0.05) is False  # still backing off
    time.sleep(0.35)
    assert worker.process_next(0.5) is True


@pytest.mark.parametrize(
    "exc",
    [DocumentParsingError("corrupt", is_transient=False), ValueError("bad"), TypeError("bad")],
)
def test_permanent_failures_do_not_retry(store, delivered, exc):
    _queue_job(store)

    def broken(document, options, progress):
        raise exc

    Worker(store, make_settings(max_attempts=5), runner=broken).process_next(0.1)
    record = store.get_job("job1")
    assert record.status == JobStatus.FAILED
    assert record.attempts == 1
    assert record.error.type == type(exc).__name__
    assert store.get_blob("job1", BLOB_INPUT) is None


def test_cancel_during_run_discards_result(store, delivered):
    _queue_job(store)

    def cancelled_midway(document, options, progress):
        store.update_job("job1", status=JobStatus.CANCELLED)
        return _ok_result(document, options, progress)

    Worker(store, make_settings(), runner=cancelled_midway).process_next(0.1)
    assert store.get_job("job1").status == JobStatus.CANCELLED
    assert store.get_blob("job1", BLOB_RESULT) is None
    assert delivered == []


def test_expired_input_fails_job(store, delivered):
    _queue_job(store)
    store.delete_blob("job1", BLOB_INPUT)
    Worker(store, make_settings(), runner=_ok_result).process_next(0.1)
    record = store.get_job("job1")
    assert record.status == JobStatus.FAILED
    assert record.error.type == "Expired"


def test_vanished_job_is_skipped(store):
    store.enqueue("ghost")
    assert Worker(store, make_settings(), runner=_ok_result).process_next(0.1) is True


def test_pipeline_options_use_service_routing():
    settings = make_settings(default_converter="gotenberg", default_parsers={"pdf": "warp_ingest"})
    record = JobRecord(
        job_id="j",
        access_key_hash="h",
        filename="a.pdf",
        mime_type="application/pdf",
        size_bytes=1,
        options=JobOptions(enrichers=["pdf_outline"]),
    )
    options = pipeline_options_for(record, settings)
    assert options.converter == "gotenberg"
    assert options.default_parsers == {"pdf": "warp_ingest"}
    assert options.enrichers == ["pdf_outline"]
    assert options.allow_class_paths is False


def test_run_forever_processes_and_stops(store):
    _queue_job(store)
    worker = Worker(
        store,
        make_settings(worker_concurrency=1, lease_seconds=1),
        runner=_ok_result,
    )
    thread = worker.start_background()
    deadline = time.time() + 5
    while store.get_job("job1").status != JobStatus.SUCCEEDED and time.time() < deadline:
        time.sleep(0.02)
    worker.stop()
    thread.join(timeout=3)
    assert store.get_job("job1").status == JobStatus.SUCCEEDED


def test_job_requeued_after_lost_worker_is_capped(store, delivered):
    """A lapsed-lease requeue at the attempt cap fails instead of running again."""
    _queue_job(store, attempts=2)
    ran = []

    def runner(document, options, progress):
        ran.append(1)
        return _ok_result(document, options, progress)

    Worker(store, make_settings(max_attempts=2), runner=runner).process_next(0.1)
    record = store.get_job("job1")
    assert ran == []
    assert record.status == JobStatus.FAILED
    assert record.error.type == "MaxAttemptsExceeded"
    assert store.get_blob("job1", BLOB_INPUT) is None
    assert [r.status for r in delivered] == [JobStatus.FAILED]


def test_job_below_cap_after_lost_worker_runs(store, delivered):
    _queue_job(store, attempts=1)
    Worker(store, make_settings(max_attempts=2), runner=_ok_result).process_next(0.1)
    record = store.get_job("job1")
    assert record.status == JobStatus.SUCCEEDED
    assert record.attempts == 2
