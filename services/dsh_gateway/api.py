from __future__ import annotations

import secrets
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Header, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from services.dsh_gateway.contracts import (
    DeliveryReceipt,
    ErrorCode,
    ErrorDetail,
    RequestAccepted,
    RequestView,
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
        return _error_response(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            ErrorCode.INVALID_REQUEST,
            "request validation failed",
        )

    @app.exception_handler(401)
    async def unauthorized_handler(_request: Request, _error: Exception):
        return _error_response(
            status.HTTP_401_UNAUTHORIZED,
            ErrorCode.UNAUTHORIZED,
            "authentication failed",
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.exception_handler(GatewayStorageError)
    async def storage_error_handler(_request: Request, _error: GatewayStorageError):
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
            return JSONResponse(status_code=200, content={"status": "ready"})
        return JSONResponse(status_code=503, content={"status": "not_ready"})

    protected = [Depends(authenticate)]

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
    async def submit_request(payload: SubmitRequest):
        if not service.ready:
            return _error_response(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                ErrorCode.NOT_READY,
                "AI service is not ready",
                retryable=True,
            )
        try:
            return service.submit(payload)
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
        response_model=RequestView,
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
            return _error_response(
                status.HTTP_404_NOT_FOUND,
                ErrorCode.NOT_FOUND,
                "request not found",
            )

    @app.post(
        "/v1/requests/{request_id}/cancel",
        response_model=RequestView,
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
            return _error_response(
                status.HTTP_404_NOT_FOUND,
                ErrorCode.NOT_FOUND,
                "request not found",
            )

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
