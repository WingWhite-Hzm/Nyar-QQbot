import asyncio
import tempfile
import unittest
from pathlib import Path

from nyar_bot.ai.chat_state import AiChatStateStore
from nyar_bot.commands.ai import handle_ai_command, handle_ai_command_async
from nyar_bot.config import AiConfig
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices


def make_context(content: str = ".ai") -> MessageContext:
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


class AiCommandTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.state_path = Path(self.temp_directory.name) / "state.json"

    def tearDown(self):
        self.temp_directory.cleanup()

    def make_services(self) -> tuple[CommandServices, AiChatStateStore]:
        state_store = AiChatStateStore(self.state_path)
        return (
            CommandServices(
                ai_config=AiConfig(
                    enabled=True,
                    chat_state_path=str(self.state_path),
                ),
                ai_chat_state_store=state_store,
            ),
            state_store,
        )

    def test_ai_command_requires_enabled_config(self):
        actions = handle_ai_command(make_context(".ai on"), CommandServices())

        self.assertIn("AI 功能尚未启用", actions[0].content)

    def test_ai_command_status_defaults_to_off(self):
        services, _ = self.make_services()

        actions = handle_ai_command(make_context(".ai"), services)

        self.assertIn("关闭", actions[0].content)

    def test_ai_command_can_turn_current_chat_on_and_off(self):
        services, state_store = self.make_services()
        context = make_context(".ai on")

        actions = handle_ai_command(context, services)

        self.assertIn("已开启", actions[0].content)
        self.assertTrue(state_store.is_enabled(context))

        actions = handle_ai_command(make_context(".ai off"), services)

        self.assertIn("已关闭", actions[0].content)
        self.assertFalse(state_store.is_enabled(context))

    def test_ai_command_accepts_async_dispatch_entry(self):
        services, state_store = self.make_services()

        async def run_command():
            return await handle_ai_command_async(make_context(".ai on"), services)

        actions = asyncio.run(run_command())

        self.assertIn("已开启", actions[0].content)
        self.assertTrue(state_store.is_enabled(make_context()))

    def test_ai_command_reports_usage_for_invalid_argument(self):
        services, _ = self.make_services()

        actions = handle_ai_command(make_context(".ai hello"), services)

        self.assertIn("AI 聊天开关用法", actions[0].content)

    def test_non_ai_command_is_ignored(self):
        self.assertIsNone(handle_ai_command(make_context(".a 你好"), CommandServices()))


if __name__ == "__main__":
    unittest.main()
