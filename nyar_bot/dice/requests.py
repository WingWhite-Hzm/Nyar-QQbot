"""将命令参数和已获授权的角色卡快照解析为骰点请求；不访问存储。"""

import re

from nyar_bot.core.attribute_aliases import find_attribute
from nyar_bot.dice.constants import (
    CHECK_USAGE_TEXT,
    MAX_ABS_RESULT,
    MAX_BONUS_PENALTY_COUNT,
    OPPOSED_USAGE_TEXT,
    SANITY_USAGE_TEXT,
)
from nyar_bot.dice.expression import validate_roll_expression
from nyar_bot.dice.models import (
    CheckRequest,
    DiceError,
    OpposedRequest,
    OpposedSideRequest,
    RollRequest,
    SanityLossSpec,
    SanityRequest,
)


def parse_roll_request(
    command_name: str,
    arguments: str,
) -> RollRequest:
    hidden = command_name.lower() == "rh"
    arguments = arguments.strip()
    if not arguments:
        return RollRequest(expression="d100", reason="", hidden=hidden)

    expression, reason = split_expression_and_reason(arguments)
    return RollRequest(expression=expression, reason=reason, hidden=hidden)


def split_expression_and_reason(
    arguments: str,
) -> tuple[str, str]:
    """从左侧提取最长的有效表达式，剩余内容视为骰点原因。"""
    parts = arguments.split()
    last_error: DiceError | None = None
    for end_index in range(len(parts), 0, -1):
        expression = " ".join(parts[:end_index])
        try:
            validate_roll_expression(expression)
        except DiceError as error:
            last_error = error
            continue
        return expression, " ".join(parts[end_index:])

    if last_error is not None:
        raise last_error
    raise DiceError("无法识别骰点表达式")


def parse_opposed_request(arguments: str) -> OpposedRequest:
    """解析 .rc 数值A表达式 数值B表达式 [闪避|反击]。"""
    parts = arguments.split()
    if len(parts) not in {2, 3}:
        raise DiceError(OPPOSED_USAGE_TEXT)

    indicator = parts[2] if len(parts) == 3 else ""
    if indicator and indicator not in {"闪避", "反击"}:
        raise DiceError("指示字段只能为“闪避”或“反击”")

    return OpposedRequest(
        side_a=parse_opposed_side_spec("A", parts[0]),
        side_b=parse_opposed_side_spec("B", parts[1]),
        indicator=indicator,
    )


def parse_opposed_side_spec(label: str, spec: str) -> OpposedSideRequest:
    """解析对抗骰一侧的数值和 .rd 同款后缀表达式。"""
    spec = spec.strip()
    match = re.match(r"^(?P<base>\d+)(?P<modifier>.*)$", spec)
    if not match:
        raise DiceError(f"{label} 方数值格式错误")

    base_value = int(match.group("base"))
    if abs(base_value) > MAX_ABS_RESULT:
        raise DiceError(f"{label} 方数值过大，绝对值不能超过 {MAX_ABS_RESULT}")

    modifier, bonus_penalty_count = _parse_check_modifier(match.group("modifier"))
    return OpposedSideRequest(
        label=label,
        original_spec=spec,
        base_value=base_value,
        modifier=modifier,
        bonus_penalty_count=bonus_penalty_count,
    )


def parse_sanity_request(
    arguments: str,
    cards: list[dict],
    default_card: dict | None = None,
) -> SanityRequest:
    """解析 .sc [角色名] 成功减值/失败减值。"""
    role_name, loss_spec_text = split_sanity_arguments(arguments)
    if role_name.casefold() == "@all":
        raise DiceError("使用 @all 理智检定时必须通过命令批量处理")

    loss_spec = parse_sanity_loss_spec(loss_spec_text)
    card = _select_check_card(cards, role_name, default_card)
    return build_sanity_request(card, loss_spec)


def split_sanity_arguments(arguments: str) -> tuple[str, str]:
    parts = arguments.strip().split()
    if not parts:
        raise DiceError(SANITY_USAGE_TEXT)

    # @all 是特殊角色名，只能占用角色名字段，后面必须紧跟一段减值规格。
    if parts[0].casefold() == "@all":
        if len(parts) != 2:
            raise DiceError("使用 @all 理智检定时必须指定减值，例如：.sc @all 0/1D6")
        return "@all", parts[1]

    return " ".join(parts[:-1]).strip(), parts[-1]


def build_sanity_request(
    card: dict,
    loss_spec: SanityLossSpec,
) -> SanityRequest:
    card_name = str(card.get("name", "")).strip() or "未命名角色"
    attributes = card.get("attributes", {})
    if not isinstance(attributes, dict) or not attributes:
        raise DiceError(f"{card_name} 没有可用于理智检定的属性")

    found = find_attribute(
        {str(key): int(value) for key, value in attributes.items()},
        "理智",
    )
    if found is None:
        raise DiceError(f"{card_name} 未找到理智属性")

    attribute_name, sanity_value = found
    return SanityRequest(
        card=card,
        attribute_name=attribute_name,
        sanity_value=sanity_value,
        loss_spec=loss_spec,
    )


