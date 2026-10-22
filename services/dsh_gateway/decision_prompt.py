"""Versioned P1 policy rendering; snapshots are stored at first acceptance."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Self

from pydantic import Field, model_validator

from services.dsh_gateway.contracts import StrictContractModel
from services.dsh_gateway.decision_contracts import DecisionPolicyRef, DecisionSubmitRequest


PROMPT_VERSION = "decision_prompt_v1"
POLICIES = {
    "private_active_v1": (
        "private",
        "当前为私聊。积极回应直接问题、表达和话题延续；简短自然，不必等点名。"
        "有明确情绪需求时给予回应。对明确要求不回复、已结束且没有新信息的话题或纯重复内容可沉默。",
    ),
    "group_restrained_v1": (
        "group",
        "当前为群聊。克制插话：直接向助手提问、承接助手对话、明确求助或能提供必要帮助时回复。"
        "群成员相互聊天、已被充分回答、话题已结束、无须回应或重复内容通常沉默。"
        "不要仅因未被点名就忽略明确的求助；也不要把成员间的问题误当成向助手提问。",
    ),
}


class DecisionPromptError(ValueError):
    """Safe validation error; never expose prompt contents."""


class DecisionExecution(StrictContractModel):
    policy: DecisionPolicyRef
    system_prompt: str = Field(min_length=1, repr=False)
    prompt: str = Field(min_length=1, repr=False)
    policy_text: str = Field(min_length=1, repr=False)
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_digest(self) -> Self:
        if self.content_sha256 != execution_digest(self.system_prompt, self.prompt, self.policy_text):
            raise ValueError("invalid execution snapshot digest")
        return self


def execution_digest(system_prompt: str, prompt: str, policy_text: str) -> str:
    canonical = json.dumps([system_prompt, prompt, policy_text], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def render_decision_execution(request: DecisionSubmitRequest, persona: str) -> DecisionExecution:
    policy = request.decision_options.policy
    entry = POLICIES.get(policy.policy_version)
    if policy.prompt_version != PROMPT_VERSION or entry is None or entry[0] != request.scope.kind:
        raise DecisionPromptError("unsupported decision policy or prompt version")
    template_path = Path(__file__).resolve().parents[2] / "resources/prompts/dsh_reply_decision_v1.md"
    template = template_path.read_text(encoding="utf-8").strip()
    policy_text = entry[1]
    system = f"{persona.strip()}\n\n{template}\n\n当前域策略：\n{policy_text}"
    prompt = "当前周期的全部消息数据（按接收顺序）：\n" + json.dumps(
        [m.model_dump(mode="json") for m in request.window_messages], ensure_ascii=False,
    )
    return DecisionExecution(
        policy=policy, system_prompt=system, prompt=prompt, policy_text=policy_text,
        content_sha256=execution_digest(system, prompt, policy_text),
    )
