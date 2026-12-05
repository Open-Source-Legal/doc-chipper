import fakeredis
import pytest
from fastapi.testclient import TestClient

from doc_chipper.service.app import create_app
from doc_chipper.service.config import ServiceSettings
from doc_chipper.service.store import MemoryJobStore, RedisJobStore
from doc_chipper.service.worker import Worker

TTL = 3600
LEASE = 30

# The text parser's default sentence chunker needs a spaCy model; paragraph
# chunking keeps service tests dependency-free.
PARAGRAPH_TEXT_SETTINGS = {"text": {"chunkers": [{"name": "paragraph"}]}}


def make_settings(**overrides) -> ServiceSettings:
    base = {
        "redis_url": "memory://",
        "retry_backoff_seconds": 0,
        "sse_poll_interval_seconds": 0.01,
        "poll_interval_seconds": 0.05,
        "webhooks_enabled": True,
    }
    base.update(overrides)
    return ServiceSettings(**base)


@pytest.fixture(params=["memory", "redis"])
def store(request):
    if request.param == "memory":
        return MemoryJobStore(TTL, LEASE)
    return RedisJobStore.from_client(fakeredis.FakeRedis(), TTL, LEASE, prefix="t")


@pytest.fixture
def settings():
    return make_settings()


@pytest.fixture
def api(store, settings):
    """(TestClient, store, worker) with no background worker: tests drive jobs."""
    app = create_app(settings=settings, store=store)
    with TestClient(app) as client:
        yield client, store, Worker(store, settings, worker_id="test-worker")