def parse_sanity_loss_spec(spec: str) -> SanityLossSpec:
    """解析理智减值；两侧表达式内都不能再包含 /。"""
    parts = spec.split("/")
    if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
        raise DiceError("理智减值格式应为 <成功减值>/<失败减值>")
    return SanityLossSpec(
        success_expression=parts[0].strip(),
        failure_expression=parts[1].strip(),
    )


def parse_check_request(
    arguments: str,
    cards: list[dict],
    default_card: dict | None = None,
) -> CheckRequest:
    """解析 .rd [角色名] 属性名[修正表达式]。"""
    arguments = arguments.strip()
    if not arguments:
        raise DiceError(CHECK_USAGE_TEXT)

    role_name, attribute_spec = split_check_arguments(arguments)
    card = _select_check_card(cards, role_name, default_card)
    return build_check_request(card, attribute_spec)


def build_check_request(
    card: dict,
    attribute_spec: str,
) -> CheckRequest:
    attribute_name, attribute_value, modifier, bonus_penalty_count = _parse_attribute_spec(
        card,
        attribute_spec,
    )
    return CheckRequest(
        card_name=str(card.get("name", "")).strip() or "未命名角色",
        attribute_name=attribute_name,
        attribute_value=attribute_value,
        modifier=modifier,
        bonus_penalty_count=bonus_penalty_count,
    )


def split_check_arguments(arguments: str) -> tuple[str, str]:
    parts = arguments.split()
    if not parts:
        raise DiceError(CHECK_USAGE_TEXT)

    if parts[0].casefold() == "@all" and (
        len(parts) == 1 or parts[1][0] in "+-#"
    ):
        raise DiceError("使用 @all 检定时必须指定属性名，例如：.rd @all 侦查")

    # 允许把表达式和属性名分开写，例如“.rd 侦查 #1+10”等价于“.rd 侦查#1+10”。
    if len(parts) >= 2 and parts[-1][0] in "+-#":
        attribute_spec = f"{parts[-2]}{parts[-1]}"
        role_name = " ".join(parts[:-2]).strip()
        return role_name, attribute_spec

    attribute_spec = parts[-1]
    role_name = " ".join(parts[:-1]).strip()
    return role_name, attribute_spec


def _select_check_card(
    cards: list[dict],
    role_name: str,
    default_card: dict | None = None,
) -> dict:
    if not cards:
        raise DiceError("当前没有可用于检定的角色卡")

    if not role_name:
        if default_card is not None:
            return default_card
        return cards[0]

    normalized_role_name = role_name.casefold()
    matches = [
        card
        for card in cards
        if str(card.get("name", "")).strip().casefold() == normalized_role_name
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise DiceError(f"角色名 {role_name} 对应多张角色卡，请先使用更明确的选择方式")
    raise DiceError(f"未找到角色卡：{role_name}")


def _parse_attribute_spec(
    card: dict,
    attribute_spec: str,
) -> tuple[str, int, str, int]:
    attributes = card.get("attributes", {})
    if not isinstance(attributes, dict) or not attributes:
        raise DiceError(f"{card.get('name', '角色卡')} 没有可用于检定的属性")

    normalized_attributes = {str(key): int(value) for key, value in attributes.items()}
    attribute_spec = attribute_spec.strip()
    for split_index in range(len(attribute_spec), 0, -1):
        attribute_name = attribute_spec[:split_index]
        raw_modifier = attribute_spec[split_index:]
        if raw_modifier and raw_modifier[0] not in "+-#":
            continue

        found = find_attribute(
            normalized_attributes,
            attribute_name,
        )
        if found is None:
            continue

        saved_name, value = found
        modifier, bonus_penalty_count = _parse_check_modifier(raw_modifier)
        return saved_name, value, modifier, bonus_penalty_count

    raise DiceError(f"未找到属性：{attribute_spec}")


def _parse_check_modifier(raw_modifier: str) -> tuple[str, int]:
    """拆分 .rd 后缀：# 控制 D100 奖惩骰，剩余 +/- 表达式只修正目标值。"""
    if not raw_modifier:
        return "", 0

    if raw_modifier[0] in "+-":
        return raw_modifier, 0

    match = re.match(r"^#(?P<count>[+-]?\d+)(?P<modifier>.*)$", raw_modifier)
    if not match:
        raise DiceError("奖惩骰格式应为 #次数，例如 #1、#-2 或 #1+10")

    bonus_penalty_count = int(match.group("count"))
    if bonus_penalty_count == 0:
        raise DiceError("奖惩骰次数不能为 0")
    if abs(bonus_penalty_count) > MAX_BONUS_PENALTY_COUNT:
        raise DiceError(f"奖惩骰次数不能超过 {MAX_BONUS_PENALTY_COUNT}")

    modifier = match.group("modifier")
    if modifier and modifier[0] not in "+-":
        raise DiceError("奖惩骰后的目标值修正必须以 + 或 - 开头")
    return modifier, bonus_penalty_count
