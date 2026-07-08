from dataclasses import dataclass


class DiceError(Exception):
    """骰点命令、表达式或规则计算失败。"""


@dataclass(slots=True)
class SingleRollResult:
    total: int | float
    expression: str
    resolved_expression: str
    calculated_expression: str
    dice_details: list[str]
    attribute_details: list[str]


@dataclass(slots=True)
class RollResult:
    original_expression: str
    repeat_count: int
    results: list[SingleRollResult]


@dataclass(frozen=True, slots=True)
class RollRequest:
    expression: str
    reason: str
    hidden: bool


@dataclass(frozen=True, slots=True)
class CheckRequest:
    card_name: str
    attribute_name: str
    attribute_value: int
    modifier: str
    bonus_penalty_count: int = 0


@dataclass(frozen=True, slots=True)
class CheckResult:
    request: CheckRequest
    roll: int
    success_level: str
    details: str
    target_expression: str
    target_value: int


@dataclass(frozen=True, slots=True)
class OpposedSideRequest:
    label: str
    original_spec: str
    base_value: int
    modifier: str
    bonus_penalty_count: int = 0


@dataclass(frozen=True, slots=True)
class OpposedRequest:
    side_a: OpposedSideRequest
    side_b: OpposedSideRequest
    indicator: str = ""


@dataclass(frozen=True, slots=True)
class OpposedSideResult:
    request: OpposedSideRequest
    roll: int
    success_level: str
    details: str
    target_expression: str
    target_value: int


@dataclass(frozen=True, slots=True)
class OpposedResult:
    request: OpposedRequest
    side_a: OpposedSideResult
    side_b: OpposedSideResult
    winner: str
    outcome: str
    compare: str


@dataclass(frozen=True, slots=True)
class SanityLossSpec:
    success_expression: str
    failure_expression: str


@dataclass(frozen=True, slots=True)
class SanityRequest:
    card: dict
    attribute_name: str
    sanity_value: int
    loss_spec: SanityLossSpec


@dataclass(frozen=True, slots=True)
class SanityResult:
    request: SanityRequest
    roll: int
    success_level: str
    success: bool
    loss_expression: str
    loss: int
    new_sanity_value: int
    details: str
