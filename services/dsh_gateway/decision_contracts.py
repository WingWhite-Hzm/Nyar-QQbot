"""Explicit phase-three protocol, separate from legacy always-reply requests."""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Self

from pydantic import Field, field_validator, model_validator

from nyar_bot.ai.reply_decision import ReplyDecision, decision_snapshot_id
from services.dsh_gateway.contracts import (
    ChatScope, DSH_PROTOCOL_VERSION, ErrorDetail, ReplyAction, RequestStatus,
    StrictContractModel, SubmitRequest, _ID_PATTERN, _require_aware_datetime,
)


class DecisionCycleRef(StrictContractModel):
    """由 Bot 固定的整个周期快照；不是模型提交的已读清单。"""
    bot_id: str = Field(min_length=1, max_length=128, pattern=_ID_PATTERN)
    scope: ChatScope
    cycle_id: str = Field(min_length=1, max_length=128, pattern=_ID_PATTERN)
    snapshot_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    state_revision: int = Field(ge=0, strict=True)
    message_count: int = Field(ge=1, strict=True)


class DecisionPolicyRef(StrictContractModel):
    policy_version: str = Field(min_length=1, max_length=128, pattern=_ID_PATTERN)
    prompt_version: str = Field(min_length=1, max_length=128, pattern=_ID_PATTERN)


class DecisionOptions(StrictContractModel):
    """Explicit extension; the legacy SubmitRequest continues to reject it."""
    capability: Literal["context_decision_v1"]
    cycle: DecisionCycleRef
    policy: DecisionPolicyRef


class DecisionSubmitRequest(SubmitRequest):
    decision_options: DecisionOptions

    @model_validator(mode="after")
    def validate_cycle_binding(self) -> Self:
        cycle = self.decision_options.cycle
        if self.trigger != "window_batch":
            raise ValueError("decisions require a normal periodic window")
        if cycle.bot_id != self.bot_id or cycle.scope != self.scope:
            raise ValueError("cycle scope must match request")
        if cycle.message_count != len(self.window_messages):
            raise ValueError("a decision requires the complete snapshot")
        expected = decision_snapshot_id(
            bot_id=self.bot_id, scope=self.scope.model_dump(mode="json"),
            state_revision=cycle.state_revision,
            messages=[m.model_dump(mode="json") for m in self.window_messages],
        )
        if cycle.snapshot_id != expected:
            raise ValueError("snapshot does not match cycle input")
        return self


class DecisionOutcome(StrictContractModel):
    decision: Literal["reply", "silence"]
    reason_code: str
    reply_text: str | None

    @model_validator(mode="after")
    def validate_decision(self) -> Self:
        ReplyDecision.from_payload(self.model_dump())
        return self


class DecisionRequestView(StrictContractModel):
    """成功可为沉默；只有有效回复决策才带 QQ 投递动作。"""
    protocol_version: Literal[DSH_PROTOCOL_VERSION] = DSH_PROTOCOL_VERSION
    capability: Literal["context_decision_v1"]
    request_id: str = Field(min_length=1, max_length=128, pattern=_ID_PATTERN)
    status: RequestStatus
    created_at: datetime
    updated_at: datetime
    cycle: DecisionCycleRef
    policy: DecisionPolicyRef
    decision: DecisionOutcome | None = None
    action: ReplyAction | None = None
    error: ErrorDetail | None = None

    @field_validator("created_at", "updated_at")
    @classmethod
    def validate_timestamp(cls, value: datetime) -> datetime:
        return _require_aware_datetime(value)

    @model_validator(mode="after")
    def validate_outcome(self) -> Self:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at cannot precede created_at")
        if self.status == RequestStatus.SUCCEEDED:
            if self.decision is None or self.error is not None:
                raise ValueError("successful decision requires outcome and forbids error")
            if self.decision.decision == "silence":
                if self.action is not None:
                    raise ValueError("silence cannot produce a delivery action")
            elif self.action is None or self.action.text != self.decision.reply_text:
                raise ValueError("reply action must contain exactly the decided text")
        else:
            if self.decision is not None or self.action is not None:
                raise ValueError("unfinished or unsuccessful requests cannot contain a decision")
            if (self.status == RequestStatus.FAILED) != (self.error is not None):
                raise ValueError("only failed requests require an error")
        return self
