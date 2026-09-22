import tempfile
import unittest
from pathlib import Path

from nyar_bot.ai.chat_state import AiChatStateStore, AiChatTrigger, chat_domain_key
from nyar_bot.core.context import MessageContext


def make_context(
    content: str = "普通消息",
    *,
    chat_type: str = "private",
    is_at: bool = False,
) -> MessageContext:
    if chat_type == "group":
        return MessageContext(
            chat_type="group",
            event_type="group_message_create",
            chat_id="group-1",
            group_id="group-1",
            user_id="member-1",
            content=content,
            clean_content=content,
            message_id="message-1",
            is_at=is_at,
        )
    return MessageContext(
        chat_type="private",
        event_type="c2c_message_create",
        chat_id="user-1",
        private_id="user-1",
        user_id="user-1",
        content=content,
        clean_content=content,
        message_id="message-1",
    )


class AiChatStateTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.path = Path(self.temp_directory.name) / "state.json"

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_domain_key_distinguishes_private_and_group_scope(self):
        self.assertEqual(chat_domain_key(make_context()), "private:user:user-1")
        self.assertEqual(
            chat_domain_key(make_context(chat_type="group")),
            "group:group-1",
        )

    def test_chat_state_defaults_to_off_and_can_be_persisted(self):
        context = make_context(chat_type="group")
        store = AiChatStateStore(self.path)

        initial = store.snapshot(context)
        self.assertEqual((initial.enabled, initial.revision), (False, 0))

        store.set_enabled(context, True)
        enabled = store.snapshot(context)
        self.assertEqual((enabled.enabled, enabled.revision), (True, 1))
        store.set_enabled(context, False)
        disabled = store.snapshot(context)
        self.assertEqual((disabled.enabled, disabled.revision), (False, 2))
        store.set_enabled(context, True)
        reloaded_store = AiChatStateStore(self.path)

        self.assertTrue(reloaded_store.is_enabled(context))
        self.assertEqual(reloaded_store.snapshot(context).revision, 3)

    def test_private_chat_triggers_all_non_command_messages_when_enabled(self):
        context = make_context("你好")
        store = AiChatStateStore(self.path)
        store.set_enabled(context, True)
        trigger = AiChatTrigger(store)

        self.assertTrue(trigger.should_reply(context).should_reply)
        self.assertFalse(trigger.should_reply(make_context(".r 1d20")).should_reply)

    def test_group_chat_triggers_keyword_or_at_when_enabled(self):
        context = make_context(chat_type="group")
        store = AiChatStateStore(self.path)
        store.set_enabled(context, True)
        trigger = AiChatTrigger(store, keywords=("奈亚子",))

        self.assertFalse(
            trigger.should_reply(make_context("普通消息", chat_type="group")).should_reply
        )
        self.assertEqual(
            trigger.should_reply(make_context("奈亚子在吗", chat_type="group")).reason,
            "keyword",
        )
        self.assertEqual(
            trigger.should_reply(
                make_context("在吗", chat_type="group", is_at=True)
            ).reason,
            "group_at",
        )

    def test_disabled_group_does_not_trigger(self):
        store = AiChatStateStore(self.path)
        trigger = AiChatTrigger(store)

        self.assertFalse(
            trigger.should_reply(make_context("奈亚子在吗", chat_type="group")).should_reply
        )


if __name__ == "__main__":
    unittest.main()
