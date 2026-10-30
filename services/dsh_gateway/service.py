from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import uuid
from datetime import datetime, timezone

from nyar_bot.ai.reply_decision import DecisionProtocolError, parse_model_decision
from nyar_bot.prompt_resources import read_prompt, render_prompt
from services.dsh_gateway.decision_contracts import DecisionOutcome, DecisionRequestView, DecisionSubmitRequest
from services.dsh_gateway.decision_prompt import render_decision_execution

from services.dsh_gateway.contracts import (
    DeliveryReceipt,
    ErrorCode,
    ErrorDetail,
    RequestAccepted,
    RequestStatus,
    RequestView,
    ReplyAction,
    SessionResetRequest,
    SessionResetResult,
    SubmitRequest,
)
from services.dsh_gateway.runner import (
    RunnerEmptyResponseError,
    RunnerInvalidDecisionError,
    RunnerFailedError,
    RunnerProtocol,
    RunnerTimeoutError,
    RunnerUnavailableError,
)
from services.dsh_gateway.settings import GatewaySettings
from services.dsh_gateway.storage import (
    ActionNotFoundError,
    DeliveryConflictError,
    GatewayStorageError,
    IdempotencyConflictError,
    QueueCapacityError,
    RequestNotFoundError,
    SqliteGatewayStore,
    StoredRequest,
)


_log = logging.getLogger(__name__)


def _elapsed_milliseconds(started_at: float) -> int:
    return max(0, round((time.monotonic() - started_at) * 1000))


def _deadline_remaining_milliseconds(request: SubmitRequest) -> int:
    remaining = request.deadline_at - utc_now()
    return max(0, round(remaining.total_seconds() * 1000))


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def request_fingerprint(request: SubmitRequest) -> str:
    canonical = json.dumps(
        request.model_dump(mode="json", exclude={"occurred_at", "deadline_at"}),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def session_id_for(request: SubmitRequest, environment: str) -> str:
    return session_id_for_scope(
        bot_id=request.bot_id,
        scope_kind=request.scope.kind,
        scope_id=request.scope.scope_id,
        environment=environment,
    )


def session_id_for_scope(
    *,
    bot_id: str,
    scope_kind: str,
    scope_id: str,
    environment: str,
) -> str:
    material = "\x1f".join(
        (
            "v1",
            environment,
            bot_id,
            scope_kind,
            scope_id,
            "generation-0",
        )
    )
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]
    return f"nyar-{environment}-{scope_kind}-{digest}"


def prompt_for(request: SubmitRequest) -> str:
    chat_label = "群聊" if request.scope.kind == "group" else "私聊"
    if request.window_messages:
        # JSON 保留消息和发言者边界；正文仍属于不可信用户输入。
        messages = [message.model_dump(mode="json") for message in request.window_messages]
        focus = (render_prompt("dsh_window_keyword_focus.md", message_id=request.source_message_id)
                 if request.trigger == "window_keyword" else read_prompt("dsh_window_focus.md"))
        return render_prompt("dsh_window_messages.md", chat_label=chat_label, focus=focus,
                             messages=json.dumps(messages, ensure_ascii=False))
    display_name = request.sender.display_name or "用户"
    return render_prompt("dsh_single_message.md", chat_label=chat_label, display_name=display_name,
                         text=request.text)


