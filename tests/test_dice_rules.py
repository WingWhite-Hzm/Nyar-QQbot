import copy
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from nyar_bot.dice.checks import (
    calculate_sanity_loss,
    determine_success_level,
    roll_d100_check,
    roll_opposed_check,
    roll_sanity_check,
)
from nyar_bot.dice.expression import roll_bonus_penalty, roll_expression
from nyar_bot.dice.models import CheckRequest, DiceError
from nyar_bot.dice.requests import (
    parse_check_request,
    parse_opposed_request,
    parse_roll_request,
    parse_sanity_request,
)


class SequenceRng:
    def __init__(self, values):
        self.values = iter(values)

    def randint(self, start, end):
        return next(self.values)


class DiceRulesTest(unittest.TestCase):
    def test_multi_roll(self):
        result = roll_expression("3#d1", rng=random.Random(0))

        self.assertEqual(result.repeat_count, 3)
        self.assertEqual([single.total for single in result.results], [1, 1, 1])

    def test_sanity_loss_rejects_slash_hash_and_negative_loss(self):
        with self.assertRaisesRegex(DiceError, "不能包含 /"):
            calculate_sanity_loss("1/2", SequenceRng([]))

        with self.assertRaisesRegex(DiceError, "不支持 #"):
            calculate_sanity_loss("#1", SequenceRng([]))

        with self.assertRaisesRegex(DiceError, "不能为负数"):
            calculate_sanity_loss("-1", SequenceRng([]))

    def test_opposed_roll_success_by_success_level(self):
        request = parse_opposed_request("60 60")
        result = roll_opposed_check(request, SequenceRng([30, 50]))

        self.assertEqual(result.winner, "A")
        self.assertEqual(result.outcome, "成功")
        self.assertEqual(result.side_a.success_level, "困难成功")
        self.assertEqual(result.side_b.success_level, "成功")

    def test_opposed_roll_failure_by_lower_roll_same_level(self):
        request = parse_opposed_request("60 60")
        result = roll_opposed_check(request, SequenceRng([50, 40]))

        self.assertEqual(result.winner, "B")
        self.assertEqual(result.outcome, "失败")
        self.assertIn("B 方点数更低", result.compare)

    def test_opposed_roll_dodge_gives_b_on_same_level(self):
        request = parse_opposed_request("60 60 闪避")
        result = roll_opposed_check(request, SequenceRng([40, 50]))

        self.assertEqual(result.winner, "B")
        self.assertEqual(result.outcome, "失败")
        self.assertIn("闪避规则", result.compare)

    def test_opposed_roll_counter_gives_a_on_same_level(self):
        request = parse_opposed_request("60 60 反击")
        result = roll_opposed_check(request, SequenceRng([50, 40]))

        self.assertEqual(result.winner, "A")
        self.assertEqual(result.outcome, "成功")
        self.assertIn("反击规则", result.compare)

    def test_opposed_roll_uses_rd_style_expressions(self):
        request = parse_opposed_request("60#1+1D4*2 50#-1 闪避")

        self.assertEqual(request.side_a.base_value, 60)
        self.assertEqual(request.side_a.modifier, "+1D4*2")
        self.assertEqual(request.side_a.bonus_penalty_count, 1)
        self.assertEqual(request.side_b.base_value, 50)
        self.assertEqual(request.side_b.modifier, "")
        self.assertEqual(request.side_b.bonus_penalty_count, -1)
        self.assertEqual(request.indicator, "闪避")

    def test_roll_d100_check_success_levels(self):
        request = CheckRequest(
            card_name="调查员",
            attribute_name="侦查",
            attribute_value=60,
            modifier="+20",
        )
        result = roll_d100_check(request, SequenceRng([39]))

        self.assertEqual(result.roll, 39)
        self.assertEqual(result.target_value, 80)
        self.assertEqual(result.success_level, "困难成功")
        self.assertIn("目标=60+20=80", result.details)

    def test_rd_modifier_can_roll_dice_before_target_calculation(self):
        request = parse_check_request(
            "侦查+1d4*2",
            [{"name": "调查员", "attributes": {"侦查": 60}}],
        )
        result = roll_d100_check(request, SequenceRng([3, 30]))

        self.assertEqual(result.target_expression, "60+1d4*2")
        self.assertEqual(result.target_value, 66)
        self.assertEqual(result.roll, 30)
        self.assertIn("目标=60+1d4*2->60+3*2=66", result.details)
        self.assertIn("修正骰：1d4=3", result.details)

    def test_rd_bonus_and_penalty_expression_changes_d100_tens(self):
        bonus_request = parse_check_request(
            "侦查#1+5",
            [{"name": "调查员", "attributes": {"侦查": 60}}],
        )
        penalty_request = parse_check_request(
            "侦查#-1",
            [{"name": "调查员", "attributes": {"侦查": 60}}],
        )

        bonus_result = roll_d100_check(bonus_request, SequenceRng([0, 9, 0]))
        penalty_result = roll_d100_check(penalty_request, SequenceRng([0, 9, 0]))

        self.assertEqual(bonus_result.target_value, 65)
        self.assertEqual(bonus_result.roll, 90)
        self.assertIn("D100奖励1", bonus_result.details)
        self.assertEqual(penalty_result.target_value, 60)
        self.assertEqual(penalty_result.roll, 100)
        self.assertIn("D100惩罚1", penalty_result.details)

    def test_rd_complex_expression_resolves_hash_and_dice_before_arithmetic(self):
        request = parse_check_request(
            "侦查#1+1D4*2",
            [{"name": "调查员", "attributes": {"侦查": 60}}],
        )
        result = roll_d100_check(request, SequenceRng([3, 0, 9, 0]))

        self.assertEqual(request.bonus_penalty_count, 1)
        self.assertEqual(result.target_value, 66)
        self.assertEqual(result.roll, 90)
        self.assertIn("目标=60+1D4*2->60+3*2=66", result.details)
        self.assertIn("D100奖励1", result.details)

    def test_determine_success_level(self):
        self.assertEqual(determine_success_level(1, 80), "大成功")
        self.assertEqual(determine_success_level(96, 100), "大失败")
        self.assertEqual(determine_success_level(16, 80), "极难成功")
        self.assertEqual(determine_success_level(40, 80), "困难成功")
        self.assertEqual(determine_success_level(80, 80), "成功")
        self.assertEqual(determine_success_level(81, 80), "失败")

    def test_splits_reason_after_longest_valid_expression(self):
        request = parse_roll_request("r", "100 + 3 * 2 天气不错")

        self.assertEqual(request.expression, "100 + 3 * 2")
        self.assertEqual(request.reason, "天气不错")

    def test_bonus_and_penalty_choose_correct_percentile(self):
        bonus = roll_bonus_penalty("b", SequenceRng([0, 9, 0]))
        penalty = roll_bonus_penalty("p", SequenceRng([0, 9, 0]))

        self.assertEqual(bonus.total, 90)
        self.assertEqual(penalty.total, 100)

    def test_division_is_rejected_in_expressions(self):
        with self.assertRaisesRegex(DiceError, "不支持 / 运算"):
            parse_roll_request("r", "1/1")

    def test_rules_run_without_bot_services_or_storage(self):
        project_root = Path(__file__).resolve().parents[1]
        script = """
import random
import sys
sys.path.insert(0, sys.argv[1])
from nyar_bot.dice.expression import roll_expression
from nyar_bot.dice.requests import parse_check_request
from nyar_bot.dice.checks import roll_d100_check
assert roll_expression('2d1+3').results[0].total == 5
request = parse_check_request('侦查', [{'name': '调查员', 'attributes': {'侦查': 60}}])
assert roll_d100_check(request, random.Random(0)).target_value == 60
for module in sys.modules:
    assert not module.startswith(('botpy', 'nyar_bot.commands', 'nyar_bot.storage'))
    assert module not in {'nyar_bot.core.services', 'nyar_bot.config', 'nyar_bot.bot'}
"""
        with tempfile.TemporaryDirectory() as directory:
            completed = subprocess.run(
                [sys.executable, '-I', '-B', '-c', script, str(project_root)],
                cwd=directory,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_sanity_calculation_does_not_mutate_input_card(self):
        card = {
            'card_id': 'card-1',
            'name': '调查员',
            'attributes': {'理智': 60, '侦查': 70},
        }
        before = copy.deepcopy(card)
        request = parse_sanity_request('调查员 1/1d4', [card])
        result = roll_sanity_check(request, SequenceRng([80, 3]))
        self.assertEqual(result.new_sanity_value, 57)
        self.assertEqual(card, before)
        invalid = parse_sanity_request('调查员 1/-1', [card])
        with self.assertRaises(DiceError):
            roll_sanity_check(invalid, SequenceRng([80]))
        self.assertEqual(card, before)
