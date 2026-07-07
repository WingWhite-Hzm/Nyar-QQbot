import random
import tempfile
import unittest
from pathlib import Path

from nyar_bot.commands.dice import (
    DiceError,
    handle_dice,
    parse_roll_request,
    roll_bonus_penalty,
    roll_expression,
)
from nyar_bot.core.context import MessageContext
from nyar_bot.core.reply_templates import ReplyTemplates
from nyar_bot.core.services import CommandServices
from nyar_bot.storage.character_card_store import CharacterCardStore
from nyar_bot.storage.group_store import GroupStore
from nyar_bot.storage.message_recorder import MessageRecorder
from nyar_bot.storage.user_store import UserStore


class SequenceRng:
    def __init__(self, values):
        self.values = iter(values)

    def randint(self, start, end):
        return next(self.values)


def make_context(content: str, chat_type: str = "private") -> MessageContext:
    chat_id = "user-1" if chat_type == "private" else "group-1"
    return MessageContext(
        chat_type=chat_type,
        event_type="test",
        chat_id=chat_id,
        private_id=chat_id if chat_type == "private" else "",
        group_id=chat_id if chat_type == "group" else "",
        user_id="user-1" if chat_type == "private" else "member-1",
        content=content,
        clean_content=content,
        message_id="message-1",
    )


class DiceCommandTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        directory = Path(self.temp_directory.name)
        self.recorder = MessageRecorder(
            UserStore(directory / "users.json"),
            GroupStore(directory / "groups.json"),
            CharacterCardStore(directory / "character_cards.json"),
        )
        self.services = CommandServices(self.recorder)

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_multi_roll(self):
        result = roll_expression("3#d1", rng=random.Random(0))

        self.assertEqual(result.repeat_count, 3)
        self.assertEqual([single.total for single in result.results], [1, 1, 1])

    def test_uses_attributes_in_expression(self):
        result = roll_expression(
            "侦查+1d1",
            rng=random.Random(0),
            attributes={"侦查": 60},
        )

        self.assertEqual(result.results[0].total, 61)
        self.assertEqual(result.results[0].attribute_details, ["侦查=60"])

    def test_uses_attribute_aliases_in_expression(self):
        result = roll_expression(
            "san+1d1",
            rng=random.Random(0),
            attributes={"理智": 70},
        )

        self.assertEqual(result.results[0].total, 71)
        self.assertEqual(result.results[0].attribute_details, ["理智=70"])

    def test_context_dice_uses_current_character_card_attributes(self):
        context = make_context(".r 侦查+1d1")
        self.recorder.record(context)
        self.recorder.save_attributes(context, {"侦查": 60}, card_name="调查员")

        actions = handle_dice(context, self.services)

        self.assertIn("调查员", actions[0].content)
        self.assertIn("侦查=60", actions[0].content)
        self.assertIn("61", actions[0].content)

    def test_splits_reason_after_longest_valid_expression(self):
        request = parse_roll_request("r", "100 + 3 * 2 天气不错", {})

        self.assertEqual(request.expression, "100 + 3 * 2")
        self.assertEqual(request.reason, "天气不错")

    def test_bonus_and_penalty_choose_correct_percentile(self):
        bonus = roll_bonus_penalty("b", SequenceRng([0, 9, 0]))
        penalty = roll_bonus_penalty("p", SequenceRng([0, 9, 0]))

        self.assertEqual(bonus.total, 90)
        self.assertEqual(penalty.total, 100)

    def test_zero_division_is_reported_as_dice_error(self):
        with self.assertRaisesRegex(DiceError, "不能除以 0"):
            parse_roll_request("r", "1/0", {})

    def test_hidden_roll_uses_member_openid_as_private_target(self):
        context = make_context(".rh d1", "group")
        self.recorder.record(context)

        actions = handle_dice(context, self.services)

        self.assertEqual(actions[0].type, "send_text")
        self.assertEqual(actions[0].target_id, "member-1")
        self.assertEqual(actions[1].type, "reply_text")

    def test_reply_template_can_be_overridden(self):
        context = make_context(".r d1")
        self.recorder.record(context)
        services = CommandServices(
            self.recorder,
            reply_templates=ReplyTemplates(
                overrides={"dice.single": "自定义:{name}:{total}"}
            ),
        )

        actions = handle_dice(context, services)

        self.assertTrue(actions[0].content.startswith("自定义:"))


if __name__ == "__main__":
    unittest.main()
