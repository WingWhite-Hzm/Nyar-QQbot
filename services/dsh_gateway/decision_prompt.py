"""Versioned P1 policy rendering; snapshots are stored at first acceptance."""
from __future__ import annotations

import hashlib
import json
from typing import Self

from pydantic import Field, model_validator
from nyar_bot.prompt_resources import read_prompt, render_prompt

from services.dsh_gateway.contracts import StrictContractModel
from services.dsh_gateway.decision_contracts import DecisionPolicyRef, DecisionSubmitRequest


PROMPT_VERSION = "decision_prompt_v1"
POLICIES = {'private_active_v1': ('private', 'dsh_private_active_v1.md'), 'group_restrained_v1': ('group', 'dsh_group_restrained_v1.md')}


class DecisionPromptError(ValueError):
    """Safe validation error; never expose prompt contents."""


class DecisionExecution(StrictContractModel):
    policy: DecisionPolicyRef
    system_prompt: str = Field(min_length=1, repr=False)
    prompt: str = Field(min_length=1, repr=False)
    policy_text: str = Field(min_length=1, repr=False)
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    reading_prompts: tuple[str, ...] = Field(default=(), repr=False)

    @model_validator(mode="after")
    def validate_digest(self) -> Self:
        if self.content_sha256 != execution_digest(self.system_prompt, self.prompt, self.policy_text, self.reading_prompts):
            raise ValueError("invalid execution snapshot digest")
        return self


def execution_digest(system_prompt: str, prompt: str, policy_text: str, reading_prompts: tuple[str, ...] = ()) -> str:
    values = [system_prompt, prompt, policy_text]
    if reading_prompts:
        values.append(list(reading_prompts))
    canonical = json.dumps(values, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def render_decision_execution(request: DecisionSubmitRequest, persona: str) -> DecisionExecution:
    policy = request.decision_options.policy
    entry = POLICIES.get(policy.policy_version)
    if policy.prompt_version not in {PROMPT_VERSION, "decision_prompt_v2"} or entry is None or entry[0] != request.scope.kind:
        raise DecisionPromptError("unsupported decision policy or prompt version")
    policy_text = read_prompt(entry[1])
    system = render_prompt("dsh_decision_system_v1.md", persona=persona.strip(),
                           contract=read_prompt("dsh_reply_decision_v1.md"), policy=policy_text)
    prompt = render_prompt("dsh_decision_messages_v1.md", messages=json.dumps(
        [m.model_dump(mode="json") for m in request.window_messages], ensure_ascii=False),
    )
    reading_prompts = ()
    if policy.prompt_version == "decision_prompt_v2":
        system += "\n\n" + read_prompt("dsh_decision_reading_v2.md")
        history = json.dumps([m.model_dump(mode="json") for m in request.history], ensure_ascii=False)
        groups = [segment.messages for segment in request.read_segments] + [request.window_messages]
        if len(groups) == 1:
            prompt = render_prompt("dsh_decision_messages_v2.md", history=history,
                                   messages=json.dumps([m.model_dump(mode="json") for m in groups[0]], ensure_ascii=False))
        else:
            parts = [render_prompt("dsh_decision_messages_v2.md", history=history if i == 0 else "[]",
                       messages=json.dumps([m.model_dump(mode="json") for m in group], ensure_ascii=False))
                     for i, group in enumerate(groups)]
            reading_prompts = tuple(render_prompt("dsh_decision_segment_v2.md", index=str(i + 1),
                count=str(len(parts)), content=part, ack=f"READ_SEGMENT_{i + 1}_OK") for i, part in enumerate(parts))
            prompt = render_prompt("dsh_decision_finalize_v2.md", count=str(len(parts)))
    return DecisionExecution(
        policy=policy, system_prompt=system, prompt=prompt, policy_text=policy_text,
        content_sha256=execution_digest(system, prompt, policy_text, reading_prompts), reading_prompts=reading_prompts,
    )
