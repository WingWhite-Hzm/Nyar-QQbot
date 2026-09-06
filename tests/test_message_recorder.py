import tempfile
import unittest
from pathlib import Path

from nyar_bot.core.context import MessageContext
from nyar_bot.storage.character_card_store import CharacterCardStore
from nyar_bot.storage.group_store import GroupStore
from nyar_bot.storage.message_recorder import MessageRecorder
from nyar_bot.storage.user_store import UserStore


class MessageRecorderTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        directory = Path(self.temp_directory.name)
        self.user_store = UserStore(directory / "users.json")
        self.group_store = GroupStore(directory / "groups.json")
        self.character_card_store = CharacterCardStore(
            directory / "character_cards.json"
        )
        self.recorder = MessageRecorder(
            self.user_store,
            self.group_store,
            self.character_card_store,
        )

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_private_message_updates_user_and_preserves_nickname(self):
        self.user_store.set_nickname("user-1", "Alice")
        context = MessageContext(
            chat_type="private",
            event_type="test",
            chat_id="user-1",
            private_id="user-1",
            user_id="user-1",
            content="消息",
            clean_content="消息",
            message_id="message-1",
            message_seq="7",
            timestamp="2026-07-06T12:00:00+08:00",
        )

        self.recorder.record(context)
        user = self.user_store.get_user("user-1")

        self.assertEqual(user["nickname"], "Alice")
        self.assertEqual(user["last_message_id"], "message-1")
        self.assertEqual(user["last_message_seq"], "7")
        self.assertEqual(user["last_message_time"], context.timestamp)
        self.assertEqual(self.recorder.list_targets("private"), ["user-1"])

    def test_group_message_updates_group_and_member(self):
        first_context = MessageContext(
            chat_type="group",
            event_type="test",
            chat_id="group-1",
            group_id="group-1",
            user_id="member-1",
            content="第一条",
            clean_content="第一条",
            message_id="message-1",
            message_seq="8",
            timestamp="2026-07-06T12:01:00+08:00",
        )
        second_context = MessageContext(
            chat_type="group",
            event_type="test",
            chat_id="group-1",
            group_id="group-1",
            user_id="member-2",
            content="第二条",
            clean_content="第二条",
            message_id="message-2",
            message_seq="9",
            timestamp="2026-07-06T12:02:00+08:00",
        )

        self.recorder.record(first_context)
        self.recorder.record(second_context)
        group = self.group_store.get_group("group-1")

        self.assertEqual(group["last_message_id"], "message-2")
        self.assertEqual(group["last_message_seq"], "9")
        self.assertEqual(set(group["members"]), {"member-1", "member-2"})
        self.assertEqual(
            group["members"]["member-1"]["last_message_id"],
            "message-1",
        )
        self.assertEqual(self.recorder.list_targets("group"), ["group-1"])
        self.assertEqual(
            set(self.recorder.list_targets("private")),
            {"member-1", "member-2"},
        )

    def test_group_message_registers_global_user_without_private_message_state(self):
        context = MessageContext(
            chat_type="group",
            event_type="test",
            chat_id="group-1",
            group_id="group-1",
            user_id="member-1",
            content="群聊消息",
            clean_content="群聊消息",
            message_id="message-1",
            message_seq="8",
            timestamp="2026-07-06T12:01:00+08:00",
        )

        self.recorder.record(context)
        user = self.user_store.get_user("member-1")

        self.assertEqual(user["user_openid"], "member-1")
        self.assertEqual(user["nickname"], "")
        self.assertEqual(user["last_message_id"], "")
        self.assertEqual(user["last_message_seq"], "")

    def test_group_display_name_prefers_group_nickname_then_global_nickname(self):
        context = MessageContext(
            chat_type="group",
            event_type="test",
            chat_id="group-1",
            group_id="group-1",
            user_id="member-1",
            content="群聊消息",
            clean_content="群聊消息",
            message_id="message-1",
        )

        self.assertEqual(self.recorder.get_display_name(context), "调查员")
        self.assertEqual(
            self.recorder.get_display_name_info(context),
            {"display_name": "", "display_name_source": "fallback"},
        )

        self.user_store.set_nickname("member-1", "Alice")
        self.assertEqual(self.recorder.get_display_name(context), "Alice")
        self.assertEqual(
            self.recorder.get_display_name_info(context),
            {"display_name": "Alice", "display_name_source": "global_nickname"},
        )

        self.group_store.set_member_nickname("group-1", "member-1", "本群调查员")
        self.assertEqual(self.recorder.get_display_name(context), "本群调查员")
        self.assertEqual(
            self.recorder.get_display_name_info(context),
            {"display_name": "本群调查员", "display_name_source": "group_nickname"},
        )

    def test_reply_name_prefers_nickname_then_first_owned_card_in_group_scope(self):
        own_context = MessageContext(
            chat_type="group",
            event_type="test",
            chat_id="group-1",
            group_id="group-1",
            user_id="member-1",
            content=".r d1",
            clean_content=".r d1",
            message_id="message-1",
        )
        other_context = MessageContext(
            chat_type="group",
            event_type="test",
            chat_id="group-1",
            group_id="group-1",
            user_id="member-2",
            content=".st",
            clean_content=".st",
            message_id="message-2",
        )
        self.recorder.create_character_card(other_context, "别人的卡", {})
        self.recorder.create_character_card(own_context, "自己的第零张卡", {})
        self.recorder.create_character_card(own_context, "自己的第二张卡", {})

        self.assertEqual(
            self.recorder.get_reply_display_name(own_context),
            "自己的第零张卡",
        )

        self.user_store.set_nickname("member-1", "全局昵称")
        self.assertEqual(self.recorder.get_reply_display_name(own_context), "全局昵称")

        self.group_store.set_member_nickname("group-1", "member-1", "本群昵称")
        self.assertEqual(self.recorder.get_reply_display_name(own_context), "本群昵称")

    def test_private_reply_name_uses_only_private_scope_card(self):
        group_context = MessageContext(
            chat_type="group",
            event_type="test",
            chat_id="group-1",
            group_id="group-1",
            user_id="user-1",
            content=".st",
            clean_content=".st",
            message_id="message-1",
        )
        private_context = MessageContext(
            chat_type="private",
            event_type="test",
            chat_id="user-1",
            private_id="user-1",
            user_id="user-1",
            content=".r d1",
            clean_content=".r d1",
            message_id="message-2",
        )
        self.recorder.create_character_card(group_context, "群聊卡", {})
        self.recorder.create_character_card(private_context, "私聊卡", {})

        self.assertEqual(
            self.recorder.get_reply_display_name(private_context),
            "私聊卡",
        )

    def test_user_sign_result_stores_luck_and_image_url(self):
        user = self.user_store.update_sign(
            "user-1",
            "2026-07-08",
            66,
            "https://example.com/sign.jpg",
        )

        self.assertEqual(user["last_sign_date"], "2026-07-08")
        self.assertEqual(user["luck"], 66)
        self.assertEqual(user["last_sign_image_url"], "https://example.com/sign.jpg")


if __name__ == "__main__":
    unittest.main()
