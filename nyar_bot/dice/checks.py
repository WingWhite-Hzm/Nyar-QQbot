"""D100、对抗和理智检定规则；接收请求并返回结果，不写回角色卡。"""

import random

from nyar_bot.dice.constants import (
    ALLOWED_CHARS_PATTERN,
    MAX_ABS_RESULT,
    MAX_FORMULA_LENGTH,
    SUCCESS_LEVEL_RANK,
)
from nyar_bot.dice.expression import (
    calculate_single_formula,
    percentile_value,
    replace_dice_terms,
    safe_eval,
)
from nyar_bot.dice.models import (
    CheckRequest,
    CheckResult,
    DiceError,
    OpposedRequest,
    OpposedResult,
    OpposedSideRequest,
    OpposedSideResult,
    SanityRequest,
    SanityResult,
)


def roll_opposed_check(
    request: OpposedRequest,
    rng: random.Random | None = None,
) -> OpposedResult:
    rng = rng or random.Random()
    side_a = roll_opposed_side(request.side_a, rng)
    side_b = roll_opposed_side(request.side_b, rng)
    winner, compare = determine_opposed_winner(
        side_a,
        side_b,
        request.indicator,
    )
    outcome = "成功" if winner == "A" else "失败"
    return OpposedResult(
        request=request,
        side_a=side_a,
        side_b=side_b,
        winner=winner,
        outcome=outcome,
        compare=compare,
    )


def roll_opposed_side(
    request: OpposedSideRequest,
    rng: random.Random,
) -> OpposedSideResult:
    result = roll_d100_check(
        CheckRequest(
            card_name=request.label,
            attribute_name=request.label,
            attribute_value=request.base_value,
            modifier=request.modifier,
            bonus_penalty_count=request.bonus_penalty_count,
        ),
        rng,
    )
    return OpposedSideResult(
        request=request,
        roll=result.roll,
        success_level=result.success_level,
        details=result.details,
        target_expression=result.target_expression,
        target_value=result.target_value,
    )


def determine_opposed_winner(
    side_a: OpposedSideResult,
    side_b: OpposedSideResult,
    indicator: str = "",
) -> tuple[str, str]:
    rank_a = SUCCESS_LEVEL_RANK[side_a.success_level]
    rank_b = SUCCESS_LEVEL_RANK[side_b.success_level]
    if rank_a > rank_b:
        return "A", "A 方成功等级更高"
    if rank_b > rank_a:
        return "B", "B 方成功等级更高"

    if indicator == "闪避":
        return "B", "成功等级同级，按闪避规则 B 方获胜"
    if indicator == "反击":
        return "A", "成功等级同级，按反击规则 A 方获胜"

    if side_a.roll < side_b.roll:
        return "A", "成功等级同级，A 方点数更低"
    if side_b.roll < side_a.roll:
        return "B", "成功等级同级，B 方点数更低"

    # 对抗骰只输出成功/失败两类结果；完全同点时按 B 方获胜处理。
    return "B", "成功等级同级且点数相同，按 B 方获胜"


def roll_sanity_check(
    request: SanityRequest,
    rng: random.Random | None = None,
) -> SanityResult:
    rng = rng or random.Random()
    roll = rng.randint(1, 100)
    success_level = determine_success_level(roll, request.sanity_value)
    success = _is_success_level(success_level)
    loss_expression = (
        request.loss_spec.success_expression
        if success
        else request.loss_spec.failure_expression
    )
    loss, loss_detail = calculate_sanity_loss(loss_expression, rng)
    new_sanity_value = request.sanity_value - loss
    if abs(new_sanity_value) > MAX_ABS_RESULT:
        raise DiceError(f"理智值过大，绝对值不能超过 {MAX_ABS_RESULT}")

    details = (
        f"理智={request.sanity_value}；"
        f"D100={roll}；"
        f"成功等级={success_level}；"
        f"减值={loss_expression}=>{loss}；"
        f"{loss_detail}"
    )
    return SanityResult(
        request=request,
        roll=roll,
        success_level=success_level,
        success=success,
        loss_expression=loss_expression,
        loss=loss,
        new_sanity_value=new_sanity_value,
        details=details,
    )


