import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from nyar_bot.commands.rag import handle_rag_command
from nyar_bot.config import AiConfig
from nyar_bot.core.context import MessageContext
from nyar_bot.core.reply_templates import ReplyTemplates
from nyar_bot.core.services import CommandServices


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


class _FakeRuntime:
    def __init__(self):
        self.calls = []

    async def chat_async(
        self,
        context,
        prompt,
        *,
        allow_file_rag=True,
        rag_request_kind="automatic",
    ):
        self.calls.append((context, prompt, allow_file_rag, rag_request_kind))
        return SimpleNamespace(reply="显式资料回答")


class RagCommandTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.templates = ReplyTemplates(
            Path(self.temp_directory.name) / "missing-templates.json"
        )

    def tearDown(self):
        self.temp_directory.cleanup()

    def make_services(self, **config_values):
        runtime = _FakeRuntime()
        values = {
            "enabled": True,
            "rag_enabled": True,
            "rag_activation_mode": "explicit",
            "rag_prompt_chars": 1000,
        }
        values.update(config_values)
        services = CommandServices(
            reply_templates=self.templates,
            ai_config=AiConfig(**values),
            ai_runtime=runtime,
        )
        return services, runtime

    def test_non_rag_command_is_ignored(self):
        self.assertIsNone(handle_rag_command(make_context(".r d100"), CommandServices()))

    def test_empty_query_returns_usage(self):
        services, _ = self.make_services()

        actions = handle_rag_command(make_context(".rag"), services)

        self.assertIn(".rag <问题>", actions[0].content)

    def test_shadow_mode_does_not_allow_explicit_injection(self):
        services, _ = self.make_services(rag_activation_mode="shadow")

        actions = handle_rag_command(make_context(".rag 追逐规则"), services)

        self.assertIn("shadow", actions[0].content)

    def test_external_api_requires_outbound_consent(self):
        services, _ = self.make_services(backend="api")

        actions = handle_rag_command(make_context(".rag 追逐规则"), services)

        self.assertIn("外部模型", actions[0].content)

    def test_dsh_backend_never_uses_legacy_file_rag(self):
        services, runtime = self.make_services(
            backend="dsh",
            rag_allow_external_api=True,
        )

        actions = handle_rag_command(make_context(".rag 追逐规则"), services)

        self.assertIn("尚未启用", actions[0].content)
        self.assertEqual(runtime.calls, [])

    def test_explicit_mode_sends_only_query_with_explicit_policy(self):
        services, runtime = self.make_services()

        pending = handle_rag_command(make_context(".rag 追逐规则是什么"), services)
        actions = asyncio.run(pending)

        self.assertEqual(actions[0].content, "显式资料回答")
        self.assertEqual(len(runtime.calls), 1)
        context, prompt, allow_file_rag, request_kind = runtime.calls[0]
        self.assertEqual(prompt, "追逐规则是什么")
        self.assertEqual(context.clean_content, "追逐规则是什么")
        self.assertEqual(context.event_type, "rag_explicit_query")
        self.assertTrue(allow_file_rag)
        self.assertEqual(request_kind, "explicit")


if __name__ == "__main__":
    unittest.main()
