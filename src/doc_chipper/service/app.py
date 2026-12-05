"""HTTP API.

Submit a document, get back a job id and a one-time access key, then poll or
subscribe::

    POST   /v1/jobs                      multipart: file, options (JSON), callback_url, title, document_id
    GET    /v1/jobs/{id}                 status + metadata
    GET    /v1/jobs/{id}/result          OpenContractDocExport JSON (when succeeded)
    GET    /v1/jobs/{id}/thumbnail       thumbnail image (when requested + succeeded)
    GET    /v1/jobs/{id}/converted       the converter's PDF output (when a converter ran)
    GET    /v1/jobs/{id}/images/{hash}   an out-of-line image (options.images = "separate")
    GET    /v1/jobs/{id}/events          Server-Sent Events stream (resumable via Last-Event-ID)
    DELETE /v1/jobs/{id}                 cancel / delete
    GET    /v1/components                registered parsers, converters, enrichers, thumbnailers
    GET    /healthz  /readyz

Job endpoints take the access key as ``X-Access-Key`` or, for browser
``EventSource`` clients that cannot set headers, ``?access_key=``. An unknown
job and a wrong key produce the same 404.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import ValidationError

import doc_chipper
from doc_chipper.core.document import guess_mime_type
from doc_chipper.core.exceptions import ComponentNotFoundError
from doc_chipper.options import PipelineOptions
from doc_chipper.policy import component_kinds
from doc_chipper.registry import component_catalog
from doc_chipper.service.config import ServiceSettings, get_settings
from doc_chipper.service.models import JobOptions, JobRecord, JobStatus, SubmitResponse
from doc_chipper.service.security import (
    JobSettingsRejected,
    UnsafeCallbackURL,
    access_key_matches,
    api_key_valid,
    check_callback_url,
    check_job_settings,
    hash_access_key,
    new_access_key,
    new_job_id,
)
from doc_chipper.service.store import (
    BLOB_CONVERTED,
    BLOB_INPUT,
    BLOB_RESULT,
    BLOB_THUMBNAIL,
    JobStore,
    build_store,
    image_blob,
)
from doc_chipper.service.worker import Worker

logger = logging.getLogger(__name__)

UPLOAD_READ_CHUNK_BYTES = 1024 * 1024
_NOT_FOUND = "Job not found"
_THUMBNAIL_MEDIA_TYPES = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg"}


def create_app(
    settings: Optional[ServiceSettings] = None,
    store: Optional[JobStore] = None,
    run_worker: bool = False,
) -> FastAPI:
    """Build the API.

    Args:
        settings: Service settings (default: from environment).
        store: Job store (default: built from ``settings.redis_url``).
        run_worker: Also run a worker inside this process. Required with the
            in-memory backend, whose queue no other process can see.
    """
    settings = settings or get_settings()
    store = store or build_store(settings)
    if settings.uses_memory_backend and not run_worker:
        logger.warning(
            "In-memory job store without an embedded worker: jobs will never run. "
            "Use --with-worker or set DOC_CHIPPER_REDIS_URL."
        )
    if not settings.api_keys:
        logger.warning(
            "DOC_CHIPPER_API_KEYS is empty: anyone who can reach the API may submit jobs"
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        worker: Optional[Worker] = None
        if run_worker:
            worker = Worker(store, settings)
            worker.start_background()
        app.state.worker = worker
        try:
            yield
        finally:
            if worker is not None:
                worker.stop()

    app = FastAPI(
        title="Doc Chipper",
        version=doc_chipper.__version__,
        description="Stateless document parsing service.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.store = store

    # --- dependencies -------------------------------------------------------------
    def require_api_key(
        authorization: Optional[str] = Header(default=None),
        x_api_key: Optional[str] = Header(default=None),
    ) -> None:
        presented = x_api_key
        if authorization and authorization.lower().startswith("bearer "):
            presented = authorization[len("bearer ") :].strip()
        if not api_key_valid(presented, settings.api_keys):
            raise HTTPException(status_code=401, detail="Invalid or missing API key")

    def authorized_job(
        job_id: str,
        x_access_key: Optional[str] = Header(default=None),
        access_key: Optional[str] = Query(default=None),
    ) -> JobRecord:
        record = store.get_job(job_id)
        # Hash the presented key even for unknown jobs so response timing does
        # not distinguish "no such job" from "wrong key".
        stored_hash = record.access_key_hash if record else hash_access_key(job_id)
        if not access_key_matches(x_access_key or access_key, stored_hash) or record is None:
            raise HTTPException(status_code=404, detail=_NOT_FOUND)
        return record

    def links_for(job_id: str) -> dict[str, str]:
        base = f"/v1/jobs/{job_id}"
        return {
            "self": base,
            "result": f"{base}/result",
            "thumbnail": f"{base}/thumbnail",
            "converted": f"{base}/converted",
            "events": f"{base}/events",
        }

    # --- routes ---------------------------------------------------------------------
    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": doc_chipper.__version__}

    @app.get("/readyz")
    def readyz() -> JSONResponse:
        ok = store.ping()
        return JSONResponse(
            {"status": "ok" if ok else "unavailable"}, status_code=200 if ok else 503
        )

    @app.get("/v1/components")
    def components() -> dict[str, Any]:
        catalog: dict[str, Any] = component_catalog()
        catalog["defaults"] = {
            "parsers": settings.default_parsers,
            "thumbnailers": settings.default_thumbnailers,
            "converter": settings.default_converter,
        }
        return catalog

    @app.post(
        "/v1/jobs",
        status_code=202,
        response_model=SubmitResponse,
        dependencies=[Depends(require_api_key)],
    )
    async def submit_job(
        file: UploadFile = File(...),
        options: Optional[str] = Form(default=None),
        callback_url: Optional[str] = Form(default=None),
        title: str = Form(default=""),
        document_id: str = Form(default=""),
    ) -> SubmitResponse:
        job_options = _parse_options(options)
        _validate_components(job_options, settings)
        if callback_url:
            if not settings.webhooks_enabled:
                raise HTTPException(status_code=400, detail="Webhooks are disabled on this service")
            try:
                await run_in_threadpool(
                    check_callback_url, callback_url, settings.webhook_allow_private_hosts
                )
            except UnsafeCallbackURL as e:
                raise HTTPException(status_code=400, detail=str(e)) from e

        data = await _read_upload(file, settings.max_upload_bytes)
        filename = file.filename or "document"
        mime_type = _upload_mime_type(file.content_type, filename)

        job_id = new_job_id()
        access_key = new_access_key()
        now = time.time()
        record = JobRecord(
            job_id=job_id,
            access_key_hash=hash_access_key(access_key),
            filename=filename,
            mime_type=mime_type,
            size_bytes=len(data),
            title=title,
            document_id=document_id,
            options=job_options,
            callback_url=callback_url,
            created_at=now,
            updated_at=now,
            expires_at=now + settings.job_ttl_seconds,
        )

        def persist() -> None:
            store.put_blob(job_id, BLOB_INPUT, data)
            store.save_job(record)
            store.append_event(job_id, "status", JobStatus.QUEUED)
            store.enqueue(job_id)

        await run_in_threadpool(persist)
        return SubmitResponse(
            job_id=job_id,
            access_key=access_key,
            status=JobStatus.QUEUED,
            expires_at=record.expires_at,
            links=links_for(job_id),
        )

    @app.get("/v1/jobs/{job_id}")
    def get_job(record: JobRecord = Depends(authorized_job)) -> dict[str, Any]:
        view = record.public_view()
        view["links"] = links_for(record.job_id)
        return view

    @app.get("/v1/jobs/{job_id}/result")
    def get_result(record: JobRecord = Depends(authorized_job)) -> Response:
        if record.status != JobStatus.SUCCEEDED:
            return _not_ready(record)
        payload = store.get_blob(record.job_id, BLOB_RESULT)
        if payload is None:
            raise HTTPException(status_code=410, detail="Result expired")
        return Response(content=payload, media_type="application/json")

    @app.get("/v1/jobs/{job_id}/thumbnail")
    def get_thumbnail(record: JobRecord = Depends(authorized_job)) -> Response:
        if record.status != JobStatus.SUCCEEDED:
            return _not_ready(record)
        if not record.has_thumbnail:
            raise HTTPException(status_code=404, detail="No thumbnail for this job")
        image = store.get_blob(record.job_id, BLOB_THUMBNAIL)
        if image is None:
            raise HTTPException(status_code=410, detail="Thumbnail expired")
        media_type = _THUMBNAIL_MEDIA_TYPES.get(
            (record.thumbnail_extension or "").lower(), "application/octet-stream"
        )
        return Response(content=image, media_type=media_type)

    @app.get("/v1/jobs/{job_id}/converted")
    def get_converted(record: JobRecord = Depends(authorized_job)) -> Response:
        if record.status != JobStatus.SUCCEEDED:
            return _not_ready(record)
        if not record.has_converted:
            raise HTTPException(status_code=404, detail="No converted PDF for this job")
        pdf = store.get_blob(record.job_id, BLOB_CONVERTED)
        if pdf is None:
            raise HTTPException(status_code=410, detail="Converted PDF expired")
        return Response(content=pdf, media_type="application/pdf")

    @app.get("/v1/jobs/{job_id}/images/{content_hash}")
    def get_image(content_hash: str, record: JobRecord = Depends(authorized_job)) -> Response:
        if record.status != JobStatus.SUCCEEDED:
            return _not_ready(record)
        image_format = record.images.get(content_hash)
        if image_format is None:
            raise HTTPException(status_code=404, detail="No such image for this job")
        image = store.get_blob(record.job_id, image_blob(content_hash))
        if image is None:
            raise HTTPException(status_code=410, detail="Image expired")
        media_type = _THUMBNAIL_MEDIA_TYPES.get(image_format.lower(), "application/octet-stream")
        return Response(content=image, media_type=media_type)

    @app.get("/v1/jobs/{job_id}/events")
    async def stream_events(
        request: Request,
        record: JobRecord = Depends(authorized_job),
        last_event_id: Optional[str] = Header(default=None),
        after: int = Query(default=0, ge=0),
    ) -> StreamingResponse:
        start_after = int(last_event_id) if last_event_id and last_event_id.isdigit() else after
        return StreamingResponse(
            _event_stream(request, store, settings, record.job_id, start_after),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.delete("/v1/jobs/{job_id}")
    def delete_job(record: JobRecord = Depends(authorized_job)) -> dict[str, Any]:
        if not record.status.is_terminal:
            store.update_job(record.job_id, status=JobStatus.CANCELLED, finished_at=time.time())
            store.append_event(record.job_id, "status", JobStatus.CANCELLED)
            store.delete_blob(record.job_id, BLOB_INPUT)
            return {"job_id": record.job_id, "status": JobStatus.CANCELLED.value}
        store.delete_job(record.job_id)
        return {"job_id": record.job_id, "status": "deleted"}

    return app


def _parse_options(raw: Optional[str]) -> JobOptions:
    if not raw:
        return JobOptions()
    try:
        return JobOptions.model_validate_json(raw)
    except ValidationError as e:
        raise HTTPException(status_code=422, detail=json.loads(e.json())) from e


def _validate_components(options: JobOptions, settings: ServiceSettings) -> None:
    """Resolve every named component now so bad requests fail at submit time."""
    requested = PipelineOptions.from_dict(
        options.model_dump(),
        default_parsers=settings.default_parsers,
        default_thumbnailers=settings.default_thumbnailers,
        allow_class_paths=False,
    )
    try:
        kinds = component_kinds(requested, default_converter=settings.default_converter)
    except ComponentNotFoundError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if (
        options.parser
        and settings.allowed_parsers
        and options.parser not in settings.allowed_parsers
    ):
        raise HTTPException(status_code=403, detail=f"Parser '{options.parser}' is not allowed")
    if settings.allowed_enrichers:
        blocked = [e for e in options.enrichers if e not in settings.allowed_enrichers]
        if blocked:
            raise HTTPException(status_code=403, detail=f"Enrichers not allowed: {blocked}")
    try:
        check_job_settings(options.settings, settings.job_settings_policy, kinds)
    except (JobSettingsRejected, ComponentNotFoundError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


async def _read_upload(file: UploadFile, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(UPLOAD_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HTTPException(status_code=413, detail=f"Upload exceeds {limit} bytes")
        chunks.append(chunk)
    if total == 0:
        raise HTTPException(status_code=400, detail="Empty upload")
    return b"".join(chunks)


def _upload_mime_type(content_type: Optional[str], filename: str) -> str:
    """Prefer the extension-derived type; generic client types carry no signal."""
    guessed = guess_mime_type(filename)
    if (
        content_type
        and content_type not in ("application/octet-stream", "")
        and guessed == "application/octet-stream"
    ):
        return content_type.split(";")[0].strip()
    return guessed


def _not_ready(record: JobRecord) -> JSONResponse:
    body: dict[str, Any] = {"job_id": record.job_id, "status": record.status.value}
    if record.error:
        body["error"] = record.error.model_dump()
    return JSONResponse(body, status_code=409)


async def _event_stream(
    request: Request, store: JobStore, settings: ServiceSettings, job_id: str, after: int
) -> AsyncIterator[bytes]:
    last_id = after
    idle_since = time.monotonic()
    while True:
        if await request.is_disconnected():
            return
        events = await run_in_threadpool(store.get_events, job_id, last_id)
        for event in events:
            last_id = event.id
            yield (
                f"id: {event.id}\nevent: {event.type}\ndata: {event.model_dump_json()}\n\n"
            ).encode()
            if event.type == "status" and event.status.is_terminal:
                return
        if events:
            idle_since = time.monotonic()
        else:
            if await run_in_threadpool(store.get_job, job_id) is None:
                yield b"event: expired\ndata: {}\n\n"
                return
            if time.monotonic() - idle_since >= settings.sse_keepalive_seconds:
                yield b": keepalive\n\n"
                idle_since = time.monotonic()
        await asyncio.sleep(settings.sse_poll_interval_seconds)
