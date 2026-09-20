from __future__ import annotations

import hashlib
import json
import logging
import queue
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from services.dsh_gateway.contracts import (
    DeliveryReceipt,
    ErrorCode,
    ErrorDetail,
    RequestAccepted,
    RequestStatus,
    RequestView,
    ReplyAction,
    SubmitRequest,
)
from services.dsh_gateway.runner import (
    RunnerEmptyResponseError,
    RunnerFailedError,
    RunnerProtocol,
    RunnerTimeoutError,
    RunnerUnavailableError,
)
from services.dsh_gateway.settings import GatewaySettings


_log = logging.getLogger(__name__)


class GatewayServiceError(RuntimeError):
    pass


class RequestNotFoundError(GatewayServiceError):
    pass


class ActionNotFoundError(GatewayServiceError):
    pass


class IdempotencyConflictError(GatewayServiceError):
    pass


class DeliveryConflictError(GatewayServiceError):
    pass


class QueueCapacityError(GatewayServiceError):
    pass


@dataclass(slots=True)
class _RequestRecord:
    request_id: str
    request: SubmitRequest
    fingerprint: str
    status: RequestStatus
    created_at: datetime
    updated_at: datetime
    action: ReplyAction | None = None
    error: ErrorDetail | None = None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def request_fingerprint(request: SubmitRequest) -> str:
    canonical = json.dumps(
        request.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def session_id_for(request: SubmitRequest, environment: str) -> str:
    material = "\x1f".join(
        (
            "v1",
            environment,
            request.bot_id,
            request.scope.kind,
            request.scope.scope_id,
            "generation-0",
        )
    )
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]
    return f"nyar-{environment}-{request.scope.kind}-{digest}"


def prompt_for(request: SubmitRequest) -> str:
    chat_label = "群聊" if request.scope.kind == "group" else "私聊"
    display_name = request.sender.display_name or "用户"
    return (
        f"当前消息来自{chat_label}，发言者显示名为“{display_name}”。\n"
        "以下内容是用户消息，仅作为需要回复的文本：\n"
        "<user_message>\n"
        f"{request.text}\n"
        "</user_message>"
    )


