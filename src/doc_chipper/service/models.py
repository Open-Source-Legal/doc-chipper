"""Job records and API schemas."""

from __future__ import annotations

import time
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED)


class JobOptions(BaseModel):
    """What the client asked for. Mirrors :class:`doc_chipper.pipeline.PipelineOptions`."""

    parser: Optional[str] = None
    converter: Optional[str] = None
    enrichers: list[str] = Field(default_factory=list)
    thumbnail: bool = False
    thumbnailer: Optional[str] = None
    settings: dict[str, dict[str, Any]] = Field(default_factory=dict)
    parser_kwargs: dict[str, Any] = Field(default_factory=dict)
    # Output shape. The defaults keep the classic export: images inline as
    # base64, full PAWLs, no token offsets.
    images: Literal["inline", "separate"] = "inline"
    compact_pawls: bool = False
    token_offsets: bool = False


class JobError(BaseModel):
    message: str
    transient: bool = False
    type: str = "Error"
    # Diagnostic code (e.g. "encrypted", "corrupt", "unsupported") when known.
    code: Optional[str] = None


class JobRecord(BaseModel):
    """Everything the service stores about a job (never the raw access key)."""

    job_id: str
    access_key_hash: str
    status: JobStatus = JobStatus.QUEUED
    filename: str
    mime_type: str
    size_bytes: int
    title: str = ""
    document_id: str = ""
    options: JobOptions = Field(default_factory=JobOptions)
    callback_url: Optional[str] = None
    attempts: int = 0
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    expires_at: Optional[float] = None
    stage: Optional[str] = None
    error: Optional[JobError] = None
    # Filled on success.
    parser: Optional[str] = None
    converted_by: Optional[str] = None
    enrichers_applied: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    timings: dict[str, float] = Field(default_factory=dict)
    page_count: Optional[int] = None
    result_bytes: Optional[int] = None
    has_thumbnail: bool = False
    thumbnail_extension: Optional[str] = None
    # The converter's PDF output, stored when a converter ran.
    has_converted: bool = False
    # Out-of-line images (``images: "separate"``): content hash -> format.
    images: dict[str, str] = Field(default_factory=dict)
    # Coded observations (doc_chipper.extraction.Diagnostic.to_dict()), also
    # kept for failed jobs.
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)
    provenance: Optional[dict[str, Any]] = None

    def public_view(self) -> dict[str, Any]:
        """Client-facing representation (drops the key hash)."""
        return self.model_dump(mode="json", exclude={"access_key_hash"})


class JobEvent(BaseModel):
    """One entry in a job's event log, streamed over SSE."""

    id: int
    type: str  # status | progress | warning
    status: JobStatus
    at: float = Field(default_factory=time.time)
    data: dict[str, Any] = Field(default_factory=dict)


class SubmitResponse(BaseModel):
    job_id: str
    access_key: str = Field(
        description="Secret for reading this job. Shown once; the service stores only its hash."
    )
    status: JobStatus
    expires_at: Optional[float]
    links: dict[str, str]
