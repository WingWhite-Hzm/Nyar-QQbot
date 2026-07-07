import tempfile
import unittest
from pathlib import Path

from nyar_bot.commands.attributes import handle_attribute_command
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices
from nyar_bot.storage.group_store import GroupStore
from nyar_bot.storage.message_recorder import MessageRecorder
from nyar_bot.storage.user_store import UserStore


def make_context(content: str) -> MessageContext:
    return MessageContext(
        chat_type="private",
        event_type="test",
        chat_id="user-1",
        private_id="user-1",
        user_id="user-1",
        content=content,
        clean_content=content,
        message_id="message-1",
    )


class AttributeCommandTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        directory = Path(self.temp_directory.name)
        self.recorder = MessageRecorder(
            UserStore(directory / "users.json"),
            GroupStore(directory / "groups.json"),
        )
        self.context = make_context(".st 侦查60 力量50")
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
            make_context(".st show 侦查"),
            self.services,
        )
        self.assertIn("侦查=60", show_actions[0].content)

    def test_deletes_and_clears_attributes(self):
        handle_attribute_command(self.context, self.services)
        handle_attribute_command(make_context(".st del 力量"), self.services)
        self.assertEqual(self.recorder.get_attributes(self.context), {"侦查": 60})

        handle_attribute_command(make_context(".st clr"), self.services)
        self.assertEqual(self.recorder.get_attributes(self.context), {})

    def test_plus_and_minus_update_existing_attribute(self):
        handle_attribute_command(self.context, self.services)
        handle_attribute_command(make_context(".st 侦查+5 力量-10"), self.services)

        self.assertEqual(
            self.recorder.get_attributes(self.context),
            {"侦查": 65, "力量": 40},
        )


if __name__ == "__main__":
    unittest.main()
