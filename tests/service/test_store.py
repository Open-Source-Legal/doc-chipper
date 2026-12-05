"""JobStore contract, run against both the memory and (fake)Redis backends."""

import time

from doc_chipper.service.models import JobRecord, JobStatus
from doc_chipper.service.store import BLOB_INPUT, BLOB_RESULT, MemoryJobStore, RedisJobStore


def _record(job_id="j1") -> JobRecord:
    return JobRecord(
        job_id=job_id, access_key_hash="h", filename="a.txt", mime_type="text/plain", size_bytes=1
    )


def test_save_get_update_delete(store):
    assert store.get_job("j1") is None
    store.save_job(_record())
    assert store.get_job("j1").status == JobStatus.QUEUED
    updated = store.update_job("j1", status=JobStatus.RUNNING, attempts=1)
    assert updated.status == JobStatus.RUNNING
    assert store.get_job("j1").attempts == 1
    assert store.update_job("missing", status=JobStatus.FAILED) is None
    store.put_blob("j1", BLOB_INPUT, b"data")
    store.append_event("j1", "status", JobStatus.QUEUED)
    store.delete_job("j1")
    assert store.get_job("j1") is None
    assert store.get_blob("j1", BLOB_INPUT) is None
    assert store.get_events("j1") == []


def test_blobs(store):
    store.save_job(_record())
    store.put_blob("j1", BLOB_RESULT, b"{}")
    assert store.get_blob("j1", BLOB_RESULT) == b"{}"
    store.delete_blob("j1", BLOB_RESULT)
    assert store.get_blob("j1", BLOB_RESULT) is None


def test_events_are_sequential_and_filterable(store):
    store.save_job(_record())
    first = store.append_event("j1", "status", JobStatus.QUEUED)
    second = store.append_event("j1", "progress", JobStatus.RUNNING, {"stage": "parsing"})
    assert (first.id, second.id) == (1, 2)
    assert [e.id for e in store.get_events("j1")] == [1, 2]
    assert [e.id for e in store.get_events("j1", after=1)] == [2]
    assert store.get_events("j1", after=2) == []
    assert store.get_events("j1")[1].data == {"stage": "parsing"}


def test_queue_is_fifo_and_claim_times_out(store):
    for job_id in ("a", "b"):
        store.enqueue(job_id)
    assert store.claim("w", 0.1) == "a"
    assert store.claim("w", 0.1) == "b"
    assert store.claim("w", 0.1) is None


def test_delayed_enqueue(store):
    store.enqueue("later", delay_seconds=0.2)
    assert store.claim("w", 0.05) is None
    time.sleep(0.25)
    assert store.claim("w", 0.5) == "later"


def test_release_keeps_job_from_being_requeued(store):
    store.enqueue("a")
    assert store.claim("w", 0.1) == "a"
    store.release("a")
    assert store.requeue_expired() == []
    assert store.requeue_expired() == []


def test_live_lease_is_not_requeued(store):
    store.enqueue("a")
    store.claim("w", 0.1)
    store.renew_lease("a", "w")
    assert store.requeue_expired() == []
    assert store.requeue_expired() == []


def test_memory_expired_lease_requeued():
    store = MemoryJobStore(ttl_seconds=60, lease_seconds=0)
    store.enqueue("a")
    store.claim("w", 0.1)
    time.sleep(0.01)
    assert store.requeue_expired() == ["a"]
    assert store.claim("w", 0.1) == "a"


def test_redis_lapsed_lease_requeued_on_second_sweep():
    import fakeredis

    client = fakeredis.FakeRedis()
    store = RedisJobStore.from_client(client, 60, 60, prefix="t")
    store.enqueue("a")
    store.claim("w", 0.1)
    client.delete("t:lease:a")  # the worker died and its lease lapsed
    assert store.requeue_expired() == []  # grace sweep
    assert store.requeue_expired() == ["a"]
    assert store.claim("w", 0.1) == "a"


def test_memory_ttl_expires_jobs():
    store = MemoryJobStore(ttl_seconds=0, lease_seconds=60)
    store.save_job(_record())
    time.sleep(0.01)
    assert store.get_job("j1") is None


def test_redis_keys_carry_ttl():
    import fakeredis

    client = fakeredis.FakeRedis()
    store = RedisJobStore.from_client(client, 120, 60, prefix="t")
    store.save_job(_record())
    store.put_blob("j1", BLOB_INPUT, b"x")
    store.append_event("j1", "status", JobStatus.QUEUED)
    for key in ("t:job:j1", "t:blob:j1:input", "t:job:j1:events", "t:job:j1:seq"):
        assert 0 < client.ttl(key) <= 120


def test_ping(store):
    assert store.ping() is True
