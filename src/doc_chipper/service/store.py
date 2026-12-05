"""Job state, queue and blob storage.

The API and worker processes hold no job state of their own; everything lives
in a :class:`JobStore`. :class:`RedisJobStore` is the production backend and
lets any number of API replicas and workers share jobs. :class:`MemoryJobStore`
implements the same contract in-process for tests and single-process
development only.

Redis layout (``<p>`` is the key prefix; every job key carries the job TTL)::

    <p>:job:<id>            JSON JobRecord
    <p>:job:<id>:events     list of JSON JobEvent
    <p>:job:<id>:seq        event id counter
    <p>:blob:<id>:<name>    raw bytes (input, result, thumbnail, converted, image:<hash>)
    <p>:queue               list of runnable job ids
    <p>:processing          list of claimed job ids
    <p>:lease:<id>          worker lease (expires if the worker dies)
    <p>:delayed             zset of job ids awaiting a retry, scored by ready time
"""

from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from collections import defaultdict
from typing import Any, Optional

from doc_chipper.service.models import JobEvent, JobRecord, JobStatus

BLOB_INPUT = "input"
BLOB_RESULT = "result"
BLOB_THUMBNAIL = "thumbnail"
BLOB_CONVERTED = "converted"
_BLOB_NAMES = (BLOB_INPUT, BLOB_RESULT, BLOB_THUMBNAIL, BLOB_CONVERTED)


def image_blob(content_hash: str) -> str:
    """Blob name of an out-of-line image; the job record lists the hashes."""
    return f"image:{content_hash}"


class JobStore(ABC):
    """Storage contract shared by the API and the worker."""

    def __init__(self, ttl_seconds: int, lease_seconds: int):
        self.ttl_seconds = ttl_seconds
        self.lease_seconds = lease_seconds

    # --- records -------------------------------------------------------------
    @abstractmethod
    def save_job(self, record: JobRecord) -> None: ...

    @abstractmethod
    def get_job(self, job_id: str) -> Optional[JobRecord]: ...

    @abstractmethod
    def delete_job(self, job_id: str) -> None: ...

    def update_job(self, job_id: str, **fields: Any) -> Optional[JobRecord]:
        record = self.get_job(job_id)
        if record is None:
            return None
        updated = record.model_copy(update={**fields, "updated_at": time.time()})
        self.save_job(updated)
        return updated

    # --- blobs ---------------------------------------------------------------
    @abstractmethod
    def put_blob(self, job_id: str, name: str, data: bytes) -> None: ...

    @abstractmethod
    def get_blob(self, job_id: str, name: str) -> Optional[bytes]: ...

    @abstractmethod
    def delete_blob(self, job_id: str, name: str) -> None: ...

    # --- events --------------------------------------------------------------
    @abstractmethod
    def append_event(
        self, job_id: str, type: str, status: JobStatus, data: Optional[dict] = None
    ) -> JobEvent: ...

    @abstractmethod
    def get_events(self, job_id: str, after: int = 0) -> list[JobEvent]:
        """Events with id > ``after``, oldest first."""

    # --- queue ---------------------------------------------------------------
    @abstractmethod
    def enqueue(self, job_id: str, delay_seconds: float = 0) -> None: ...

    @abstractmethod
    def claim(self, worker_id: str, timeout_seconds: float) -> Optional[str]:
        """Block up to ``timeout_seconds`` for a job; lease it to ``worker_id``."""

    @abstractmethod
    def renew_lease(self, job_id: str, worker_id: str) -> None: ...

    @abstractmethod
    def release(self, job_id: str) -> None:
        """Drop ``job_id`` from the processing set and clear its lease."""

    @abstractmethod
    def requeue_expired(self) -> list[str]:
        """Move claimed jobs whose lease lapsed (dead worker) back to the queue."""

    @abstractmethod
    def ping(self) -> bool: ...


