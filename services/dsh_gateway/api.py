from __future__ import annotations

import logging
import secrets
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from nyar_bot.ai.reply_decision import CONTEXT_DECISION_CAPABILITY
from services.dsh_gateway.decision_contracts import DecisionRequestView, DecisionSubmitRequest
from services.dsh_gateway.decision_prompt import DecisionPromptError

from services.dsh_gateway.contracts import (
    DeliveryReceipt,
    ErrorCode,
    ErrorDetail,
    RequestAccepted,
    RequestView,
    SessionResetRequest,
    SessionResetResult,
    SubmitRequest,
)
from services.dsh_gateway.runner import DshSdkRunner, RunnerProtocol
from services.dsh_gateway.service import (
    ActionNotFoundError,
    DeliveryConflictError,
    GatewayService,
    GatewayStorageError,
    IdempotencyConflictError,
    QueueCapacityError,
    RequestNotFoundError,
)
from services.dsh_gateway.settings import GatewaySettings


_log = logging.getLogger(__name__)


def _error_response(
    status_code: int,
    code: ErrorCode,
    message: str,
    *,
    retryable: bool = False,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    detail = ErrorDetail(code=code, message=message, retryable=retryable)
    return JSONResponse(
        status_code=status_code,
        content=detail.model_dump(mode="json"),
        headers=headers,
    )


def create_app(
    settings: GatewaySettings,
    *,
    runner: RunnerProtocol | None = None,
) -> FastAPI:
    settings.validate()
    service = GatewayService(settings, runner or DshSdkRunner(settings))

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        service.start()
        try:
            yield
        finally:
            service.stop()

    app = FastAPI(
        title="Nyar DSH Gateway",
        version="1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.gateway_service = service

    @app.middleware("http")
    async def safe_unhandled_errors(request: Request, call_next):
        try:
            return await call_next(request)
        except Exception:
            _log.error("event=dsh_http_unhandled status=500 error_code=internal_error")
            return _error_response(
                status.HTTP_500_INTERNAL_SERVER_ERROR,
                ErrorCode.INTERNAL_ERROR,
                "gateway failed internally",
            )

    async def authenticate(
        authorization: Annotated[str | None, Header()] = None,
    ) -> None:
        expected = f"Bearer {settings.auth_token}"
        if authorization is None or not secrets.compare_digest(authorization, expected):
            from fastapi import HTTPException

            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="unauthorized",
                headers={"WWW-Authenticate": "Bearer"},
            )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_request: Request, _error: RequestValidationError):
        _log.warning(
            "event=dsh_http_rejected status=422 error_code=invalid_request"
        )
        return _error_response(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            ErrorCode.INVALID_REQUEST,
            "request validation failed",
        )

    @app.exception_handler(401)
    async def unauthorized_handler(_request: Request, _error: Exception):
        _log.warning("event=dsh_http_rejected status=401 error_code=unauthorized")
        return _error_response(
            status.HTTP_401_UNAUTHORIZED,
            ErrorCode.UNAUTHORIZED,
            "authentication failed",
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.exception_handler(GatewayStorageError)
    async def storage_error_handler(_request: Request, _error: GatewayStorageError):
        _log.error("event=dsh_http_failed status=503 error_code=not_ready")
        return _error_response(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            ErrorCode.NOT_READY,
            "gateway storage is unavailable",
            retryable=True,
        )

    @app.get("/health/live")
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    async def ready() -> JSONResponse:
        if service.ready:
            payload = {"status": "ready"}
            if settings.instance_id:
                payload["instance_id"] = settings.instance_id
            return JSONResponse(status_code=200, content=payload)
        return JSONResponse(status_code=503, content={"status": "not_ready"})

    protected = [Depends(authenticate)]

    @app.get("/v1/capabilities", dependencies=protected)
    async def capabilities():
        return {"capabilities": ["window_batch_v1", CONTEXT_DECISION_CAPABILITY, "context_decision_segments_v1"]}

    @app.post(
        "/v1/requests",
        response_model=RequestAccepted,
        status_code=status.HTTP_202_ACCEPTED,
        responses={
            401: {"model": ErrorDetail},
            409: {"model": ErrorDetail},
            422: {"model": ErrorDetail},
            503: {"model": ErrorDetail},
        },
        dependencies=protected,
    )
    async def submit_request(payload: DecisionSubmitRequest | SubmitRequest):
        if not service.ready:
            _log.warning("event=dsh_http_rejected status=503 error_code=not_ready")
            return _error_response(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                ErrorCode.NOT_READY,
                "AI service is not ready",
                retryable=True,
            )
        try:
            return service.submit(payload)
        except DecisionPromptError:
            return _error_response(
                status.HTTP_422_UNPROCESSABLE_CONTENT, ErrorCode.INVALID_REQUEST,
                "unsupported decision policy or prompt version",
            )
        except IdempotencyConflictError:
            return _error_response(
                status.HTTP_409_CONFLICT,
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "idempotency key conflicts with an existing request",
            )
        except QueueCapacityError:
            return _error_response(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                ErrorCode.QUEUE_FULL,
                "AI request queue is full",
                retryable=True,
            )

    @app.get(
        "/v1/requests/{request_id}",
        response_model=DecisionRequestView | RequestView,
        responses={
            401: {"model": ErrorDetail},
            404: {"model": ErrorDetail},
            503: {"model": ErrorDetail},
        },
        dependencies=protected,
    )
    async def get_request(request_id: str):
        try:
            return service.get(request_id)
        except RequestNotFoundError:
            _log.warning("event=dsh_http_rejected status=404 error_code=not_found")
            return _error_response(
                status.HTTP_404_NOT_FOUND,
                ErrorCode.NOT_FOUND,
                "request not found",
            )

    @app.post(
        "/v1/requests/{request_id}/cancel",
        response_model=DecisionRequestView | RequestView,
        responses={
            401: {"model": ErrorDetail},
            404: {"model": ErrorDetail},
            503: {"model": ErrorDetail},
        },
        dependencies=protected,
    )
    async def cancel_request(request_id: str):
        try:
            return service.cancel(request_id)
        except RequestNotFoundError:
            _log.warning("event=dsh_http_rejected status=404 error_code=not_found")
            return _error_response(
                status.HTTP_404_NOT_FOUND,
                ErrorCode.NOT_FOUND,
                "request not found",
            )

    @app.post(
        "/v1/sessions/reset",
        response_model=SessionResetResult,
        responses={
            401: {"model": ErrorDetail},
            422: {"model": ErrorDetail},
            503: {"model": ErrorDetail},
        },
        dependencies=protected,
    )
    async def reset_session(payload: SessionResetRequest):
        if not service.ready:
            _log.warning("event=dsh_http_rejected status=503 error_code=not_ready")
            return _error_response(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                ErrorCode.NOT_READY,
                "AI service is not ready",
                retryable=True,
            )
        return service.reset_session(payload)

    @app.post(
        "/v1/deliveries/{action_id}/receipt",
        response_model=DeliveryReceipt,
        responses={
            401: {"model": ErrorDetail},
            404: {"model": ErrorDetail},
            409: {"model": ErrorDetail},
            422: {"model": ErrorDetail},
            503: {"model": ErrorDetail},
        },
        dependencies=protected,
    )
    async def record_delivery(action_id: str, payload: DeliveryReceipt):
        try:
            return service.record_delivery(action_id, payload)
        except ActionNotFoundError:
            return _error_response(
                status.HTTP_404_NOT_FOUND,
                ErrorCode.NOT_FOUND,
                "reply action not found",
            )
        except DeliveryConflictError:
            return _error_response(
                status.HTTP_409_CONFLICT,
                ErrorCode.DELIVERY_CONFLICT,
                "delivery receipt conflicts with an existing record",
            )

    return app
