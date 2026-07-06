import tempfile
import unittest
from pathlib import Path

from nyar_bot.commands.admin import handle_admin_command
from nyar_bot.core.context import MessageContext
from nyar_bot.storage.chat_target_store import ChatTargetStore


def make_context(content: str, is_admin: bool = True) -> MessageContext:
    return MessageContext(
        chat_type="private",
        event_type="test",
        chat_id="admin-1",
        private_id="admin-1",
        user_id="admin-1",
        content=content,
        clean_content=content,
        message_id="message-1",
        is_admin=is_admin,
    )


class AdminCommandTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        target_path = Path(self.temp_directory.name) / "chat_targets.json"
        self.target_store = ChatTargetStore(target_path)

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_send_message_to_specific_group(self):
        actions = handle_admin_command(
            make_context(".admin send group group-1 测试消息"),
            self.target_store,
        )

        self.assertIsNotNone(actions)
        self.assertEqual(actions[0].type, "send_text")
        self.assertEqual(actions[0].target_type, "group")
        self.assertEqual(actions[0].target_id, "group-1")
        self.assertEqual(actions[0].content, "测试消息")
        self.assertEqual(actions[-1].type, "reply_text")

    def test_send_message_to_specific_private_user(self):
        actions = handle_admin_command(
            make_context(".admin send private user-1 这是一条 单聊消息"),
            self.target_store,
        )

        self.assertEqual(actions[0].target_type, "private")
        self.assertEqual(actions[0].target_id, "user-1")
        self.assertEqual(actions[0].content, "这是一条 单聊消息")

    def test_non_admin_command_is_silently_rejected(self):
        actions = handle_admin_command(
            make_context(".admin send private user-1 消息", is_admin=False),
            self.target_store,
        )

        self.assertEqual(actions, [])

    def test_group_broadcast_uses_remembered_groups(self):
        self.target_store.remember_target("group", "group-1")
        self.target_store.remember_target("group", "group-2")

        actions = handle_admin_command(
            make_context("/admin broadcast group 今晚八点 开团通知"),
            self.target_store,
        )

        send_actions = [action for action in actions if action.type == "send_text"]
        self.assertEqual(
            [action.target_id for action in send_actions],
            ["group-1", "group-2"],
        )
        self.assertTrue(all(action.content == "今晚八点 开团通知" for action in send_actions))
        self.assertEqual(actions[-1].type, "reply_text")

    def test_private_broadcast_excludes_current_admin(self):
        self.target_store.remember_target("private", "admin-1")
        self.target_store.remember_target("private", "user-1")
        self.target_store.remember_target("private", "user-2")

        actions = handle_admin_command(
            make_context(".admin broadcast private 维护通知"),
            self.target_store,
        )

        send_actions = [action for action in actions if action.type == "send_text"]
        self.assertEqual(
            [action.target_id for action in send_actions],
            ["user-1", "user-2"],
        )

    def test_broadcast_without_targets_returns_explanation(self):
        actions = handle_admin_command(
            make_context(".admin broadcast group 消息"),
            self.target_store,
        )

        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].type, "reply_text")
        self.assertIn("没有可用", actions[0].content)


if __name__ == "__main__":
    unittest.main()