class MemoryJobStore(JobStore):
    """In-process store. Single-process development and tests only."""

    def __init__(self, ttl_seconds: int, lease_seconds: int):
        super().__init__(ttl_seconds, lease_seconds)
        self._lock = threading.Condition()
        self._jobs: dict[str, tuple[float, str]] = {}
        self._blobs: dict[tuple[str, str], bytes] = {}
        self._events: dict[str, list[JobEvent]] = defaultdict(list)
        self._queue: list[str] = []
        self._delayed: dict[str, float] = {}
        self._processing: dict[str, tuple[str, float]] = {}

    def _expired(self, job_id: str) -> bool:
        entry = self._jobs.get(job_id)
        if entry is None:
            return True
        if entry[0] < time.time():
            self._purge(job_id)
            return True
        return False

    def _purge(self, job_id: str) -> None:
        self._jobs.pop(job_id, None)
        self._events.pop(job_id, None)
        for key in [key for key in self._blobs if key[0] == job_id]:
            del self._blobs[key]

    def save_job(self, record: JobRecord) -> None:
        with self._lock:
            self._jobs[record.job_id] = (
                time.time() + self.ttl_seconds,
                record.model_dump_json(),
            )

    def get_job(self, job_id: str) -> Optional[JobRecord]:
        with self._lock:
            if self._expired(job_id):
                return None
            return JobRecord.model_validate_json(self._jobs[job_id][1])

    def delete_job(self, job_id: str) -> None:
        with self._lock:
            self._purge(job_id)

    def put_blob(self, job_id: str, name: str, data: bytes) -> None:
        with self._lock:
            self._blobs[(job_id, name)] = bytes(data)

    def get_blob(self, job_id: str, name: str) -> Optional[bytes]:
        with self._lock:
            if self._expired(job_id):
                return None
            return self._blobs.get((job_id, name))

    def delete_blob(self, job_id: str, name: str) -> None:
        with self._lock:
            self._blobs.pop((job_id, name), None)

    def append_event(
        self, job_id: str, type: str, status: JobStatus, data: Optional[dict] = None
    ) -> JobEvent:
        with self._lock:
            events = self._events[job_id]
            event = JobEvent(id=len(events) + 1, type=type, status=status, data=data or {})
            events.append(event)
            self._lock.notify_all()
            return event

    def get_events(self, job_id: str, after: int = 0) -> list[JobEvent]:
        with self._lock:
            return [e for e in self._events.get(job_id, []) if e.id > after]

    def enqueue(self, job_id: str, delay_seconds: float = 0) -> None:
        with self._lock:
            if delay_seconds > 0:
                self._delayed[job_id] = time.time() + delay_seconds
            else:
                self._queue.append(job_id)
            self._lock.notify_all()

    def _promote_delayed(self) -> None:
        now = time.time()
        for job_id, ready_at in list(self._delayed.items()):
            if ready_at <= now:
                del self._delayed[job_id]
                self._queue.append(job_id)

    def claim(self, worker_id: str, timeout_seconds: float) -> Optional[str]:
        deadline = time.time() + timeout_seconds
        with self._lock:
            while True:
                self._promote_delayed()
                if self._queue:
                    job_id = self._queue.pop(0)
                    self._processing[job_id] = (worker_id, time.time() + self.lease_seconds)
                    return job_id
                remaining = deadline - time.time()
                if remaining <= 0:
                    return None
                self._lock.wait(timeout=min(remaining, 0.1))

    def renew_lease(self, job_id: str, worker_id: str) -> None:
        with self._lock:
            if job_id in self._processing:
                self._processing[job_id] = (worker_id, time.time() + self.lease_seconds)

    def release(self, job_id: str) -> None:
        with self._lock:
            self._processing.pop(job_id, None)

    def requeue_expired(self) -> list[str]:
        now = time.time()
        with self._lock:
            expired = [j for j, (_, until) in self._processing.items() if until < now]
            for job_id in expired:
                del self._processing[job_id]
                self._queue.append(job_id)
            if expired:
                self._lock.notify_all()
            return expired

    def ping(self) -> bool:
        return True


