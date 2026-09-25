"""Independent DeepSeek Harness gateway service contracts."""

from services.dsh_gateway.contracts import (
    DSH_PROTOCOL_VERSION,
    ChatScope,
    DeliveryReceipt,
    DeliveryStatus,
    ErrorCode,
    ErrorDetail,
    RequestAccepted,
    RequestStatus,
    RequestView,
    ReplyAction,
    SessionResetRequest,
    SessionResetResult,
    SenderRef,
    SubmitRequest,
    TriggerKind,
)

__all__ = [
    "DSH_PROTOCOL_VERSION",
    "ChatScope",
    "DeliveryReceipt",
    "DeliveryStatus",
    "ErrorCode",
    "ErrorDetail",
    "RequestAccepted",
    "RequestStatus",
    "RequestView",
    "ReplyAction",
    "SessionResetRequest",
    "SessionResetResult",
    "SenderRef",
    "SubmitRequest",
    "TriggerKind",
]
