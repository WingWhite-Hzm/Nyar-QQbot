import re


MAX_FORMULA_LENGTH = 80
MAX_REPEAT_COUNT = 19
MAX_DICE_COUNT = 100
MAX_DICE_FACE = 600
MAX_BONUS_PENALTY_COUNT = 10
MAX_ABS_RESULT = 1_000_000

DICE_COMMAND_PATTERN = re.compile(
    r"^[./]?(rh|roll|r)(?=$|\s)\s*(.*)$",
    re.IGNORECASE,
)
CHECK_COMMAND_PATTERN = re.compile(
    r"^[./]?rd(?=$|\s)\s*(.*)$",
    re.IGNORECASE,
)
OPPOSED_COMMAND_PATTERN = re.compile(
    r"^[./]?rc(?=$|\s)\s*(.*)$",
    re.IGNORECASE,
)
SANITY_COMMAND_PATTERN = re.compile(
    r"^[./]?sc(?=$|\s)\s*(.*)$",
    re.IGNORECASE,
)
DICE_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_])(\d*)d(\d+)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
BONUS_PENALTY_PATTERN = re.compile(r"^([bp])(\d*)$", re.IGNORECASE)
ALLOWED_CHARS_PATTERN = re.compile(r"^[0-9dD+\-*()\s]+$")

CHECK_USAGE_TEXT = (
    "检定格式：.rd [角色名] 属性名[+/-修正|#奖惩次数[+/-修正]]，"
    "例如 .rd 侦查、.rd 调查员 侦查+1d6、"
    ".rd @all 侦查 或 .rd 侦查#-1+20"
)
OPPOSED_USAGE_TEXT = (
    "对抗骰格式：.rc <数值A[+/-修正|#奖惩次数[+/-修正]]> "
    "<数值B[+/-修正|#奖惩次数[+/-修正]]> [闪避|反击]"
)
SANITY_USAGE_TEXT = (
    "理智检定格式：.sc [角色名] <成功减值/失败减值>，"
    "例如 .sc 调查员 0/1D6、.sc @all 0/1D6 "
    "或 .sc 1/1D4"
)

SUCCESS_LEVEL_RANK: dict[str, int] = {
    "大成功": 5,
    "极难成功": 4,
    "困难成功": 3,
    "成功": 2,
    "失败": 1,
    "大失败": 0,
}

# .rd 检定按成功等级选择回复模板，默认内容可以相同，后续只改模板即可分别个性化。
CHECK_TEMPLATE_KEYS: dict[str, str] = {
    "大成功": "dice.check.critical_success",
    "极难成功": "dice.check.extreme_success",
    "困难成功": "dice.check.hard_success",
    "成功": "dice.check.success",
    "失败": "dice.check.failure",
    "大失败": "dice.check.fumble",
}