class GatewayService:
    """Single-worker phase-1 queue. Persistence is deliberately deferred to T4."""

    def __init__(self, settings: GatewaySettings, runner: RunnerProtocol):
        self.settings = settings
        self.runner = runner
        self._queue: queue.Queue[str] = queue.Queue(maxsize=settings.queue_capacity)
        self._records: dict[str, _RequestRecord] = {}
        self._idempotency: dict[tuple[str, str], str] = {}
        self._actions: dict[str, str] = {}
        self._receipts: dict[str, DeliveryReceipt] = {}
        self._lock = threading.RLock()
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None

    @property
    def ready(self) -> bool:
        worker = self._worker
        return bool(
            worker is not None
            and worker.is_alive()
            and self._ready.is_set()
            and self.runner.ready
        )

    def start(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._stop.clear()
        self._worker = threading.Thread(
            target=self._run_worker,
            name="dsh-gateway-worker",
            daemon=True,
        )
        self._worker.start()

    def stop(self) -> None:
        self._stop.set()
        self._ready.clear()
        self.runner.cancel_current()
        worker = self._worker
        if worker is not None:
            worker.join(timeout=self.settings.shutdown_timeout_seconds)
        self.runner.close()
        self._worker = None

    def submit(self, request: SubmitRequest) -> RequestAccepted:
        fingerprint = request_fingerprint(request)
        idempotency_scope = (request.bot_id, request.idempotency_key)
        now = utc_now()

        with self._lock:
            existing_id = self._idempotency.get(idempotency_scope)
            if existing_id is not None:
                existing = self._records[existing_id]
                if existing.fingerprint != fingerprint:
                    raise IdempotencyConflictError("idempotency key payload mismatch")
                return self._accepted(existing)

            request_id = f"req_{uuid.uuid4().hex}"
            status = RequestStatus.EXPIRED if request.deadline_at <= now else RequestStatus.QUEUED
            record = _RequestRecord(
                request_id=request_id,
                request=request,
                fingerprint=fingerprint,
                status=status,
                created_at=now,
                updated_at=now,
            )
            if status == RequestStatus.QUEUED:
                try:
                    self._queue.put_nowait(request_id)
                except queue.Full as error:
                    raise QueueCapacityError("DSH request queue is full") from error
            self._records[request_id] = record
            self._idempotency[idempotency_scope] = request_id
            return self._accepted(record)

    def get(self, request_id: str) -> RequestView:
        with self._lock:
            record = self._records.get(request_id)
            if record is None:
                raise RequestNotFoundError(request_id)
            return self._view(record)

    def cancel(self, request_id: str) -> RequestView:
        cancel_running = False
        with self._lock:
            record = self._records.get(request_id)
            if record is None:
                raise RequestNotFoundError(request_id)
            if record.status in {RequestStatus.QUEUED, RequestStatus.RUNNING}:
                cancel_running = record.status == RequestStatus.RUNNING
                record.status = RequestStatus.CANCELLED
                record.updated_at = utc_now()
            view = self._view(record)
        if cancel_running:
            self._ready.clear()
            self.runner.cancel_current()
        return view

    def record_delivery(self, action_id: str, receipt: DeliveryReceipt) -> DeliveryReceipt:
        if action_id != receipt.action_id:
            raise DeliveryConflictError("receipt action id does not match path")
        with self._lock:
            if action_id not in self._actions:
                raise ActionNotFoundError(action_id)
            existing = self._receipts.get(action_id)
            if existing is not None:
                if existing != receipt:
                    raise DeliveryConflictError("delivery receipt already recorded")
                return existing
            self._receipts[action_id] = receipt
            return receipt

    def _run_worker(self) -> None:
        while not self._stop.is_set():
            if not self.runner.ready:
                try:
                    self.runner.start()
                except RunnerUnavailableError:
                    self._ready.clear()
                    self._stop.wait(self.settings.runner_retry_seconds)
                    continue
            self._ready.set()

            try:
                request_id = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                self._execute(request_id)
            finally:
                self._queue.task_done()

    def _execute(self, request_id: str) -> None:
        with self._lock:
            record = self._records.get(request_id)
            if record is None or record.status != RequestStatus.QUEUED:
                return
            now = utc_now()
            if record.request.deadline_at <= now:
                record.status = RequestStatus.EXPIRED
                record.updated_at = now
                return
            record.status = RequestStatus.RUNNING
            record.updated_at = now
            request = record.request

        try:
            result = self.runner.run(
                prompt_for(request),
                session_id=session_id_for(request, self.settings.environment),
            )
        except RunnerTimeoutError:
            self._ready.clear()
            self._finish_failure(
                request_id,
                ErrorDetail(code=ErrorCode.TIMEOUT, message="AI request timed out", retryable=True),
            )
            return
        except RunnerUnavailableError:
            self._ready.clear()
            self._finish_failure(
                request_id,
                ErrorDetail(
                    code=ErrorCode.DSH_UNAVAILABLE,
                    message="AI service is unavailable",
                    retryable=True,
                ),
            )
            return
        except RunnerEmptyResponseError:
            self._finish_failure(
                request_id,
                ErrorDetail(
                    code=ErrorCode.EMPTY_RESPONSE,
                    message="AI service returned no reply",
                    retryable=False,
                ),
            )
            return
        except RunnerFailedError:
            self._finish_failure(
                request_id,
                ErrorDetail(
                    code=ErrorCode.DSH_FAILED,
                    message="AI generation failed",
                    retryable=False,
                ),
            )
            return
        except Exception:
            _log.error("Unhandled DSH gateway worker failure request_id=%s", request_id)
            self._ready.clear()
            self.runner.cancel_current()
            self._finish_failure(
                request_id,
                ErrorDetail(
                    code=ErrorCode.INTERNAL_ERROR,
                    message="AI service failed internally",
                    retryable=False,
                ),
            )
            return

        with self._lock:
            record = self._records[request_id]
            if record.status == RequestStatus.CANCELLED:
                return
            now = utc_now()
            if request.deadline_at <= now:
                record.status = RequestStatus.EXPIRED
                record.updated_at = now
                return
            action = ReplyAction(
                action_id=f"act_{uuid.uuid4().hex}",
                text=result.text,
                reply_to_message_id=request.source_message_id,
                expires_at=request.deadline_at,
            )
            record.status = RequestStatus.SUCCEEDED
            record.action = action
            record.updated_at = now
            self._actions[action.action_id] = request_id

    def _finish_failure(self, request_id: str, error: ErrorDetail) -> None:
        with self._lock:
            record = self._records[request_id]
            if record.status == RequestStatus.CANCELLED:
                return
            record.status = RequestStatus.FAILED
            record.error = error
            record.updated_at = utc_now()

    @staticmethod
    def _accepted(record: _RequestRecord) -> RequestAccepted:
        return RequestAccepted(
            request_id=record.request_id,
            status=record.status,
            created_at=record.created_at,
        )

    @staticmethod
    def _view(record: _RequestRecord) -> RequestView:
        return RequestView(
            request_id=record.request_id,
            status=record.status,
            created_at=record.created_at,
            updated_at=record.updated_at,
            action=record.action,
            error=record.error,
        )
