"""三期 A 的纯协议类型；Bot 与 Gateway 共用，不依赖模型或网关运行时。"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import StrEnum


CONTEXT_DECISION_CAPABILITY = "context_decision_v1"
MAX_DECISION_JSON_BYTES = 128 * 1024
REPLY_REASON_CODES = frozenset({
    "direct_question", "conversation_continuation", "emotional_support", "helpful_contribution",
})
SILENCE_REASON_CODES = frozenset({
    "conversation_between_members", "topic_closed", "redundant", "no_reply_requested",
})


def decision_snapshot_id(*, bot_id: str, scope: dict, state_revision: int,
                         messages: list[dict], history: list[dict] | None = None) -> str:
    """Hash the ordered, complete cycle input, including its scope and revision."""
    canonical_messages = []
    for message in messages:
        message = dict(message)
        occurred = message["occurred_at"]
        if isinstance(occurred, str):
            occurred = datetime.fromisoformat(occurred)
        if not isinstance(occurred, datetime) or occurred.utcoffset() is None:
            raise DecisionProtocolError("snapshot requires aware timestamps")
        message["occurred_at"] = occurred.astimezone(timezone.utc).isoformat()
        canonical_messages.append(message)
    material = {"bot_id": bot_id, "scope": scope, "state_revision": state_revision,
                "messages": canonical_messages}
    if history:
        normalized_history = []
        for entry in history:
            entry = dict(entry)
            occurred = entry["occurred_at"]
            if isinstance(occurred, str):
                occurred = datetime.fromisoformat(occurred)
            if occurred.utcoffset() is None:
                raise DecisionProtocolError("history requires aware timestamps")
            entry["occurred_at"] = occurred.astimezone(timezone.utc).isoformat()
            normalized_history.append(entry)
        material["history"] = normalized_history
    canonical = json.dumps(
        material,
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class DecisionProtocolError(ValueError):
    """只包含固定诊断文字，不携带模型输出、身份或消息正文。"""


@dataclass(frozen=True, slots=True)
class ReplyDecision:
    decision: str
    reason_code: str
    reply_text: str | None

    def __post_init__(self) -> None:
        if self.decision not in ("reply", "silence"):
            raise DecisionProtocolError("invalid decision kind")
        reasons = REPLY_REASON_CODES if self.decision == "reply" else SILENCE_REASON_CODES
        if not isinstance(self.reason_code, str) or self.reason_code not in reasons:
            raise DecisionProtocolError("invalid decision reason")
        if self.decision == "reply":
            if not isinstance(self.reply_text, str) or not 1 <= len(self.reply_text.strip()) <= 12000:
                raise DecisionProtocolError("reply decision requires nonempty text")
            try:
                self.reply_text.encode("utf-8")
            except UnicodeError:
                raise DecisionProtocolError("reply decision requires valid Unicode") from None
            object.__setattr__(self, "reply_text", self.reply_text.strip())
        elif self.reply_text is not None:
            raise DecisionProtocolError("silence decision forbids reply text")

    @classmethod
    def from_payload(cls, payload: object) -> ReplyDecision:
        # 模型只可返回这三个字段，不能指定目标、已读范围、权限或版本。
        if not isinstance(payload, dict) or set(payload) != {"decision", "reason_code", "reply_text"}:
            raise DecisionProtocolError("invalid decision fields")
        return cls(**payload)

    def to_payload(self) -> dict:
        return {"decision": self.decision, "reason_code": self.reason_code, "reply_text": self.reply_text}


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise DecisionProtocolError("duplicate decision field")
        result[key] = value
    return result


def _reject_constant(_value: str):
    raise DecisionProtocolError("invalid JSON constant")


def parse_model_decision(text: str) -> ReplyDecision:
    """只接受单个完整 JSON 对象；空输出、解释文字和代码围栏均是错误。"""
    try:
        if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > MAX_DECISION_JSON_BYTES:
            raise DecisionProtocolError("invalid decision output size")
        payload = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        return ReplyDecision.from_payload(payload)
    except (ValueError, TypeError, RecursionError, UnicodeError):
        # 禁止把异常原文（可能包含模型正文）带入普通日志。
        raise DecisionProtocolError("invalid structured reply decision") from None


class CycleReadState(StrEnum):
    UNREAD = "unread"
    READ = "read"
    FAILED = "failed"
    UNCERTAIN = "uncertain"


class CycleDeliveryState(StrEnum):
    NOT_REQUIRED = "not_required"
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"
    EXPIRED = "expired"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True, slots=True)
class DecisionCycleState:
    """阅读、有效决策、QQ 投递分别记录；此类型尚不写入二期数据库。"""
    read_state: CycleReadState = CycleReadState.UNREAD
    decision: ReplyDecision | None = None
    delivery_state: CycleDeliveryState = CycleDeliveryState.NOT_REQUIRED

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "read_state", CycleReadState(self.read_state))
            object.__setattr__(self, "delivery_state", CycleDeliveryState(self.delivery_state))
        except (ValueError, TypeError):
            raise DecisionProtocolError("invalid cycle state") from None
        if self.decision is not None and not isinstance(self.decision, ReplyDecision):
            raise DecisionProtocolError("invalid cycle decision")
        if (self.read_state == CycleReadState.READ) != (self.decision is not None):
            raise DecisionProtocolError("read state requires a valid decision")
        reply = self.decision is not None and self.decision.decision == "reply"
        if reply == (self.delivery_state == CycleDeliveryState.NOT_REQUIRED):
            raise DecisionProtocolError("delivery state conflicts with decision")

    @classmethod
    def from_persisted_decision(cls, decision: ReplyDecision) -> DecisionCycleState:
        """调用方须先确认 Gateway 持久化成功；模型解析成功本身不是已读依据。"""
        if not isinstance(decision, ReplyDecision):
            raise DecisionProtocolError("invalid persisted decision")
        return cls(CycleReadState.READ, decision,
                   CycleDeliveryState.PENDING if decision.decision == "reply" else CycleDeliveryState.NOT_REQUIRED)

    def after_delivery(self, status: CycleDeliveryState) -> DecisionCycleState:
        try:
            status = CycleDeliveryState(status)
        except (ValueError, TypeError):
            raise DecisionProtocolError("invalid delivery outcome") from None
        if (self.decision is None or self.decision.decision != "reply" or
                status in {CycleDeliveryState.NOT_REQUIRED, CycleDeliveryState.PENDING}):
            raise DecisionProtocolError("delivery requires a reply and terminal outcome")
        if self.delivery_state not in {CycleDeliveryState.PENDING, status}:
            raise DecisionProtocolError("delivery outcome is already settled")
        # 发送失败或不确定不会撤销已经完成的阅读，也不会产生第二次决策。
        return replace(self, delivery_state=status)
