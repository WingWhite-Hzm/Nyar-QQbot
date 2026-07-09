import unittest

from nyar_bot.ai.llama_cpp_client import ChatMessage, LlamaCppError
from nyar_bot.commands.ai import handle_ai_command
from nyar_bot.config import AiConfig
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices


def make_context(content: str = ".ai 你好") -> MessageContext:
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


class FakeAiClient:
    def __init__(
        self,
        reply: str = "AI 回复",
        *,
        models: list[str] | None = None,
        list_error: LlamaCppError | None = None,
        chat_error: LlamaCppError | None = None,
    ):
        self.reply = reply
        self.models = models if models is not None else ["test-model"]
        self.list_error = list_error
        self.chat_error = chat_error
        self.messages: list[ChatMessage] = []
        self.list_models_called = False

    def list_models(self) -> list[str]:
        self.list_models_called = True
        if self.list_error is not None:
            raise self.list_error
        return self.models

    def chat(self, messages: list[ChatMessage]) -> str:
        self.messages = messages
        if self.chat_error is not None:
            raise self.chat_error
        return self.reply


class AiCommandTest(unittest.TestCase):
    def test_ai_command_requires_enabled_config(self):
        actions = handle_ai_command(make_context(), CommandServices())

        self.assertIn("尚未启用", actions[0].content)

    def test_ai_command_requires_prompt(self):
        actions = handle_ai_command(
            make_context(".ai"),
            CommandServices(ai_config=AiConfig(enabled=True)),
        )

        self.assertIn("AI 测试命令格式", actions[0].content)

    def test_ai_command_checks_server_status_before_chat(self):
        client = FakeAiClient(list_error=LlamaCppError("无法连接 llama.cpp"))

        actions = handle_ai_command(
            make_context(),
            CommandServices(ai_config=AiConfig(enabled=True), ai_client=client),
        )

        self.assertTrue(client.list_models_called)
        self.assertIn("本地 AI 服务暂时不可用", actions[0].content)

    def test_ai_command_reports_empty_model_list(self):
        client = FakeAiClient(models=[])

        actions = handle_ai_command(
            make_context(),
            CommandServices(ai_config=AiConfig(enabled=True), ai_client=client),
        )

        self.assertIn("没有返回可用模型", actions[0].content)

    def test_ai_command_returns_chat_reply(self):
        client = FakeAiClient(reply="你好，我是本地 AI。")

        actions = handle_ai_command(
            make_context(".ai 介绍一下你自己"),
            CommandServices(ai_config=AiConfig(enabled=True), ai_client=client),
        )

        self.assertEqual(actions[0].content, "你好，我是本地 AI。")
        self.assertEqual(client.messages[0].role, "system")
        self.assertEqual(client.messages[-1].content, "介绍一下你自己")

    def test_ai_command_reports_timeout(self):
        client = FakeAiClient(chat_error=LlamaCppError("llama.cpp 请求超时"))

        actions = handle_ai_command(
            make_context(),
            CommandServices(
                ai_config=AiConfig(enabled=True, timeout_seconds=300),
                ai_client=client,
            ),
        )

        self.assertIn("AI 回复超时", actions[0].content)
        self.assertIn("300 秒", actions[0].content)

    def test_ai_command_reports_empty_reply(self):
        client = FakeAiClient(reply="")

        actions = handle_ai_command(
            make_context(),
            CommandServices(ai_config=AiConfig(enabled=True), ai_client=client),
        )

        self.assertIn("没有返回", actions[0].content)

    def test_non_ai_command_is_ignored(self):
        self.assertIsNone(handle_ai_command(make_context(".a 你好"), CommandServices()))


if __name__ == "__main__":
    unittest.main()