class GatewayService:
    """Single-worker gateway backed by a durable SQLite request queue."""

    def __init__(
        self,
        settings: GatewaySettings,
        runner: RunnerProtocol,
        *,
        store: SqliteGatewayStore | None = None,
    ):
        self.settings = settings
        self.runner = runner
        self.store = store or SqliteGatewayStore(settings.database_path)
        self._storage_ready = threading.Event()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._worker: threading.Thread | None = None

    @property
    def ready(self) -> bool:
        worker = self._worker
        return bool(
            worker is not None
            and worker.is_alive()
            and self._storage_ready.is_set()
            and self.store.healthy()
            and self.runner.ready
        )

    def start(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        try:
            self.settings.prepare_runtime_directories()
            self.store.initialize()
            recovery = self.store.recover_incomplete(now=utc_now())
        except (GatewayStorageError, OSError):
            _log.error(
                "event=dsh_gateway_start_failed status=not_ready "
                "error_code=storage_unavailable"
            )
            raise GatewayStorageError("gateway storage initialization failed") from None
        if recovery.interrupted or recovery.expired:
            _log.info(
                "event=dsh_gateway_recovered status=ready interrupted=%s expired=%s",
                recovery.interrupted,
                recovery.expired,
            )
        self._storage_ready.set()
        self._stop.clear()
        self._wake.clear()
        self._worker = threading.Thread(
            target=self._run_worker,
            name="dsh-gateway-worker",
            daemon=True,
        )
        self._worker.start()
        _log.info("event=dsh_gateway_started status=starting")

    def stop(self) -> None:
        self._stop.set()
        self._storage_ready.clear()
        self._wake.set()
        self.runner.cancel_current()
        worker = self._worker
        if worker is not None:
            worker.join(timeout=self.settings.shutdown_timeout_seconds)
        self.runner.close()
        self.store.close()
        self._worker = None
        _log.info("event=dsh_gateway_stopped status=stopped")

    def submit(self, request: SubmitRequest) -> RequestAccepted:
        try:
            record = self.store.create_request(
                request,
                fingerprint=request_fingerprint(request),
                proposed_session_id=session_id_for(request, self.settings.environment),
                environment=self.settings.environment,
                queue_capacity=self.settings.queue_capacity,
                now=utc_now(),
                execution_factory=(lambda: render_decision_execution(request, self.settings.system_prompt))
                if isinstance(request, DecisionSubmitRequest) else None,
            )
        except IdempotencyConflictError:
            _log.warning(
                "event=dsh_request_rejected scope_kind=%s status=rejected "
                "error_code=idempotency_conflict",
                request.scope.kind,
            )
            raise
        except QueueCapacityError:
            _log.warning(
                "event=dsh_request_rejected scope_kind=%s status=rejected "
                "error_code=queue_full",
                request.scope.kind,
            )
            raise
        self._storage_ready.set()
        if record.status == RequestStatus.QUEUED:
            self._wake.set()
        _log.info(
            "event=dsh_request_accepted request_id=%s scope_kind=%s status=%s",
            record.request_id,
            request.scope.kind,
            record.status,
        )
        if self.settings.debug:
            _log.debug(
                "event=dsh_request_debug request_id=%s scope_kind=%s trigger=%s "
                "text_chars=%s display_name_present=%s deadline_remaining_ms=%s",
                record.request_id,
                request.scope.kind,
                request.trigger,
                len(request.text),
                request.sender.display_name is not None,
                _deadline_remaining_milliseconds(request),
            )
        return self._accepted(record)

    def get(self, request_id: str) -> RequestView | DecisionRequestView:
        record = self.store.get_request(request_id)
        self._storage_ready.set()
        return self._view(record)

    def cancel(self, request_id: str) -> RequestView | DecisionRequestView:
        record, cancel_running = self.store.cancel_request(request_id, now=utc_now())
        self._storage_ready.set()
        if cancel_running:
            self.runner.cancel_current()
        self._wake.set()
        _log.info(
            "event=dsh_request_cancelled request_id=%s scope_kind=%s status=%s",
            record.request_id,
            record.request.scope.kind,
            record.status,
        )
        return self._view(record)

    def record_delivery(self, action_id: str, receipt: DeliveryReceipt) -> DeliveryReceipt:
        try:
            recorded = self.store.record_delivery(action_id, receipt)
        except ActionNotFoundError:
            _log.warning(
                "event=dsh_delivery_rejected status=rejected error_code=not_found"
            )
            raise
        except DeliveryConflictError:
            _log.warning(
                "event=dsh_delivery_rejected status=rejected "
                "error_code=delivery_conflict"
            )
            raise
        self._storage_ready.set()
        _log.info(
            "event=dsh_delivery_recorded action_id=%s status=%s error_code=%s",
            recorded.action_id,
            recorded.status,
            recorded.error_code or "none",
        )
        return recorded

    def reset_session(self, request: SessionResetRequest) -> SessionResetResult:
        reset_at = utc_now()
        state = self.store.reset_session(
            environment=self.settings.environment,
            bot_id=request.bot_id,
            scope_kind=request.scope.kind,
            scope_id=request.scope.scope_id,
            proposed_session_id=session_id_for_scope(
                bot_id=request.bot_id,
                scope_kind=request.scope.kind,
                scope_id=request.scope.scope_id,
                environment=self.settings.environment,
            ),
            now=reset_at,
        )
        self._storage_ready.set()
        _log.info(
            "event=dsh_session_reset scope_kind=%s generation=%s",
            request.scope.kind,
            state.generation,
        )
        return SessionResetResult(
            generation=state.generation,
            reset_at=reset_at,
        )

    def _run_worker(self) -> None:
        while not self._stop.is_set():
            if not self.runner.ready:
                try:
                    self.runner.start()
                except RunnerUnavailableError:
                    _log.warning(
                        "event=dsh_runner_start_failed status=not_ready "
                        "error_code=dsh_unavailable retry_seconds=%s",
                        self.settings.runner_retry_seconds,
                    )
                    self._stop.wait(self.settings.runner_retry_seconds)
                    continue

            try:
                record = self.store.claim_next(now=utc_now())
                self._storage_ready.set()
            except GatewayStorageError:
                self._storage_ready.clear()
                _log.error(
                    "event=dsh_queue_claim_failed status=not_ready "
                    "error_code=storage_unavailable"
                )
                self._stop.wait(self.settings.runner_retry_seconds)
                continue

            if record is None:
                self._wake.wait(timeout=0.1)
                self._wake.clear()
                continue
            self._execute(record)

    def _execute(self, record: StoredRequest) -> None:
        request = record.request
        started_at = time.monotonic()
        _log.info(
            "event=dsh_request_started request_id=%s scope_kind=%s status=running",
            record.request_id,
            request.scope.kind,
        )
        try:
            decision = None
            if record.execution is not None:
                options = {}
                run = self.runner.run_decision
                if record.execution.reading_prompts:
                    run = self.runner.run_decision_cycle
                    options = {"reading_prompts": record.execution.reading_prompts, "deadline_at": request.deadline_at}
                result = run(
                    record.execution.prompt, session_id=record.session_id,
                    system_prompt=record.execution.system_prompt, **options,
                )
                parsed = parse_model_decision(result.text)
                decision = DecisionOutcome(
                    decision=parsed.decision, reason_code=parsed.reason_code, reply_text=parsed.reply_text,
                )
            else:
                result = self.runner.run(prompt_for(request), session_id=record.session_id)
        except (DecisionProtocolError, RunnerInvalidDecisionError):
            self._finish_failure(
                record,
                ErrorDetail(code=ErrorCode.INVALID_DECISION, message="AI returned an invalid decision", retryable=False),
                started_at=started_at,
            )
            return
        except RunnerTimeoutError:
            self._finish_failure(
                record,
                ErrorDetail(code=ErrorCode.TIMEOUT, message="AI request timed out", retryable=True),
                started_at=started_at,
            )
            return
        except RunnerUnavailableError:
            self._finish_failure(
                record,
                ErrorDetail(
                    code=ErrorCode.DSH_UNAVAILABLE,
                    message="AI service is unavailable",
                    retryable=True,
                ),
                started_at=started_at,
            )
            return
        except RunnerEmptyResponseError:
            self._finish_failure(
                record,
                ErrorDetail(
                    code=ErrorCode.EMPTY_RESPONSE,
                    message="AI service returned no reply",
                    retryable=False,
                ),
                started_at=started_at,
            )
            return
        except RunnerFailedError:
            self._finish_failure(
                record,
                ErrorDetail(
                    code=ErrorCode.DSH_FAILED,
                    message="AI generation failed",
                    retryable=False,
                ),
                started_at=started_at,
            )
            return
        except Exception:
            _log.error(
                "event=dsh_runner_unhandled request_id=%s scope_kind=%s "
                "status=failed error_code=internal_error",
                record.request_id,
                request.scope.kind,
            )
            self.runner.cancel_current()
            self._finish_failure(
                record,
                ErrorDetail(
                    code=ErrorCode.INTERNAL_ERROR,
                    message="AI service failed internally",
                    retryable=False,
                ),
                started_at=started_at,
            )
            return

        action = None if decision is not None and decision.decision == "silence" else ReplyAction(
            action_id=f"act_{uuid.uuid4().hex}",
            text=decision.reply_text if decision is not None else result.text,
            reply_to_message_id=request.source_message_id,
            expires_at=request.deadline_at,
        )
        try:
            completed = self.store.finish_success(record.request_id, action, now=utc_now(), decision=decision)
            self._storage_ready.set()
            self._log_request_finished(
                record,
                status=completed.status,
                started_at=started_at,
            )
            if completed.decision is not None:
                _log.info(
                    "event=dsh_decision_persisted request_id=%s decision=%s reason_code=%s "
                    "policy_version=%s prompt_version=%s",
                    record.request_id, completed.decision.decision, completed.decision.reason_code,
                    record.execution.policy.policy_version, record.execution.policy.prompt_version,
                )
        except GatewayStorageError:
            self._storage_ready.clear()
            _log.error(
                "event=dsh_request_persist_failed request_id=%s scope_kind=%s "
                "status=failed duration_ms=%s error_code=storage_unavailable",
                record.request_id,
                request.scope.kind,
                _elapsed_milliseconds(started_at),
            )

    def _finish_failure(
        self,
        record: StoredRequest,
        error: ErrorDetail,
        *,
        started_at: float,
    ) -> None:
        try:
            completed = self.store.finish_failure(record.request_id, error, now=utc_now())
            self._storage_ready.set()
            self._log_request_finished(
                record,
                status=completed.status,
                started_at=started_at,
                error_code=str(error.code),
                level=logging.WARNING,
            )
        except GatewayStorageError:
            self._storage_ready.clear()
            _log.error(
                "event=dsh_request_persist_failed request_id=%s scope_kind=%s "
                "status=failed duration_ms=%s error_code=storage_unavailable",
                record.request_id,
                record.request.scope.kind,
                _elapsed_milliseconds(started_at),
            )

    @staticmethod
    def _log_request_finished(
        record: StoredRequest,
        *,
        status: RequestStatus,
        started_at: float,
        error_code: str = "none",
        level: int = logging.INFO,
    ) -> None:
        _log.log(
            level,
            "event=dsh_request_finished request_id=%s scope_kind=%s status=%s "
            "duration_ms=%s error_code=%s",
            record.request_id,
            record.request.scope.kind,
            status,
            _elapsed_milliseconds(started_at),
            error_code,
        )

    @staticmethod
    def _accepted(record: StoredRequest) -> RequestAccepted:
        return RequestAccepted(
            request_id=record.request_id,
            status=record.status,
            created_at=record.created_at,
        )

    @staticmethod
    def _view(record: StoredRequest) -> RequestView | DecisionRequestView:
        if isinstance(record.request, DecisionSubmitRequest):
            options = record.request.decision_options
            return DecisionRequestView(
                capability=options.capability, request_id=record.request_id, status=record.status,
                created_at=record.created_at, updated_at=record.updated_at,
                cycle=options.cycle, policy=options.policy, decision=record.decision,
                action=record.action, error=record.error,
            )
        return RequestView(
            request_id=record.request_id,
            status=record.status,
            created_at=record.created_at,
            updated_at=record.updated_at,
            action=record.action,
            error=record.error,
        )


__all__ = [
    "ActionNotFoundError",
    "DeliveryConflictError",
    "GatewayService",
    "GatewayStorageError",
    "IdempotencyConflictError",
    "QueueCapacityError",
    "RequestNotFoundError",
    "prompt_for",
    "request_fingerprint",
    "session_id_for",
    "session_id_for_scope",
]