class RedisJobStore(JobStore):
    """Redis-backed store shared by every API replica and worker."""

    def __init__(self, url: str, ttl_seconds: int, lease_seconds: int, prefix: str = "doc-chipper"):
        super().__init__(ttl_seconds, lease_seconds)
        import redis

        self._redis = redis.Redis.from_url(url)
        self._p = prefix
        # Jobs seen without a lease on the previous sweep. A job is requeued
        # only when it is lease-less on two consecutive sweeps, which closes
        # the window between a worker's BLMOVE and its lease SET.
        self._leaseless: set[str] = set()

    @classmethod
    def from_client(
        cls, client: Any, ttl_seconds: int, lease_seconds: int, prefix: str = "doc-chipper"
    ) -> "RedisJobStore":
        """Build around an existing client (e.g. fakeredis in tests)."""
        store = cls.__new__(cls)
        JobStore.__init__(store, ttl_seconds, lease_seconds)
        store._redis = client
        store._p = prefix
        store._leaseless = set()
        return store

    # key helpers
    def _job(self, job_id: str) -> str:
        return f"{self._p}:job:{job_id}"

    def _events_key(self, job_id: str) -> str:
        return f"{self._p}:job:{job_id}:events"

    def _seq(self, job_id: str) -> str:
        return f"{self._p}:job:{job_id}:seq"

    def _blob(self, job_id: str, name: str) -> str:
        return f"{self._p}:blob:{job_id}:{name}"

    def _lease(self, job_id: str) -> str:
        return f"{self._p}:lease:{job_id}"

    @property
    def _queue(self) -> str:
        return f"{self._p}:queue"

    @property
    def _processing(self) -> str:
        return f"{self._p}:processing"

    @property
    def _delayed(self) -> str:
        return f"{self._p}:delayed"

    def save_job(self, record: JobRecord) -> None:
        self._redis.set(self._job(record.job_id), record.model_dump_json(), ex=self.ttl_seconds)

    def get_job(self, job_id: str) -> Optional[JobRecord]:
        raw = self._redis.get(self._job(job_id))
        return JobRecord.model_validate_json(raw) if raw else None

    def delete_job(self, job_id: str) -> None:
        record = self.get_job(job_id)
        keys = [self._job(job_id), self._events_key(job_id), self._seq(job_id)]
        keys += [self._blob(job_id, name) for name in _BLOB_NAMES]
        if record is not None:
            keys += [self._blob(job_id, image_blob(h)) for h in record.images]
        self._redis.delete(*keys)

    def put_blob(self, job_id: str, name: str, data: bytes) -> None:
        self._redis.set(self._blob(job_id, name), data, ex=self.ttl_seconds)

    def get_blob(self, job_id: str, name: str) -> Optional[bytes]:
        return self._redis.get(self._blob(job_id, name))

    def delete_blob(self, job_id: str, name: str) -> None:
        self._redis.delete(self._blob(job_id, name))

    def append_event(
        self, job_id: str, type: str, status: JobStatus, data: Optional[dict] = None
    ) -> JobEvent:
        event_id = int(self._redis.incr(self._seq(job_id)))
        event = JobEvent(id=event_id, type=type, status=status, data=data or {})
        pipe = self._redis.pipeline()
        pipe.rpush(self._events_key(job_id), event.model_dump_json())
        pipe.expire(self._events_key(job_id), self.ttl_seconds)
        pipe.expire(self._seq(job_id), self.ttl_seconds)
        pipe.execute()
        return event

    def get_events(self, job_id: str, after: int = 0) -> list[JobEvent]:
        # Event ids are 1-based and contiguous, so id N sits at index N-1.
        raw = self._redis.lrange(self._events_key(job_id), max(after, 0), -1)
        return [JobEvent.model_validate_json(item) for item in raw]

    def enqueue(self, job_id: str, delay_seconds: float = 0) -> None:
        if delay_seconds > 0:
            self._redis.zadd(self._delayed, {job_id: time.time() + delay_seconds})
        else:
            self._redis.lpush(self._queue, job_id)

    def _promote_delayed(self) -> None:
        due = self._redis.zrangebyscore(self._delayed, 0, time.time())
        for raw in due:
            # zrem returns 1 only for the process that actually removed it,
            # so concurrent workers never double-enqueue.
            if self._redis.zrem(self._delayed, raw):
                self._redis.lpush(self._queue, raw)

    def claim(self, worker_id: str, timeout_seconds: float) -> Optional[str]:
        self._promote_delayed()
        raw = self._redis.blmove(
            self._queue, self._processing, timeout_seconds, src="RIGHT", dest="LEFT"
        )
        if raw is None:
            return None
        job_id = raw.decode() if isinstance(raw, bytes) else raw
        self._redis.set(self._lease(job_id), worker_id, ex=self.lease_seconds)
        return job_id

    def renew_lease(self, job_id: str, worker_id: str) -> None:
        self._redis.set(self._lease(job_id), worker_id, ex=self.lease_seconds)

    def release(self, job_id: str) -> None:
        self._redis.lrem(self._processing, 0, job_id)
        self._redis.delete(self._lease(job_id))

    def requeue_expired(self) -> list[str]:
        requeued: list[str] = []
        leaseless: set[str] = set()
        for raw in self._redis.lrange(self._processing, 0, -1):
            job_id = raw.decode() if isinstance(raw, bytes) else raw
            if self._redis.exists(self._lease(job_id)):
                continue
            if job_id not in self._leaseless:
                leaseless.add(job_id)
                continue
            # lrem guards against two reapers requeueing the same job.
            if self._redis.lrem(self._processing, 1, job_id):
                self._redis.lpush(self._queue, job_id)
                requeued.append(job_id)
        self._leaseless = leaseless
        return requeued

    def ping(self) -> bool:
        try:
            return bool(self._redis.ping())
        except Exception:
            return False


def build_store(settings: Any) -> JobStore:
    """Construct the store named by ``settings.redis_url``."""
    if settings.uses_memory_backend:
        return MemoryJobStore(settings.job_ttl_seconds, settings.lease_seconds)
    return RedisJobStore(
        settings.redis_url,
        settings.job_ttl_seconds,
        settings.lease_seconds,
        prefix=settings.key_prefix,
    )
