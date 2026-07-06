import tempfile
import unittest
from pathlib import Path

from nyar_bot.core.context import MessageContext
from nyar_bot.storage.chat_target_store import ChatTargetStore


class ChatTargetStoreTest(unittest.TestCase):
    def test_remembers_contexts_without_duplicates(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ChatTargetStore(Path(directory) / "targets.json")
            context = MessageContext(
                chat_type="group",
                event_type="test",
                chat_id="group-1",
                group_id="group-1",
                user_id="user-1",
                content="",
                clean_content="",
                message_id="message-1",
            )

            store.remember_context(context)
            store.remember_context(context)

            self.assertEqual(store.get_targets("group"), ["group-1"])
            self.assertEqual(store.get_targets("private"), [])


if __name__ == "__main__":
    unittest.main()