def calculate_sanity_loss(
    expression: str,
    rng: random.Random,
) -> tuple[int, str]:
    """计算理智减值；减值不支持 / 或 #，且结果不能为负。"""
    expression = expression.strip()
    if not expression:
        raise DiceError("理智减值不能为空")
    if "/" in expression:
        raise DiceError("单个理智减值表达式不能包含 /")
    if "#" in expression:
        raise DiceError("理智减值不支持 # 奖惩骰或多轮骰点")

    result = calculate_single_formula(expression, rng)
    loss = int(result.total)
    if result.total != loss:
        raise DiceError("理智减值必须计算为整数")
    if loss < 0:
        raise DiceError("理智减值不能为负数")
    if abs(loss) > MAX_ABS_RESULT:
        raise DiceError(f"理智减值过大，绝对值不能超过 {MAX_ABS_RESULT}")

    detail_parts = []
    if result.dice_details:
        detail_parts.append(f"减值骰：{'；'.join(result.dice_details)}")
    if (
        result.calculated_expression != str(result.total)
        or result.resolved_expression != result.calculated_expression
    ):
        detail_parts.append(f"计算={result.calculated_expression}")
    return loss, "；".join(detail_parts) or "直接取值"


def _is_success_level(success_level: str) -> bool:
    return success_level in {"大成功", "极难成功", "困难成功", "成功"}


def _calculate_check_target(
    request: CheckRequest,
    rng: random.Random,
) -> tuple[str, str, int, list[str]]:
    raw_expression = f"{request.attribute_value}{request.modifier}"
    if len(raw_expression) > MAX_FORMULA_LENGTH:
        raise DiceError(f"检定修正表达式过长，最多 {MAX_FORMULA_LENGTH} 个字符")
    if "/" in raw_expression:
        raise DiceError("检定修正表达式不支持 / 运算")
    if not ALLOWED_CHARS_PATTERN.fullmatch(raw_expression):
        raise DiceError("检定修正表达式只能包含整数、D、+、-、* 和括号")

    dice_details: list[str] = []
    calculated_expression = replace_dice_terms(raw_expression, dice_details, rng)

    try:
        target_value = safe_eval(calculated_expression)
    except ZeroDivisionError as error:
        raise DiceError("检定修正表达式不能除以 0") from error

    if isinstance(target_value, float):
        target_value = int(target_value)
    if abs(target_value) > MAX_ABS_RESULT:
        raise DiceError(f"检定目标值过大，绝对值不能超过 {MAX_ABS_RESULT}")
    return raw_expression, calculated_expression, int(target_value), dice_details


def roll_d100_check(
    request: CheckRequest,
    rng: random.Random | None = None,
) -> CheckResult:
    rng = rng or random.Random()
    (
        target_expression,
        calculated_target_expression,
        target_value,
        target_dice_details,
    ) = _calculate_check_target(request, rng)
    roll, roll_detail = roll_check_d100(request.bonus_penalty_count, rng)
    success_level = determine_success_level(roll, target_value)
    details = _format_check_details(
        request,
        roll_detail,
        target_expression,
        calculated_target_expression,
        target_value,
        target_dice_details,
    )
    return CheckResult(
        request=request,
        roll=roll,
        success_level=success_level,
        details=details,
        target_expression=target_expression,
        target_value=target_value,
    )


def roll_check_d100(
    bonus_penalty_count: int,
    rng: random.Random,
) -> tuple[int, str]:
    if bonus_penalty_count == 0:
        roll = rng.randint(1, 100)
        return roll, f"D100={roll}"

    reroll_count = abs(bonus_penalty_count)
    unit = rng.randint(0, 9)
    tens = [rng.randint(0, 9) for _ in range(reroll_count + 1)]
    candidates = [percentile_value(ten, unit) for ten in tens]
    if bonus_penalty_count > 0:
        roll = min(candidates)
        mode_name = "奖励"
    else:
        roll = max(candidates)
        mode_name = "惩罚"

    detail = (
        f"D100{mode_name}{reroll_count}："
        f"个位={unit}，十位={tens}，候选={candidates}=>{roll}"
    )
    return roll, detail


def determine_success_level(roll: int, target_value: int) -> str:
    if 1 <= roll <= 5:
        return "大成功"
    if 96 <= roll <= 100:
        return "大失败"
    if roll <= target_value // 5:
        return "极难成功"
    if roll <= target_value // 2:
        return "困难成功"
    if roll <= target_value:
        return "成功"
    return "失败"


def _format_check_details(
    request: CheckRequest,
    roll_detail: str,
    target_expression: str,
    calculated_target_expression: str,
    target_value: int,
    target_dice_details: list[str],
) -> str:
    thresholds = (
        f"极难≤{target_value // 5}，"
        f"困难≤{target_value // 2}，"
        f"成功≤{target_value}"
    )
    details = [
        f"{request.attribute_name}={request.attribute_value}",
        roll_detail,
        f"阈值：{thresholds}",
    ]
    if request.modifier:
        if calculated_target_expression != target_expression:
            target_detail = (
                f"目标={target_expression}->{calculated_target_expression}={target_value}"
            )
        else:
            target_detail = f"目标={target_expression}={target_value}"
        details.insert(1, target_detail)
    if target_dice_details:
        details.insert(2, f"修正骰：{'；'.join(target_dice_details)}")
    return "；".join(details)
