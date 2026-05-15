import random
from typing import List, Tuple, Optional


NUMBERS = set("0123456789")
OPERATORS = set("dD+-*")

MAX_FORMULA_LENGTH = 50
MAX_TERM_COUNT = 30

# 单个 d 运算中，最多允许掷多少个骰子
MAX_DICE_COUNT = 100

# 骰子面数不得大于 600，例如 1d600 可以，1d601 不可以
MAX_DICE_FACE = 600

# 计算结果绝对值上限
MAX_ABS_RESULT = 10 ** 9

MAX_REROLL_TIMES = 20


def parse_formula(formula: str) -> Tuple[Optional[List[int]], Optional[List[str]]]:
    """
    解析骰子表达式。

    支持：
    1d100
    2d6+3
    2D6+6*5
    +10
    -5
    1d100-20

    不支持：
    括号
    除法
    小数
    连续运算符，如 1++2
    表达式末尾运算符，如 1d6+
    """
    if not isinstance(formula, str):
        return None, None

    formula = formula.replace(" ", "")

    if not formula:
        return None, None

    if len(formula) > MAX_FORMULA_LENGTH:
        return None, None

    numbers: List[int] = []
    symbols: List[str] = []

    i = 0
    expecting_number = True

    while i < len(formula):
        char = formula[i]

        if expecting_number:
            sign = 1

            # 只允许表达式开头出现一元 + 或 -
            if i == 0 and char in "+-":
                sign = -1 if char == "-" else 1
                i += 1

                if i >= len(formula):
                    return None, None

            if i >= len(formula) or formula[i] not in NUMBERS:
                return None, None

            value = 0
            while i < len(formula) and formula[i] in NUMBERS:
                value = value * 10 + int(formula[i])

                if abs(value) > MAX_ABS_RESULT:
                    return None, None

                i += 1

            numbers.append(sign * value)
            expecting_number = False

            if len(numbers) > MAX_TERM_COUNT:
                return None, None

        else:
            if char not in OPERATORS:
                return None, None

            if char in "dD":
                symbols.append("d")
            else:
                symbols.append(char)

            i += 1
            expecting_number = True

    # 不能以运算符结尾
    if expecting_number:
        return None, None

    # 正常表达式应满足：数字数量 = 运算符数量 + 1
    if len(numbers) != len(symbols) + 1:
        return None, None

    return numbers, symbols

def judge(skill_value: int, roll_value: int) -> int:
    """
    根据技能值和骰值判断成功等级。

    返回：
    4: 大成功
    3: 极难成功
    2: 困难成功
    1: 成功
    -1: 失败
    -2: 大失败
    """
    if roll_value <= skill_value:
        if roll_value <= 5 and skill_value >= 5:
            return 4
        if roll_value <= skill_value // 5:
            return 3
        if roll_value <= skill_value // 2:
            return 2
        return 1
    else:
        if roll_value >= 96 and skill_value < 96:
            return -2
        return -1

def is_valid_formula(formula: str) -> bool:
    """
    只校验表达式是否合法，不实际掷骰。
    可用于 /sc 等场景，避免为了校验而提前消耗一次随机结果。
    """
    numbers, symbols = parse_formula(formula)

    if numbers is None or symbols is None:
        return False

    for i, symbol in enumerate(symbols):
        if symbol == "d":
            dice_count = numbers[i]
            dice_faces = numbers[i + 1]

            if dice_count <= 0 or dice_faces <= 0:
                return False

            if dice_count > MAX_DICE_COUNT:
                return False

            if dice_faces > MAX_DICE_FACE:
                return False

    return True

def calculate(formula: str) -> Optional[int]:
    """
    计算骰子表达式。

    运算规则保持你原项目的设定：
    1. 先计算 d / D
    2. 再从左到右计算 +、-、*
       注意：这里故意不使用数学中的乘法优先级。
       例如 2D6+6*5 会被理解为 (2D6+6)*5。
    """
    numbers, symbols = parse_formula(formula)

    if numbers is None or symbols is None:
        return None

    # 先从右向左处理 d 运算
    for i in range(len(symbols) - 1, -1, -1):
        symbol = symbols[i]

        if symbol == "d":
            dice_count = numbers[i]
            dice_faces = numbers[i + 1]

            if dice_count <= 0 or dice_faces <= 0:
                return None

            if dice_count > MAX_DICE_COUNT:
                return None

            if dice_faces > MAX_DICE_FACE:
                return None

            dice_sum = sum(random.randint(1, dice_faces) for _ in range(dice_count))

            numbers[i] = dice_sum
            del numbers[i + 1]
            del symbols[i]

    # 再从左到右处理 +、-、*
    result = numbers[0]

    for symbol, right in zip(symbols, numbers[1:]):
        if symbol == "+":
            result += right
        elif symbol == "-":
            result -= right
        elif symbol == "*":
            result *= right
        else:
            return None

        if abs(result) > MAX_ABS_RESULT:
            return None

    return result

def is_valid_reroll_times(reroll_times: int) -> bool:
    """
    校验重投次数。

    规则：
    1 <= abs(reroll_times) < 20

    正数：多次取最好结果
    负数：多次取最差结果
    """
    return 1 <= abs(reroll_times) < MAX_REROLL_TIMES

def decide(skill_value: int, reroll_times: int) -> Optional[List[Tuple[int, int]]]:
    """
    执行多次骰子检定。

    reroll_times:
    正数表示多次取最好结果
    负数表示多次取最差结果
    绝对值必须 >= 1 且 < 20
    """
    if not is_valid_reroll_times(reroll_times):
        return None

    results = []

    for _ in range(abs(reroll_times)):
        roll = calculate('1d100')
        if roll is None:
            roll = random.randint(1, 100)

        success_level = judge(skill_value, roll)
        results.append((roll, success_level))

    return results