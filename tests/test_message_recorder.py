import tempfile
import unittest
from pathlib import Path

from nyar_bot.core.context import MessageContext
from nyar_bot.storage.group_store import GroupStore
from nyar_bot.storage.message_recorder import MessageRecorder
from nyar_bot.storage.user_store import UserStore


class MessageRecorderTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        directory = Path(self.temp_directory.name)
        self.user_store = UserStore(directory / "users.json")
        self.group_store = GroupStore(directory / "groups.json")
        self.recorder = MessageRecorder(self.user_store, self.group_store)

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


if __name__ == "__main__":
    unittest.main()
