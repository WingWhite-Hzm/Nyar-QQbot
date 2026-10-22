from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


DSH_PROTOCOL_VERSION = "1.0"
_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"


class StrictContractModel(BaseModel):
    """Shared validation rules for data crossing the Bot/gateway boundary."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
        use_enum_values=True,
    )


class TriggerKind(StrEnum):
    PRIVATE_MESSAGE = "private_message"
    GROUP_AT = "group_at"
    GROUP_KEYWORD = "group_keyword"
    EXPLICIT_COMMAND = "explicit_command"
    WINDOW_BATCH = "window_batch"
    WINDOW_KEYWORD = "window_keyword"


class RequestStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class DeliveryStatus(StrEnum):
    SENT = "sent"
    FAILED = "failed"
    EXPIRED = "expired"
    UNCERTAIN = "uncertain"


class ErrorCode(StrEnum):
    INVALID_REQUEST = "invalid_request"
    UNAUTHORIZED = "unauthorized"
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"
    DELIVERY_CONFLICT = "delivery_conflict"
    NOT_FOUND = "not_found"
    NOT_READY = "not_ready"
    QUEUE_FULL = "queue_full"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    GATEWAY_RESTARTED = "gateway_restarted"
    DSH_UNAVAILABLE = "dsh_unavailable"
    DSH_FAILED = "dsh_failed"
    EMPTY_RESPONSE = "empty_response"
    INVALID_DECISION = "invalid_decision"
    INTERNAL_ERROR = "internal_error"


def _require_aware_datetime(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must include a timezone offset")
    return value.astimezone(timezone.utc)


class ChatScope(StrictContractModel):
    kind: Literal["private", "group"]
    scope_id: str = Field(min_length=1, max_length=256)


class SenderRef(StrictContractModel):
    sender_id: str = Field(min_length=1, max_length=256)
    display_name: str | None = Field(default=None, max_length=128)


class WindowMessage(StrictContractModel):
    message_id: str = Field(min_length=1, max_length=256)
    sender: SenderRef
    occurred_at: datetime
    text: str = Field(min_length=1, max_length=12000)

    @field_validator("occurred_at")
    @classmethod
    def validate_timestamp(cls, value: datetime) -> datetime:
        return _require_aware_datetime(value)


class SubmitRequest(StrictContractModel):
    protocol_version: Literal[DSH_PROTOCOL_VERSION] = DSH_PROTOCOL_VERSION
    bot_id: str = Field(min_length=1, max_length=128, pattern=_ID_PATTERN)
    event_id: str = Field(min_length=1, max_length=256)
    idempotency_key: str = Field(min_length=1, max_length=128, pattern=_ID_PATTERN)
    scope: ChatScope
    sender: SenderRef
    source_message_id: str = Field(min_length=1, max_length=256)
    occurred_at: datetime
    deadline_at: datetime
    trigger: TriggerKind
    text: str = Field(min_length=1, max_length=12000)
    batch_id: str | None = Field(default=None, min_length=1, max_length=128, pattern=_ID_PATTERN)
    window_messages: tuple[WindowMessage, ...] = Field(default=(), max_length=50)

    @field_validator("occurred_at", "deadline_at")
    @classmethod
    def validate_timestamp(cls, value: datetime) -> datetime:
        return _require_aware_datetime(value)

    @model_validator(mode="after")
    def validate_deadline(self) -> Self:
        if self.deadline_at <= self.occurred_at:
            raise ValueError("deadline_at must be later than occurred_at")
        is_window = self.trigger in {TriggerKind.WINDOW_BATCH, TriggerKind.WINDOW_KEYWORD}
        if not is_window:
            if self.batch_id is not None or self.window_messages:
                raise ValueError("ordinary requests cannot include a message window")
            return self
        if not self.batch_id or not self.window_messages:
            raise ValueError("window requests require a batch and messages")
        ids = [message.message_id for message in self.window_messages]
        if len(set(ids)) != len(ids) or self.source_message_id not in ids:
            raise ValueError("window requires unique messages and a real reply anchor")
        if sum(len(message.text) for message in self.window_messages) > 12000:
            raise ValueError("window text exceeds batch budget")
        anchor = self.window_messages[ids.index(self.source_message_id)]
        if anchor.sender != self.sender or anchor.text != self.text or anchor.occurred_at != self.occurred_at:
            raise ValueError("reply anchor must match its original window message")
        if self.scope.kind == "private" and any(
            message.sender.sender_id != self.scope.scope_id for message in self.window_messages
        ):
            raise ValueError("private window cannot include a different sender")
        return self


class ErrorDetail(StrictContractModel):
    code: ErrorCode
    message: str = Field(min_length=1, max_length=512)
    retryable: bool = False


class ReplyAction(StrictContractModel):
    action_id: str = Field(min_length=1, max_length=128, pattern=_ID_PATTERN)
    kind: Literal["reply"] = "reply"
    text: str = Field(min_length=1, max_length=12000)
    reply_to_message_id: str = Field(min_length=1, max_length=256)
    expires_at: datetime

    @field_validator("expires_at")
    @classmethod
    def validate_timestamp(cls, value: datetime) -> datetime:
        return _require_aware_datetime(value)


class RequestAccepted(StrictContractModel):
    protocol_version: Literal[DSH_PROTOCOL_VERSION] = DSH_PROTOCOL_VERSION
    request_id: str = Field(min_length=1, max_length=128, pattern=_ID_PATTERN)
    status: RequestStatus
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def validate_timestamp(cls, value: datetime) -> datetime:
        return _require_aware_datetime(value)


class SessionResetRequest(StrictContractModel):
    protocol_version: Literal[DSH_PROTOCOL_VERSION] = DSH_PROTOCOL_VERSION
    bot_id: str = Field(min_length=1, max_length=128, pattern=_ID_PATTERN)
    scope: ChatScope


class SessionResetResult(StrictContractModel):
    protocol_version: Literal[DSH_PROTOCOL_VERSION] = DSH_PROTOCOL_VERSION
    generation: int = Field(ge=1)
    reset_at: datetime

    @field_validator("reset_at")
    @classmethod
    def validate_timestamp(cls, value: datetime) -> datetime:
        return _require_aware_datetime(value)


class RequestView(StrictContractModel):
    protocol_version: Literal[DSH_PROTOCOL_VERSION] = DSH_PROTOCOL_VERSION
    request_id: str = Field(min_length=1, max_length=128, pattern=_ID_PATTERN)
    status: RequestStatus
    created_at: datetime
    updated_at: datetime
    action: ReplyAction | None = None
    error: ErrorDetail | None = None

    @field_validator("created_at", "updated_at")
    @classmethod
    def validate_timestamp(cls, value: datetime) -> datetime:
        return _require_aware_datetime(value)

    @model_validator(mode="after")
    def validate_terminal_payload(self) -> Self:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at cannot be earlier than created_at")
        if self.status == RequestStatus.SUCCEEDED:
            if self.action is None or self.error is not None:
                raise ValueError("succeeded requests require action and forbid error")
        elif self.status == RequestStatus.FAILED:
            if self.error is None or self.action is not None:
                raise ValueError("failed requests require error and forbid action")
        elif self.action is not None or self.error is not None:
            raise ValueError("non-terminal requests cannot contain action or error")
        return self


class DeliveryReceipt(StrictContractModel):
    protocol_version: Literal[DSH_PROTOCOL_VERSION] = DSH_PROTOCOL_VERSION
    action_id: str = Field(min_length=1, max_length=128, pattern=_ID_PATTERN)
    status: DeliveryStatus
    recorded_at: datetime
    platform_message_id: str | None = Field(default=None, max_length=256)
    error_code: str | None = Field(default=None, max_length=128, pattern=_ID_PATTERN)
    error_message: str | None = Field(default=None, max_length=512)

    @field_validator("recorded_at")
    @classmethod
    def validate_timestamp(cls, value: datetime) -> datetime:
        return _require_aware_datetime(value)

    @model_validator(mode="after")
    def validate_delivery_payload(self) -> Self:
        if self.status == DeliveryStatus.SENT:
            if self.error_code is not None or self.error_message is not None:
                raise ValueError("sent receipts cannot contain delivery errors")
        elif self.error_code is None:
            raise ValueError("non-sent receipts require error_code")
        return self
