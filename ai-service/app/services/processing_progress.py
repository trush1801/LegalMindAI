"""Report observed stage transitions to the internal Express endpoint."""
import logging
from random import uniform
from threading import Lock
from time import monotonic, sleep

import httpx

from app.config.settings import settings

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS_CODES = {408, 429, 500, 502, 503, 504}
_MAX_CALLBACK_ATTEMPTS = 3
_CALLBACK_TIMEOUT_SECONDS = 2.5


class ProcessingStages(dict):
    def __init__(self, initial, document_id, attempt=None, port=None):
        super().__init__(initial)
        self.document_id = document_id
        self.attempt = attempt if isinstance(attempt, str) else None
        self.endpoint = (
            settings.PROCESSING_PROGRESS_URL
            or (
                f"http://127.0.0.1:{port}/api/documents/internal/processing-progress"
                if type(port) is int and 1 <= port <= 65535
                else ""
            )
        )
        self.started = {}
        self.sequence = 0
        self.delivered_count = 0
        self.failed_count = 0
        self.retry_count = 0
        self._lock = Lock()
        self.disabled = not (self.attempt and self.endpoint and settings.INTERNAL_API_KEY)
        self._client = (
            httpx.Client(
                timeout=_CALLBACK_TIMEOUT_SECONDS,
                follow_redirects=False,
                trust_env=False,
            )
            if not self.disabled
            else None
        )

    def _post_with_retry(self, payload: dict) -> bool:
        if self._client is None:
            return False
        headers = {"X-Internal-API-Key": settings.INTERNAL_API_KEY}
        last_reason = "unknown"
        for attempt in range(_MAX_CALLBACK_ATTEMPTS):
            try:
                response = self._client.post(
                    self.endpoint,
                    headers=headers,
                    json=payload,
                    timeout=_CALLBACK_TIMEOUT_SECONDS,
                )
                if 200 <= response.status_code < 300:
                    return True
                last_reason = f"status_{response.status_code}"
                if response.status_code not in _RETRYABLE_STATUS_CODES:
                    break
            except httpx.HTTPError as exc:
                last_reason = type(exc).__name__

            if attempt + 1 < _MAX_CALLBACK_ATTEMPTS:
                with self._lock:
                    self.retry_count += 1
                backoff = min(1.0, 0.1 * (2 ** attempt)) + uniform(0.0, 0.05)
                sleep(backoff)

        logger.warning(
            "Processing progress callback failed document_id=%s stage=%s status=%s seq=%s reason=%s",
            self.document_id,
            payload.get("stage"),
            payload.get("status"),
            payload.get("seq"),
            last_reason,
        )
        return False

    def __setitem__(self, stage, status):
        super().__setitem__(stage, status)
        if self.disabled:
            return
        with self._lock:
            now = monotonic()
            start = self.started.pop(stage, None)
            if status == "running":
                self.started[stage] = now
            self.sequence += 1
            seq = self.sequence
            duration_ms = int((now - start) * 1000) if start is not None else None
        payload = {
            "documentId": self.document_id,
            "attempt": self.attempt,
            "seq": seq,
            "stage": stage,
            "status": status,
            "durationMs": duration_ms,
        }
        try:
            ok = self._post_with_retry(payload)
            with self._lock:
                if ok:
                    self.delivered_count += 1
                else:
                    self.failed_count += 1
        except Exception as exc:
            with self._lock:
                self.failed_count += 1
            logger.warning(
                "Processing progress callback unexpected error stage=%s reason=%s",
                stage,
                type(exc).__name__,
            )

    def close(self) -> None:
        with self._lock:
            client = self._client
            self._client = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
