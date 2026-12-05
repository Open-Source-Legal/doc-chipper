"""Job worker: claims queued jobs and runs the parsing pipeline.

Run standalone with ``doc-chipper worker`` (scale by adding processes or
containers), or embedded in the API process with ``doc-chipper serve
--with-worker`` for single-container deployments.

Reliability model:
- A claimed job holds a lease that a heartbeat renews. If the worker dies the
  lease lapses and any worker's reaper returns the job to the queue.
- Transient failures (``is_transient`` errors, unexpected exceptions) are
  retried with exponential backoff up to ``max_attempts``; permanent ones fail
  immediately.
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any, Optional

from doc_chipper.core.document import DocumentInput
from doc_chipper.core.exceptions import DocChipperError
from doc_chipper.extraction import Extraction, classify_error
from doc_chipper.options import PipelineOptions
from doc_chipper.pipeline import run_pipeline
from doc_chipper.service import webhooks
from doc_chipper.service.config import ServiceSettings
from doc_chipper.service.models import JobError, JobRecord, JobStatus
from doc_chipper.service.store import (
    BLOB_CONVERTED,
    BLOB_INPUT,
    BLOB_RESULT,
    BLOB_THUMBNAIL,
    JobStore,
    image_blob,
)

logger = logging.getLogger(__name__)

PipelineRunner = Callable[..., Extraction]
_REAPER_INTERVAL_FACTOR = 0.5


def pipeline_options_for(record: JobRecord, settings: ServiceSettings) -> PipelineOptions:
    return PipelineOptions.from_dict(
        record.options.model_dump(),
        default_converter=settings.default_converter,
        default_parsers=settings.default_parsers,
        default_thumbnailers=settings.default_thumbnailers,
        allow_class_paths=False,
    )


class Worker:
    def __init__(
        self,
        store: JobStore,
        settings: ServiceSettings,
        worker_id: Optional[str] = None,
        runner: PipelineRunner = run_pipeline,
    ):
        self.store = store
        self.settings = settings
        self.worker_id = worker_id or f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"
        self.runner = runner
        self._stop = threading.Event()

    # --- loop -------------------------------------------------------------------
    def stop(self) -> None:
        self._stop.set()

    def run_forever(self) -> None:
        """Run ``worker_concurrency`` job threads plus a lease reaper until stopped."""
        threads = [
            threading.Thread(target=self._loop, name=f"doc-chipper-worker-{i}", daemon=True)
            for i in range(self.settings.worker_concurrency)
        ]
        for thread in threads:
            thread.start()
        logger.info("Worker %s started with %d thread(s)", self.worker_id, len(threads))
        reap_every = self.settings.lease_seconds * _REAPER_INTERVAL_FACTOR
        while not self._stop.wait(reap_every):
            for job_id in self.store.requeue_expired():
                logger.warning("Requeued job %s after its lease expired", job_id)
        for thread in threads:
            thread.join(timeout=self.settings.poll_interval_seconds * 2)

    def start_background(self) -> threading.Thread:
        thread = threading.Thread(target=self.run_forever, name="doc-chipper-worker", daemon=True)
        thread.start()
        return thread

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.process_next(self.settings.poll_interval_seconds)
            except Exception:  # pragma: no cover - keep the thread alive
                logger.exception("Worker loop error")
                time.sleep(self.settings.poll_interval_seconds)

    def process_next(self, timeout_seconds: float = 0) -> bool:
        """Claim and process one job. Returns False when the queue was empty."""
        job_id = self.store.claim(self.worker_id, timeout_seconds)
        if job_id is None:
            return False
        try:
            self.process_job(job_id)
        finally:
            self.store.release(job_id)
        return True

    # --- one job -----------------------------------------------------------------
    def process_job(self, job_id: str) -> None:
        record = self.store.get_job(job_id)
        if record is None or record.status.is_terminal:
            return
        # A job requeued after its worker died (lapsed lease) never reached
        # _handle_failure, so enforce the attempt cap here too. Without it a
        # document that crashes workers (e.g. OOM) would loop until its TTL.
        if record.attempts >= self.settings.max_attempts:
            self._fail(
                record,
                JobError(
                    message=(
                        f"Gave up after {record.attempts} attempt(s); the last "
                        "attempt did not finish (worker lost)"
                    ),
                    type="MaxAttemptsExceeded",
                ),
            )
            return
        data = self.store.get_blob(job_id, BLOB_INPUT)
        if data is None:
            self._fail(record, JobError(message="Input document expired", type="Expired"))
            return

        record = self.store.update_job(
            job_id,
            status=JobStatus.RUNNING,
            attempts=record.attempts + 1,
            started_at=time.time(),
            error=None,
        )
        assert record is not None
        self.store.append_event(job_id, "status", JobStatus.RUNNING, {"attempt": record.attempts})

        document = DocumentInput(
            data=data,
            filename=record.filename,
            mime_type=record.mime_type,
            title=record.title,
            document_id=record.document_id or job_id,
        )
        heartbeat_stop = threading.Event()
        heartbeat = threading.Thread(
            target=self._heartbeat, args=(job_id, heartbeat_stop), daemon=True
        )
        heartbeat.start()
        try:
            result = self.runner(
                document,
                pipeline_options_for(record, self.settings),
                progress=lambda stage, detail: self._progress(job_id, stage, detail),
            )
        except Exception as e:
            self._handle_failure(record, e)
        else:
            self._succeed(record, result)
        finally:
            heartbeat_stop.set()

    def _heartbeat(self, job_id: str, stop: threading.Event) -> None:
        interval = max(self.settings.lease_seconds / 3, 1)
        while not stop.wait(interval):
            self.store.renew_lease(job_id, self.worker_id)

    def _progress(self, job_id: str, stage: str, detail: dict[str, Any]) -> None:
        self.store.update_job(job_id, stage=stage)
        self.store.append_event(job_id, "progress", JobStatus.RUNNING, {"stage": stage, **detail})

    def _cancelled(self, job_id: str) -> bool:
        current = self.store.get_job(job_id)
        return current is None or current.status == JobStatus.CANCELLED

    def _succeed(self, record: JobRecord, result: Extraction) -> None:
        job_id = record.job_id
        if self._cancelled(job_id):
            logger.info("Job %s was cancelled while running; discarding result", job_id)
            return
        payload = json.dumps(result.export, separators=(",", ":")).encode("utf-8")
        self.store.put_blob(job_id, BLOB_RESULT, payload)
        if result.thumbnail:
            self.store.put_blob(job_id, BLOB_THUMBNAIL, result.thumbnail[0])
        if result.converted_pdf is not None:
            self.store.put_blob(job_id, BLOB_CONVERTED, result.converted_pdf)
        for content_hash, image in result.images.items():
            self.store.put_blob(job_id, image_blob(content_hash), image.data)
        self.store.delete_blob(job_id, BLOB_INPUT)
        updated = self.store.update_job(
            job_id,
            status=JobStatus.SUCCEEDED,
            finished_at=time.time(),
            stage=None,
            parser=result.parser,
            converted_by=result.converted_by,
            enrichers_applied=result.enrichers_applied,
            warnings=result.warnings,
            timings=result.timings,
            page_count=result.export.get("page_count"),
            result_bytes=len(payload),
            has_thumbnail=result.thumbnail is not None,
            thumbnail_extension=result.thumbnail[1] if result.thumbnail else None,
            has_converted=result.converted_pdf is not None,
            images={h: image.format for h, image in result.images.items()},
            diagnostics=[d.to_dict() for d in result.diagnostics],
            provenance=result.provenance.to_dict() if result.provenance else None,
        )
        self.store.append_event(
            job_id,
            "status",
            JobStatus.SUCCEEDED,
            {"result_bytes": len(payload), "warnings": result.warnings},
        )
        if updated is not None:
            webhooks.deliver(updated, self.settings)

    def _handle_failure(self, record: JobRecord, exc: Exception) -> None:
        transient, code = classify_error(exc)
        error = JobError(message=str(exc), transient=transient, type=type(exc).__name__, code=code)
        diagnostics = [d.to_dict() for d in getattr(exc, "diagnostics", None) or []]
        logger.warning(
            "Job %s attempt %d failed (%s transient=%s): %s",
            record.job_id,
            record.attempts,
            error.type,
            transient,
            exc,
            exc_info=not isinstance(exc, DocChipperError),
        )
        if self._cancelled(record.job_id):
            return
        if transient and record.attempts < self.settings.max_attempts:
            delay = self.settings.retry_backoff_seconds * (2 ** (record.attempts - 1))
            self.store.update_job(
                record.job_id,
                status=JobStatus.QUEUED,
                error=error,
                stage=None,
                diagnostics=diagnostics,
            )
            self.store.append_event(
                record.job_id,
                "status",
                JobStatus.QUEUED,
                {"retry_in_seconds": delay, "error": error.model_dump()},
            )
            self.store.enqueue(record.job_id, delay_seconds=delay)
            return
        self._fail(record, error, diagnostics)

    def _fail(
        self, record: JobRecord, error: JobError, diagnostics: Optional[list[dict]] = None
    ) -> None:
        self.store.delete_blob(record.job_id, BLOB_INPUT)
        updated = self.store.update_job(
            record.job_id,
            status=JobStatus.FAILED,
            error=error,
            finished_at=time.time(),
            stage=None,
            diagnostics=diagnostics or [],
        )
        self.store.append_event(
            record.job_id, "status", JobStatus.FAILED, {"error": error.model_dump()}
        )
        if updated is not None:
            webhooks.deliver(updated, self.settings)
