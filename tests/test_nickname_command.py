import tempfile
import unittest
from pathlib import Path

from nyar_bot.commands.nickname import handle_nickname_command
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices
from nyar_bot.storage.group_store import GroupStore
from nyar_bot.storage.message_recorder import MessageRecorder
from nyar_bot.storage.user_store import UserStore


def make_private_context(user_id: str, content: str) -> MessageContext:
    return MessageContext(
        chat_type="private",
        event_type="test",
        chat_id=user_id,
        private_id=user_id,
        user_id=user_id,
        content=content,
        clean_content=content,
        message_id=f"message-{user_id}",
    )


def make_group_context(group_id: str, member_id: str, content: str) -> MessageContext:
    return MessageContext(
        chat_type="group",
        event_type="test",
        chat_id=group_id,
        group_id=group_id,
        user_id=member_id,
        content=content,
        clean_content=content,
        message_id=f"message-{member_id}",
    )


class NicknameCommandTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        directory = Path(self.temp_directory.name)
        self.recorder = MessageRecorder(
            UserStore(directory / "users.json"),
            GroupStore(directory / "groups.json"),
        )
        self.services = CommandServices(self.recorder)

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_private_user_can_set_nickname(self):
        context = make_private_context("user-1", ".nn Alice")
        self.recorder.record(context)

        actions = handle_nickname_command(context, self.services)

        self.assertEqual(actions[0].type, "reply_text")
        self.assertEqual(
            self.recorder.user_store.get_user("user-1")["nickname"],
            "Alice",
        )

    def test_private_nickname_is_unique_ignoring_case(self):
        first = make_private_context("user-1", ".nn Alice")
        second = make_private_context("user-2", ".nn alice")
        self.recorder.record(first)
        self.recorder.record(second)
        handle_nickname_command(first, self.services)

        actions = handle_nickname_command(second, self.services)

        self.assertIn("已经被其他用户使用", actions[0].content)
        self.assertEqual(
            self.recorder.user_store.get_user("user-2")["nickname"],
            "",
        )

    def test_group_member_can_set_group_nickname(self):
        context = make_group_context("group-1", "member-1", ".nn 调查员")
        self.recorder.record(context)

        actions = handle_nickname_command(context, self.services)
        member = self.recorder.group_store.get_member("group-1", "member-1")
        user = self.recorder.user_store.get_user("member-1")

        self.assertIn("本群昵称已修改", actions[0].content)
        self.assertIn("已同步为全局昵称", actions[0].content)
        self.assertEqual(member["nickname"], "调查员")
        self.assertEqual(user["nickname"], "调查员")

    def test_group_nickname_does_not_overwrite_existing_global_nickname(self):
        context = make_group_context("group-1", "member-1", ".nn 本群调查员")
        self.recorder.record(context)
        self.recorder.user_store.set_nickname("member-1", "全局调查员")

        actions = handle_nickname_command(context, self.services)

        self.assertIn("本群昵称已修改", actions[0].content)
        self.assertNotIn("已同步为全局昵称", actions[0].content)
        self.assertEqual(
            self.recorder.user_store.get_user("member-1")["nickname"],
            "全局调查员",
        )

    def test_same_group_nickname_is_unique(self):
        first = make_group_context("group-1", "member-1", ".nn KP")
        second = make_group_context("group-1", "member-2", ".nn kp")
        self.recorder.record(first)
        self.recorder.record(second)
        handle_nickname_command(first, self.services)

        actions = handle_nickname_command(second, self.services)

        self.assertIn("本群其他成员", actions[0].content)

    def test_same_nickname_is_allowed_in_different_groups(self):
        first = make_group_context("group-1", "member-1", ".nn KP")
        second = make_group_context("group-2", "member-2", ".nn KP")
        self.recorder.record(first)
        self.recorder.record(second)
        handle_nickname_command(first, self.services)

        actions = handle_nickname_command(second, self.services)

        self.assertIn("本群昵称已修改", actions[0].content)
        self.assertIn("全局昵称未同步", actions[0].content)
        self.assertEqual(
            self.recorder.user_store.get_user("member-2")["nickname"],
            "",
        )

    def test_nickname_rejects_whitespace(self):
        context = make_private_context("user-1", ".nn Alice Smith")
        self.recorder.record(context)

        actions = handle_nickname_command(context, self.services)

        self.assertIn("不能包含空格", actions[0].content)


if __name__ == "__main__":
    unittest.main()
