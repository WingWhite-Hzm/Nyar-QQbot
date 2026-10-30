import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nyar_bot.commands.dice import (
    format_check_result,
    format_opposed_result,
    format_sanity_result,
    handle_dice,
)
from nyar_bot.core.context import MessageContext
from nyar_bot.core.reply_templates import ReplyTemplates
from nyar_bot.core.services import CommandServices
from nyar_bot.dice.checks import roll_opposed_check, roll_sanity_check
from nyar_bot.dice.models import CheckRequest, CheckResult
from nyar_bot.dice.requests import parse_opposed_request, parse_sanity_request
from nyar_bot.storage.character_card_store import CharacterCardStore
from nyar_bot.storage.group_store import GroupStore
from nyar_bot.storage.message_recorder import MessageRecorder
from nyar_bot.storage.user_store import UserStore


class SequenceRng:
    def __init__(self, values):
        self.values = iter(values)

    def randint(self, start, end):
        return next(self.values)


def make_context(
    content: str,
    chat_type: str = "private",
    user_id: str | None = None,
) -> MessageContext:
    chat_id = "user-1" if chat_type == "private" else "group-1"
    resolved_user_id = user_id or ("user-1" if chat_type == "private" else "member-1")
    return MessageContext(
        chat_type=chat_type,
        event_type="test",
        chat_id=chat_id,
        private_id=chat_id if chat_type == "private" else "",
        group_id=chat_id if chat_type == "group" else "",
        user_id=resolved_user_id,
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
        self.reply_templates_path = directory / "reply_templates.json"
        self.services = CommandServices(
            self.recorder,
            reply_templates=ReplyTemplates(file_path=self.reply_templates_path),
        )

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_plain_roll_no_longer_uses_attributes_in_expression(self):
        context = make_context(".r 侦查+1d1")
        self.recorder.record(context)
        self.recorder.save_attributes(context, {"侦查": 60}, card_name="调查员")

        actions = handle_dice(context, self.services)

        self.assertIn("骰子表达式错误", actions[0].content)

    def test_plain_roll_name_prefers_nickname_then_first_owned_scope_card(self):
        other_context = make_context(".r d1", "group", user_id="member-2")
        own_context = make_context(".r d1", "group", user_id="member-1")
        self.recorder.save_attributes(
            other_context,
            {"侦查": 20},
            card_name="别人的卡",
        )
        self.recorder.save_attributes(
            own_context,
            {"侦查": 70},
            card_name="自己的第零张卡",
        )
        self.recorder.save_attributes(
            own_context,
            {"力量": 50},
            card_name="自己的第二张卡",
        )

        card_actions = handle_dice(own_context, self.services)

        self.assertIn("<自己的第零张卡>", card_actions[0].content)
        self.assertNotIn("别人的卡", card_actions[0].content)

        self.recorder.group_store.set_member_nickname(
            "group-1",
            "member-1",
            "本群昵称",
        )
        nickname_actions = handle_dice(own_context, self.services)

        self.assertIn("<本群昵称>", nickname_actions[0].content)
        self.assertNotIn("自己的第零张卡", nickname_actions[0].content)

    def test_rd_uses_current_character_card_attributes(self):
        context = make_context(".rd 侦查+20")
        self.recorder.record(context)
        self.recorder.save_attributes(context, {"侦查": 60}, card_name="调查员")

        actions = handle_dice(context, self.services)

        self.assertIn("调查员", actions[0].content)
        self.assertIn("侦查=60", actions[0].content)
        self.assertIn("D100=", actions[0].content)
        self.assertIn("/80", actions[0].content)

    def test_rd_defaults_to_only_owned_card_in_current_scope(self):
        other_context = make_context(".rd 侦查", "group", user_id="member-2")
        own_context = make_context(".rd 侦查", "group", user_id="member-1")
        self.recorder.record(other_context)
        self.recorder.record(own_context)
        self.recorder.save_attributes(other_context, {"侦查": 20}, card_name="别人的卡")
        self.recorder.save_attributes(own_context, {"侦查": 70}, card_name="自己的卡")

        actions = handle_dice(own_context, self.services)

        self.assertIn("自己的卡", actions[0].content)
        self.assertIn("侦查=70", actions[0].content)
        self.assertNotIn("别人的卡", actions[0].content)

    def test_rd_can_use_card_name_and_attribute_alias(self):
        context = make_context(".rd 调查员 san")
        self.recorder.record(context)
        self.recorder.save_attributes(context, {"力量": 40}, card_name="其他")
        self.recorder.save_attributes(context, {"理智": 70}, card_name="调查员")

        actions = handle_dice(context, self.services)

        self.assertIn("调查员", actions[0].content)
        self.assertIn("理智=70", actions[0].content)

    def test_rd_all_checks_every_accessible_card_and_reports_missing_attribute(self):
        first_context = make_context(".rd @all 侦查", "group", user_id="member-1")
        second_context = make_context(".rd @all 侦查", "group", user_id="member-2")
        missing_context = make_context(".rd @all 侦查", "group", user_id="member-3")
        self.recorder.record(first_context)
        self.recorder.record(second_context)
        self.recorder.record(missing_context)
        self.recorder.save_attributes(first_context, {"侦查": 60}, card_name="第一张")
        self.recorder.save_attributes(second_context, {"侦查": 70}, card_name="第二张")
        self.recorder.save_attributes(missing_context, {"力量": 40}, card_name="缺失卡")

        with patch("nyar_bot.commands.dice.random.Random", return_value=SequenceRng([30, 80])):
            actions = handle_dice(first_context, self.services)

        content = actions[0].content
        self.assertIn("批量检定：侦查", content)
        self.assertIn("<第一张>", content)
        self.assertIn("D100=30/60", content)
        self.assertIn("<第二张>", content)
        self.assertIn("D100=80/70", content)
        self.assertIn("<缺失卡>：未找到属性：侦查", content)

    def test_sanity_check_success_reduces_success_loss(self):
        context = make_context(".sc 调查员 1/1D4")
        self.recorder.record(context)
        self.recorder.save_attributes(context, {"理智": 60}, card_name="调查员")

        with patch("nyar_bot.commands.dice.random.Random", return_value=SequenceRng([30])):
            actions = handle_dice(context, self.services)

        self.assertIn("理智 60 -> 59", actions[0].content)
        self.assertEqual(self.recorder.get_attributes(context)["理智"], 59)

    def test_sanity_check_failure_reduces_failure_loss(self):
        context = make_context(".sc 调查员 1/1D4")
        self.recorder.record(context)
        self.recorder.save_attributes(context, {"理智": 60}, card_name="调查员")

        with patch("nyar_bot.commands.dice.random.Random", return_value=SequenceRng([80, 3])):
            actions = handle_dice(context, self.services)

        self.assertIn("理智 60 -> 57", actions[0].content)
        self.assertIn("减少 3", actions[0].content)
        self.assertEqual(self.recorder.get_attributes(context)["理智"], 57)

    def test_sanity_check_uses_default_owned_card(self):
        other_context = make_context(".sc 1/2", "group", user_id="member-2")
        own_context = make_context(".sc 1/2", "group", user_id="member-1")
        self.recorder.record(other_context)
        self.recorder.record(own_context)
        self.recorder.save_attributes(other_context, {"理智": 20}, card_name="别人的卡")
        self.recorder.save_attributes(own_context, {"理智": 70}, card_name="自己的卡")

        with patch("nyar_bot.commands.dice.random.Random", return_value=SequenceRng([30])):
            actions = handle_dice(own_context, self.services)

        self.assertIn("自己的卡", actions[0].content)
        self.assertIn("理智 70 -> 69", actions[0].content)
        cards = self.recorder.get_accessible_character_cards(own_context)
        self.assertEqual(cards[0]["attributes"]["理智"], 20)
        self.assertEqual(cards[1]["attributes"]["理智"], 69)

    def test_sanity_check_all_updates_every_accessible_card(self):
        first_context = make_context(".sc @all 1/2", "group", user_id="member-1")
        second_context = make_context(".sc @all 1/2", "group", user_id="member-2")
        self.recorder.record(first_context)
        self.recorder.record(second_context)
        self.recorder.save_attributes(first_context, {"理智": 60}, card_name="第一张")
        self.recorder.save_attributes(second_context, {"理智": 70}, card_name="第二张")

        with patch("nyar_bot.commands.dice.random.Random", return_value=SequenceRng([30, 80])):
            actions = handle_dice(first_context, self.services)

        content = actions[0].content
        self.assertIn("批量理智检定", content)
        self.assertIn("<第一张>", content)
        self.assertIn("理智 60 -> 59", content)
        self.assertIn("<第二张>", content)
        self.assertIn("理智 70 -> 68", content)
        cards = self.recorder.get_accessible_character_cards(first_context)
        self.assertEqual(cards[0]["attributes"]["理智"], 59)
        self.assertEqual(cards[1]["attributes"]["理智"], 68)

    def test_sanity_check_all_reports_missing_sanity_without_stopping(self):
        first_context = make_context(".sc @all 1/2", "group", user_id="member-1")
        missing_context = make_context(".sc @all 1/2", "group", user_id="member-2")
        self.recorder.record(first_context)
        self.recorder.record(missing_context)
        self.recorder.save_attributes(first_context, {"理智": 60}, card_name="第一张")
        self.recorder.save_attributes(missing_context, {"侦查": 50}, card_name="缺失卡")

        with patch("nyar_bot.commands.dice.random.Random", return_value=SequenceRng([30])):
            actions = handle_dice(first_context, self.services)

        content = actions[0].content
        self.assertIn("理智 60 -> 59", content)
        self.assertIn("<缺失卡>：未找到理智属性", content)

    def test_sanity_check_rejects_missing_sanity_and_bad_loss_format(self):
        context = make_context(".sc 调查员 1/2")
        self.recorder.record(context)
        self.recorder.save_attributes(context, {"侦查": 60}, card_name="调查员")

        missing_actions = handle_dice(context, self.services)
        self.assertIn("未找到理智属性", missing_actions[0].content)

        bad_actions = handle_dice(make_context(".sc 调查员 1/2/3"), self.services)
        self.assertIn("理智减值格式应为", bad_actions[0].content)

    def test_sanity_reply_template_can_be_overridden(self):
        request = parse_sanity_request(
            "调查员 1/1D4",
            [{"name": "调查员", "attributes": {"理智": 60}}],
        )
        result = roll_sanity_check(request, SequenceRng([30]))
        services = CommandServices(
            self.recorder,
            reply_templates=ReplyTemplates(
                file_path=self.reply_templates_path,
                overrides={"dice.sanity.success": "SAN:{name}:{old_value}->{new_value}:{loss}"}
            ),
        )

        reply = format_sanity_result(result, services)

        self.assertEqual(reply, "SAN:调查员:60->59:1")

    def test_opposed_reply_template_can_be_overridden(self):
        request = parse_opposed_request("60 60")
        result = roll_opposed_check(request, SequenceRng([30, 50]))
        services = CommandServices(
            self.recorder,
            reply_templates=ReplyTemplates(
                file_path=self.reply_templates_path,
                overrides={
                    "dice.opposed.success": "对抗自定义:{winner}:{a_roll}:{b_roll}"
                }
            ),
        )

        reply = format_opposed_result(result, services)

        self.assertEqual(reply, "对抗自定义:A:30:50")

    def test_opposed_command_reports_usage_error(self):
        actions = handle_dice(make_context(".rc 60"), self.services)

        self.assertIn("对抗骰格式错误", actions[0].content)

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
                file_path=self.reply_templates_path,
                overrides={"dice.single": "自定义:{name}:{total}"}
            ),
        )

        actions = handle_dice(context, services)

        self.assertTrue(actions[0].content.startswith("自定义:"))

    def test_check_reply_template_can_be_overridden_by_success_level(self):
        request = CheckRequest(
            card_name="调查员",
            attribute_name="侦查",
            attribute_value=60,
            modifier="+20",
        )
        result = CheckResult(
            request=request,
            roll=40,
            success_level="困难成功",
            details="侦查=60；目标=60+20=80",
            target_expression="60+20",
            target_value=80,
        )
        services = CommandServices(
            self.recorder,
            reply_templates=ReplyTemplates(
                file_path=self.reply_templates_path,
                overrides={
                    "dice.check.hard_success": "检定自定义:{name}:{attribute}:{target}"
                }
            ),
        )

        reply = format_check_result(result, services)

        self.assertEqual(reply, "检定自定义:调查员:侦查:80")

    def test_check_reply_template_keeps_generic_override_compatible(self):
        request = CheckRequest(
            card_name="调查员",
            attribute_name="侦查",
            attribute_value=60,
            modifier="",
        )
        result = CheckResult(
            request=request,
            roll=55,
            success_level="成功",
            details="侦查=60",
            target_expression="60",
            target_value=60,
        )
        services = CommandServices(
            self.recorder,
            reply_templates=ReplyTemplates(
                file_path=self.reply_templates_path,
                overrides={"dice.check": "旧模板仍可用:{name}:{success_level}"}
            ),
        )

        reply = format_check_result(result, services)

        self.assertEqual(reply, "旧模板仍可用:调查员:成功")


if __name__ == "__main__":
    unittest.main()
