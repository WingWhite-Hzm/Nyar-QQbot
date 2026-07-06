import unittest
from types import SimpleNamespace

from nyar_bot.adapters.qq_message import (
    build_c2c_message_context,
    build_group_message_context,
)
from nyar_bot.core.context import MessageContext
from nyar_bot.core.dispatcher import dispatch_message


def make_message(**overrides):
    """构造测试所需的最小 botpy 消息替身。"""
    values = {
        "content": "  .r 1d1  ",
        "group_openid": "group-1",
        "author": SimpleNamespace(
            member_openid="member-1",
            user_openid="user-1",
        ),
        "id": "message-1",
        "msg_seq": 7,
        "timestamp": "2026-07-06T12:00:00+08:00",
        "attachments": [],
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class MessageContextTest(unittest.TestCase):
    def test_group_message_is_converted_and_dispatched(self):
        context = build_group_message_context(make_message())

        self.assertEqual(context.chat_type, "group")
        self.assertEqual(context.chat_id, "group-1")
        self.assertEqual(context.user_id, "member-1")
        self.assertEqual(context.clean_content, ".r 1d1")
        self.assertEqual(context.user_key(), "group:group-1:user:member-1")
        actions = dispatch_message(context)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0].type, "reply_text")
        self.assertIn("= 1", actions[0].content)

    def test_group_full_message_is_not_marked_as_at(self):
        context = build_group_message_context(
            make_message(),
            event_type="group_message_create",
            is_at=False,
        )

        self.assertEqual(context.event_type, "group_message_create")
        self.assertFalse(context.is_at)
        self.assertFalse(context.is_from_bot)

    def test_c2c_message_is_converted_and_dispatched(self):
        context = build_c2c_message_context(make_message())

        self.assertTrue(context.is_private_chat())
        self.assertEqual(context.chat_id, "user-1")
        self.assertEqual(context.private_id, "user-1")
        actions = dispatch_message(context)
        self.assertEqual(actions[0].content.splitlines()[-1][-1], "1")

    def test_only_configured_private_user_is_admin(self):
        admin_context = build_c2c_message_context(
            make_message(),
            admin_openid="user-1",
        )
        normal_context = build_c2c_message_context(
            make_message(),
            admin_openid="another-user",
        )

        self.assertTrue(admin_context.can_use_admin_command())
        self.assertFalse(normal_context.is_admin)

    def test_attachment_lists_are_not_shared(self):
        first = MessageContext(
            chat_type="private",
            event_type="test",
            chat_id="user-1",
            user_id="user-1",
            content="",
            clean_content="",
            message_id="message-1",
        )
        second = MessageContext(
            chat_type="private",
            event_type="test",
            chat_id="user-2",
            user_id="user-2",
            content="",
            clean_content="",
            message_id="message-2",
        )

        first.attachments.append("image")

        self.assertEqual(second.attachments, [])


if __name__ == "__main__":
    unittest.main()
