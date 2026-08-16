import tempfile
import unittest
from pathlib import Path

from nyar_bot.commands.attributes import calculate_attribute_delta, handle_attribute_command
from nyar_bot.core.context import MessageContext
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


def make_context(
    content: str,
    chat_type: str = "private",
    user_id: str = "user-1",
    group_id: str = "group-1",
) -> MessageContext:
    chat_id = user_id if chat_type == "private" else group_id
    return MessageContext(
        chat_type=chat_type,
        event_type="test",
        chat_id=chat_id,
        private_id=chat_id if chat_type == "private" else "",
        group_id=group_id if chat_type == "group" else "",
        user_id=user_id,
        content=content,
        clean_content=content,
        message_id=f"message-{chat_type}-{user_id}",
    )


class AttributeCommandTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        directory = Path(self.temp_directory.name)
        self.recorder = MessageRecorder(
            UserStore(directory / "users.json"),
            GroupStore(directory / "groups.json"),
            CharacterCardStore(directory / "character_cards.json"),
        )
        self.context = make_context(".st 调查员-侦查60力量50")
        self.recorder.record(self.context)
        self.services = CommandServices(self.recorder)

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_sets_and_shows_attributes(self):
        actions = handle_attribute_command(self.context, self.services)

        self.assertIn("侦查=60", actions[0].content)
        self.assertEqual(
            self.recorder.get_attributes(self.context),
            {"侦查": 60, "力量": 50},
        )

        show_actions = handle_attribute_command(
            make_context(".st show 调查员 侦查"),
            self.services,
        )
        self.assertIn("侦查=60", show_actions[0].content)

    def test_add_changes_named_character_attribute(self):
        handle_attribute_command(self.context, self.services)

        actions = handle_attribute_command(
            make_context(".add 调查员 侦查 +5"),
            self.services,
        )

        self.assertIn("侦查", actions[0].content)
        self.assertIn("60 -> 65", actions[0].content)
        self.assertEqual(self.recorder.get_attributes(self.context)["侦查"], 65)

    def test_add_uses_first_card_in_current_chat_when_role_name_is_empty(self):
        other_context = make_context(
            ".st 别人的卡-侦查20",
            chat_type="group",
            user_id="user-2",
        )
        own_context = make_context(
            ".st 自己的卡-侦查70",
            chat_type="group",
            user_id="user-1",
        )
        self.recorder.record(other_context)
        self.recorder.record(own_context)
        handle_attribute_command(other_context, self.services)
        handle_attribute_command(own_context, self.services)

        actions = handle_attribute_command(
            make_context(".add 侦查 -10", chat_type="group", user_id="user-1"),
            self.services,
        )

        self.assertIn("别人的卡", actions[0].content)
        self.assertIn("20 -> 10", actions[0].content)
        cards = self.recorder.get_accessible_character_cards(own_context)
        self.assertEqual(cards[0]["attributes"]["侦查"], 10)
        self.assertEqual(cards[1]["attributes"]["侦查"], 70)

    def test_group_member_can_add_to_other_users_card_in_current_group(self):
        owner_context = make_context(
            ".st 群卡-侦查70",
            chat_type="group",
            user_id="user-1",
        )
        other_context = make_context(
            ".add 群卡 侦查 +5",
            chat_type="group",
            user_id="user-2",
        )
        self.recorder.record(owner_context)
        self.recorder.record(other_context)
        handle_attribute_command(owner_context, self.services)

        actions = handle_attribute_command(other_context, self.services)

        self.assertIn("70 -> 75", actions[0].content)
        card = self.recorder.get_current_character_card(owner_context)
        self.assertEqual(card["attributes"]["侦查"], 75)

    def test_add_reports_missing_attribute(self):
        handle_attribute_command(self.context, self.services)

        actions = handle_attribute_command(
            make_context(".add 调查员 敏捷 +5"),
            self.services,
        )

        self.assertIn("未找到属性：敏捷", actions[0].content)

    def test_attribute_delta_supports_negative_dice_expression(self):
        delta, detail = calculate_attribute_delta("-2D3", SequenceRng([2, 3]))

        self.assertEqual(delta, -5)
        self.assertIn("2d3=[2, 3]=5", detail)
        self.assertIn("计算=-5", detail)

    def test_attribute_delta_rejects_hash_and_non_positive_dice_operands(self):
        with self.assertRaisesRegex(ValueError, "不支持 #"):
            calculate_attribute_delta("#1")

        with self.assertRaisesRegex(ValueError, "骰子数量至少为 1"):
            calculate_attribute_delta("0D3")

        with self.assertRaisesRegex(ValueError, "骰子面数至少为 1"):
            calculate_attribute_delta("2D0")

    def test_lists_accessible_character_cards(self):
        handle_attribute_command(self.context, self.services)
        handle_attribute_command(make_context(".st 备用卡-力量40"), self.services)

        actions = handle_attribute_command(make_context(".st list"), self.services)

        self.assertIn("当前可访问角色卡", actions[0].content)
        self.assertIn("1. 调查员", actions[0].content)
        self.assertIn("2. 备用卡", actions[0].content)
        self.assertIn("card_id=", actions[0].content)

    def test_show_requires_character_selector(self):
        actions = handle_attribute_command(make_context(".st show"), self.services)

        self.assertIn("角色卡查看格式", actions[0].content)

    def test_show_named_character_can_return_full_card(self):
        handle_attribute_command(self.context, self.services)

        actions = handle_attribute_command(make_context(".st show 调查员"), self.services)

        self.assertIn("侦查=60", actions[0].content)
        self.assertIn("力量=50", actions[0].content)

    def test_show_all_requires_attribute_and_marks_missing_values(self):
        handle_attribute_command(self.context, self.services)
        handle_attribute_command(make_context(".st 备用卡-力量40"), self.services)

        missing_actions = handle_attribute_command(make_context(".st show @all"), self.services)
        self.assertIn("必须指定一个属性名", missing_actions[0].content)

        actions = handle_attribute_command(make_context(".st show @all 侦查"), self.services)

        self.assertIn("调查员：侦查=60", actions[0].content)
        self.assertIn("备用卡：未录入 侦查", actions[0].content)

    def test_show_duplicate_character_name_requires_list_selector(self):
        handle_attribute_command(make_context(".st 同名-力量40"), self.services)
        handle_attribute_command(make_context(".st 同名-敏捷50"), self.services)

        actions = handle_attribute_command(make_context(".st show 同名"), self.services)

        self.assertIn("对应多张角色卡", actions[0].content)

    def test_deletes_specified_character_card_and_clears_remaining_cards(self):
        handle_attribute_command(self.context, self.services)
        handle_attribute_command(make_context(".st 备用卡-力量40"), self.services)

        del_actions = handle_attribute_command(make_context(".st del 调查员"), self.services)

        self.assertIn("已删除 1 张角色卡", del_actions[0].content)
        cards = self.recorder.get_accessible_character_cards(self.context)
        self.assertEqual([card["name"] for card in cards], ["备用卡"])

        handle_attribute_command(make_context(".st clr"), self.services)
        self.assertEqual(
            self.recorder.get_accessible_character_cards(self.context),
            [],
        )
        self.assertEqual(self.recorder.get_attributes(self.context), {})

    def test_legacy_space_separated_import_is_rejected(self):
        context = make_context(".st 侦查60 力量50")
        self.recorder.record(context)

        actions = handle_attribute_command(context, self.services)

        self.assertIn("角色卡导入格式错误", actions[0].content)
        self.assertEqual(self.recorder.get_accessible_character_cards(context), [])

    def test_nameless_import_uses_current_nickname_as_card_name(self):
        context = make_context(".st 力量40str40敏捷50dex50")
        self.recorder.record(context)
        self.recorder.user_store.set_nickname("user-1", "昵称调查员")

        actions = handle_attribute_command(context, self.services)
        card = self.recorder.get_current_character_card(context)

        self.assertIn("昵称调查员", actions[0].content)
        self.assertEqual(card["name"], "昵称调查员")
        self.assertEqual(
            card["attributes"],
            {"力量": 40, "敏捷": 50},
        )

    def test_named_coc7_card_command_creates_independent_card(self):
        context = make_context(
            ".st 压力马斯·克劳利-力量40str40敏捷50dex50san值70理智值70mp16魔法16"
        )
        self.recorder.record(context)

        actions = handle_attribute_command(context, self.services)
        card = self.recorder.get_current_character_card(context)

        self.assertIn("压力马斯·克劳利", actions[0].content)
        self.assertEqual(card["name"], "压力马斯·克劳利")
        self.assertEqual(card["scope"], "private")
        self.assertEqual(
            card["attributes"],
            {
                "力量": 40,
                "敏捷": 50,
                "理智": 70,
                "魔法": 16,
            },
        )

        show_actions = handle_attribute_command(
            make_context(".st show 压力马斯·克劳利 san"),
            self.services,
        )
        self.assertIn("理智=70", show_actions[0].content)

    def test_same_character_name_can_create_multiple_cards(self):
        self.recorder.record(make_context(".st 同名-力量40"))
        handle_attribute_command(make_context(".st 同名-力量40"), self.services)
        handle_attribute_command(make_context(".st 同名-敏捷50"), self.services)

        cards = self.recorder.get_accessible_character_cards(make_context(".st show"))

        self.assertEqual(len(cards), 2)
        self.assertEqual([card["name"] for card in cards], ["同名", "同名"])
        self.assertEqual(cards[0]["attributes"], {"力量": 40})

        ambiguous_actions = handle_attribute_command(
            make_context(".st del 同名"),
            self.services,
        )
        self.assertIn("对应多张角色卡", ambiguous_actions[0].content)

        indexed_actions = handle_attribute_command(
            make_context(".st del 1"),
            self.services,
        )
        self.assertIn("已删除 1 张角色卡", indexed_actions[0].content)
        cards = self.recorder.get_accessible_character_cards(make_context(".st show"))
        self.assertEqual([card["attributes"] for card in cards], [{"敏捷": 50}])

    def test_group_member_can_delete_other_users_card_in_current_group(self):
        owner_context = make_context(
            ".st 群卡-侦查70",
            chat_type="group",
            user_id="user-1",
        )
        other_context = make_context(
            ".st del 群卡",
            chat_type="group",
            user_id="user-2",
        )
        self.recorder.record(owner_context)
        self.recorder.record(other_context)
        handle_attribute_command(owner_context, self.services)

        actions = handle_attribute_command(other_context, self.services)

        self.assertIn("已删除 1 张角色卡", actions[0].content)
        cards = self.recorder.get_accessible_character_cards(owner_context)
        self.assertEqual(cards, [])
        self.assertEqual(
            self.recorder.user_store.list_character_card_ids("user-1", "group-1"),
            [],
        )
        self.assertEqual(
            self.recorder.group_store.list_character_card_ids("group-1"),
            [],
        )

    def test_other_group_cannot_add_or_delete_card_outside_current_chat(self):
        owner_context = make_context(
            ".st 群卡-侦查70",
            chat_type="group",
            user_id="user-1",
            group_id="group-1",
        )
        other_group_context = make_context(
            ".add 群卡 侦查 +5",
            chat_type="group",
            user_id="user-2",
            group_id="group-2",
        )
        self.recorder.record(owner_context)
        self.recorder.record(other_group_context)
        handle_attribute_command(owner_context, self.services)

        add_actions = handle_attribute_command(other_group_context, self.services)
        del_actions = handle_attribute_command(
            make_context(
                ".st del 群卡",
                chat_type="group",
                user_id="user-2",
                group_id="group-2",
            ),
            self.services,
        )

        self.assertIn("未找到角色卡", add_actions[0].content)
        self.assertIn("已删除 0 张角色卡", del_actions[0].content)
        self.assertIn("未找到", del_actions[0].content)
        card = self.recorder.get_current_character_card(owner_context)
        self.assertEqual(card["attributes"]["侦查"], 70)

    def test_group_card_is_accessible_in_group_and_owner_private_chat(self):
        owner_group_context = make_context(
            ".st 群卡-侦查70",
            chat_type="group",
            user_id="user-1",
        )
        other_group_context = make_context(
            ".st show 群卡 侦查",
            chat_type="group",
            user_id="user-2",
        )
        owner_private_context = make_context(".st show 群卡 侦查", user_id="user-1")
        other_private_context = make_context(".st show 群卡 侦查", user_id="user-2")
        self.recorder.record(owner_group_context)

        handle_attribute_command(owner_group_context, self.services)
        card = self.recorder.get_current_character_card(owner_group_context)
        card_id = card["card_id"]

        self.assertIn(
            "侦查=70",
            handle_attribute_command(other_group_context, self.services)[0].content,
        )
        self.assertIn(
            "侦查=70",
            handle_attribute_command(owner_private_context, self.services)[0].content,
        )
        self.assertIn(
            "当前没有可查看的角色卡",
            handle_attribute_command(other_private_context, self.services)[0].content,
        )
        self.assertEqual(
            self.recorder.user_store.list_character_card_ids("user-1", "group-1"),
            [card_id],
        )
        self.assertEqual(
            self.recorder.group_store.list_character_card_ids("group-1"),
            [card_id],
        )

    def test_private_card_is_not_accessible_from_group(self):
        private_context = make_context(".st 私聊卡-侦查60", user_id="user-1")
        group_context = make_context(
            ".st show 私聊卡 侦查",
            chat_type="group",
            user_id="user-1",
        )
        self.recorder.record(private_context)

        handle_attribute_command(private_context, self.services)

        self.assertIn(
            "当前没有可查看的角色卡",
            handle_attribute_command(group_context, self.services)[0].content,
        )

    def test_private_clear_only_deletes_private_cards(self):
        private_context = make_context(".st 私聊卡-侦查60", user_id="user-1")
        group_context = make_context(
            ".st 群卡-力量40",
            chat_type="group",
            user_id="user-1",
        )
        self.recorder.record(private_context)
        self.recorder.record(group_context)
        handle_attribute_command(private_context, self.services)
        handle_attribute_command(group_context, self.services)

        actions = handle_attribute_command(make_context(".st clr", user_id="user-1"), self.services)

        self.assertIn("1 张角色卡", actions[0].content)
        cards = self.recorder.get_accessible_character_cards(private_context)
        self.assertEqual([card["name"] for card in cards], ["群卡"])

    def test_group_clear_only_deletes_current_users_cards_in_this_group(self):
        first_context = make_context(
            ".st 第一张-侦查60",
            chat_type="group",
            user_id="user-1",
        )
        second_context = make_context(
            ".st 第二张-力量40",
            chat_type="group",
            user_id="user-2",
        )
        self.recorder.record(first_context)
        self.recorder.record(second_context)
        handle_attribute_command(first_context, self.services)
        handle_attribute_command(second_context, self.services)

        actions = handle_attribute_command(
            make_context(".st clr", chat_type="group", user_id="user-1"),
            self.services,
        )

        self.assertIn("1 张角色卡", actions[0].content)
        cards = self.recorder.get_accessible_character_cards(first_context)
        self.assertEqual([card["name"] for card in cards], ["第二张"])
        self.assertEqual(
            self.recorder.user_store.list_character_card_ids("user-1", "group-1"),
            [],
        )


if __name__ == "__main__":
    unittest.main()
