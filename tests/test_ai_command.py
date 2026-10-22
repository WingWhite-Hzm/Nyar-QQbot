import asyncio
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from nyar_bot.ai.chat_state import AiChatStateStore
from nyar_bot.commands.ai import handle_ai_command
from nyar_bot.config import AiConfig
from nyar_bot.core.context import MessageContext
from nyar_bot.core.reply_templates import ReplyTemplates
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

    def test_dsh_status_distinguishes_window_mode_switch_and_scope(self):
        for group in (False, True):
            for mode, chat_enabled, expected in (
                ("disabled", True, "周期回复未启用"),
                ("excluded", True, "当前聊天未加入周期回复名单"),
                ("enabled", True, "每 30 秒检查并合并"),
                ("enabled", False, "当前聊天已关闭"),
            ):
                with self.subTest(group=group, mode=mode, chat_enabled=chat_enabled):
                    services, state = self.make_services()
                    context = make_context(".ai status")
                    scope = "private:user:user-1"
                    if group:
                        context = replace(context, chat_type="group", chat_id="g", group_id="g")
                        scope = "group:g"
                    state.set_enabled(context, chat_enabled)
                    services.ai_config = AiConfig(
                        enabled=True, backend="dsh", window_reply_enabled=mode != "disabled",
                        window_reply_scope_keys=(scope,) if mode == "enabled" else ("group:other",),
                    )
                    content = handle_ai_command(context, services)[0].content
                    self.assertIn(expected, content)
                    if mode in {"disabled", "excluded"}:
                        self.assertIn("群聊关键词" if group else "私聊逐条回复", content)
                    self.assertNotIn(scope, content)
                    self.assertNotIn("group:other", content)

    def test_dsh_on_reports_window_mode_even_with_custom_switch_template(self):
        services, _ = self.make_services()
        services.ai_config = AiConfig(
            enabled=True, backend="dsh", window_reply_enabled=True,
            window_reply_scope_keys=("private:user:user-1",), window_reply_interval_seconds=12.5,
        )
        services.reply_templates = ReplyTemplates(overrides={"ai.switch.enabled": "已开启"})
        content = handle_ai_command(make_context(".ai on"), services)[0].content
        self.assertTrue(content.startswith("已开启\n"))
        self.assertIn("每 12.5 秒", content)

    def test_ai_command_can_turn_current_chat_on_and_off(self):
        services, state_store = self.make_services()
        services.ai_chat_cancel_pending = Mock()
        context = make_context(".ai on")

        actions = handle_ai_command(context, services)

        self.assertIn("已开启", actions[0].content)
        self.assertTrue(state_store.is_enabled(context))

        actions = handle_ai_command(make_context(".ai off"), services)

        self.assertIn("已关闭", actions[0].content)
        self.assertFalse(state_store.is_enabled(context))
        services.ai_chat_cancel_pending.assert_called_once()

    def test_ai_command_reports_usage_for_invalid_argument(self):
        services, _ = self.make_services()

        actions = handle_ai_command(make_context(".ai hello"), services)

        self.assertIn("AI 聊天开关用法", actions[0].content)

    def test_dsh_session_reset_uses_current_chat_callback(self):
        services, _ = self.make_services()
        services.ai_config = AiConfig(enabled=True, backend="dsh")
        services.ai_chat_reset_session = AsyncMock()
        context = make_context(".ai reset")

        actions = asyncio.run(handle_ai_command(context, services))

        services.ai_chat_reset_session.assert_awaited_once_with(context)
        self.assertIn("上下文已重置", actions[0].content)

    def test_session_reset_failure_does_not_expose_gateway_error(self):
        services, _ = self.make_services()
        services.ai_config = AiConfig(enabled=True, backend="dsh")
        services.ai_chat_reset_session = AsyncMock(
            side_effect=RuntimeError("SENSITIVE_GATEWAY_DETAIL")
        )

        actions = asyncio.run(handle_ai_command(make_context(".ai reset"), services))

        self.assertIn("重置失败", actions[0].content)
        self.assertNotIn("SENSITIVE", actions[0].content)

    def test_session_reset_is_rejected_for_legacy_backend(self):
        services, _ = self.make_services()

        actions = handle_ai_command(make_context(".ai reset"), services)

        self.assertIn("不支持会话重置", actions[0].content)

    def test_non_ai_command_is_ignored(self):
        self.assertIsNone(handle_ai_command(make_context(".a 你好"), CommandServices()))


if __name__ == "__main__":
    unittest.main()
