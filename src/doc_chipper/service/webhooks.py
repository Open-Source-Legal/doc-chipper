"""Terminal-state webhook delivery.

The payload never contains the job's access key or its result — only the job
id and status. The receiver fetches the result with the access key it got at
submission time. When ``DOC_CHIPPER_WEBHOOK_SECRET`` is set, each request carries::

    X-Doc-Chipper-Timestamp: <unix seconds>
    X-Doc-Chipper-Signature: sha256=HMAC_SHA256(secret, "<timestamp>.<raw body>")
"""

from __future__ import annotations

import json
import logging
import time

import httpx

from doc_chipper.service.config import ServiceSettings
from doc_chipper.service.models import JobRecord
from doc_chipper.service.security import UnsafeCallbackURL, check_callback_url, sign_payload

logger = logging.getLogger(__name__)


def build_payload(record: JobRecord) -> dict:
    return {
        "event": "job.finished",
        "job_id": record.job_id,
        "status": record.status.value,
        "document_id": record.document_id,
        "finished_at": record.finished_at,
        "error": record.error.model_dump() if record.error else None,
    }


def deliver(record: JobRecord, settings: ServiceSettings) -> bool:
    """POST the terminal-state notification. Returns True on a 2xx response."""
    if not record.callback_url or not settings.webhooks_enabled:
        return False
    try:
        check_callback_url(record.callback_url, settings.webhook_allow_private_hosts)
    except UnsafeCallbackURL as e:
        logger.warning("Webhook for job %s refused: %s", record.job_id, e)
        return False

    body = json.dumps(build_payload(record), separators=(",", ":")).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "doc-chipper-webhook"}
    if settings.webhook_secret:
        timestamp = str(int(time.time()))
        headers["X-Doc-Chipper-Timestamp"] = timestamp
        headers["X-Doc-Chipper-Signature"] = sign_payload(settings.webhook_secret, timestamp, body)
    try:
        response = httpx.post(
            record.callback_url,
            content=body,
            headers=headers,
            timeout=settings.webhook_timeout_seconds,
            follow_redirects=False,
        )
    except httpx.HTTPError as e:
        logger.warning("Webhook for job %s failed: %s", record.job_id, e)
        return False
    if response.is_success:
        return True
    logger.warning("Webhook for job %s got HTTP %s", record.job_id, response.status_code)
    return False
