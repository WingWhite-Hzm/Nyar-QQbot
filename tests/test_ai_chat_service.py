import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from nyar_bot.ai.chat_service import build_ai_reply_action
from nyar_bot.ai.dsh_gateway_client import (
    DshGatewayConfigurationError,
    DshGatewayReply,
    DshGatewayUnavailableError,
)
from nyar_bot.ai.knowledge_rag import KnowledgeCitation
from nyar_bot.ai.llama_cpp_client import ChatMessage, LlamaCppError
from nyar_bot.ai.memory import SensoryMemoryStore, ShortTermMemoryStore
from nyar_bot.ai.prompt_builder import PromptBuildResult
from nyar_bot.ai.runtime import AiChatFailedError, AiRuntime
from nyar_bot.ai.task_state import AiTaskManager
from nyar_bot.config import AiConfig
from nyar_bot.core.context import MessageContext
from nyar_bot.core.reply_templates import ReplyTemplates
from nyar_bot.core.services import CommandServices


def make_context(content: str = "你好") -> MessageContext:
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


def make_group_context(content: str, message_id: str = "group-message") -> MessageContext:
    return MessageContext(
        chat_type="group",
        event_type="test",
        chat_id="group-1",
        group_id="group-1",
        user_id="user-1",
        content=content,
        clean_content=content,
        message_id=message_id,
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


class FakeAiRuntime:
    def __init__(self, reply: str = "runtime reply", error: Exception | None = None):
        self.reply = reply
        self.error = error
        self.chat_async_called = False
        self.allow_file_rag = None
        self.rag_request_kind = None

    async def chat_async(
        self,
        context,
        prompt,
        *,
        allow_file_rag=True,
        rag_request_kind="automatic",
    ):
        self.chat_async_called = True
        self.allow_file_rag = allow_file_rag
        self.rag_request_kind = rag_request_kind
        if self.error is not None:
            raise self.error
        return type("AiRuntimeResult", (), {"reply": self.reply})()


class AiChatServiceTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)
        self.reply_templates = ReplyTemplates(
            file_path=self.directory / "missing_reply_templates.json"
        )

    def tearDown(self):
        self.temp_directory.cleanup()

    def make_memory_services(
        self,
        *,
        ai_client: FakeAiClient,
        ai_config: AiConfig | None = None,
    ) -> tuple[CommandServices, SensoryMemoryStore, ShortTermMemoryStore]:
        config = ai_config or AiConfig(
            enabled=True,
            sensory_memory_path=str(self.directory / "sensory.json"),
            short_term_memory_path=str(self.directory / "short.json"),
            long_term_memory_path=str(self.directory / "long.json"),
        )
        sensory_store = SensoryMemoryStore(
            config.sensory_memory_path,
            max_entries=config.sensory_memory_max_entries,
            max_chars=config.sensory_memory_max_chars,
        )
        short_term_store = ShortTermMemoryStore(
            config.short_term_memory_path,
            max_entries=config.short_term_memory_max_entries,
            max_chars=config.short_term_memory_max_chars,
        )
        return (
            CommandServices(
                reply_templates=self.reply_templates,
                ai_config=config,
                ai_client=ai_client,
                ai_sensory_memory=sensory_store,
                ai_short_term_memory=short_term_store,
            ),
            sensory_store,
            short_term_store,
        )

    def test_chat_service_checks_server_status_before_chat(self):
        client = FakeAiClient(list_error=LlamaCppError("无法连接 llama.cpp"))

        action = asyncio.run(
            build_ai_reply_action(
                make_context(),
                CommandServices(
                    reply_templates=self.reply_templates,
                    ai_config=AiConfig(enabled=True),
                    ai_client=client,
                ),
            )
        )

        self.assertTrue(client.list_models_called)
        self.assertIn("暂时不可用", action.content)
        self.assertIn("无法连接", action.content)

    def test_chat_service_reports_empty_model_list(self):
        client = FakeAiClient(models=[])

        action = asyncio.run(
            build_ai_reply_action(
                make_context(),
                CommandServices(
                    reply_templates=self.reply_templates,
                    ai_config=AiConfig(enabled=True),
                    ai_client=client,
                ),
            )
        )

        self.assertIn("没有返回可用模型", action.content)

    def test_chat_service_can_skip_model_list_probe(self):
        client = FakeAiClient(list_error=LlamaCppError("模型列表不可用"))
        services, _, _ = self.make_memory_services(
            ai_client=client,
            ai_config=AiConfig(
                enabled=True,
                backend="api",
                check_models=False,
                sensory_memory_path=str(self.directory / "sensory.json"),
                short_term_memory_path=str(self.directory / "short.json"),
                long_term_memory_path=str(self.directory / "long.json"),
            ),
        )

        action = asyncio.run(build_ai_reply_action(make_context(), services))

        self.assertEqual(action.content, "AI 回复")
        self.assertFalse(client.list_models_called)

    def test_chat_service_returns_chat_reply_and_records_short_memory(self):
        client = FakeAiClient(reply="你好，我是本地 AI。")
        services, sensory_store, short_term_store = self.make_memory_services(
            ai_client=client,
        )
        sensory_store.append_context(make_group_context("不应进入私聊的群聊消息"))
        sensory_store.append(
            {
                "role": "user",
                "content": "上一条普通消息",
                "chat_type": "private",
                "user_id": "user-1",
                "message_id": "old-message",
            }
        )
        sensory_store.append(
            {
                "role": "user",
                "content": "介绍一下你自己",
                "chat_type": "private",
                "user_id": "user-1",
                "message_id": "message-1",
            }
        )

        action = asyncio.run(
            build_ai_reply_action(make_context("介绍一下你自己"), services)
        )

        self.assertEqual(action.content, "你好，我是本地 AI。")
        self.assertEqual(client.messages[0].role, "system")
        self.assertIn("上一条普通消息", client.messages[0].content)
        self.assertNotIn("不应进入私聊的群聊消息", client.messages[0].content)
        self.assertNotIn("message-1", client.messages[0].content)
        self.assertIn("当前消息：介绍一下你自己", client.messages[-1].content)
        short_entries = short_term_store.recent()
        self.assertEqual(short_entries[-2]["content"], "介绍一下你自己")
        self.assertEqual(short_entries[-1]["content"], "你好，我是本地 AI。")

    def test_chat_service_reports_busy_status_without_calling_runtime(self):
        task_manager = AiTaskManager()
        ticket = task_manager.begin(make_context("running"), timeout_seconds=300)
        runtime = FakeAiRuntime()
        services = CommandServices(
            reply_templates=self.reply_templates,
            ai_config=AiConfig(enabled=True),
            ai_runtime=runtime,
            ai_task_manager=task_manager,
        )

        action = asyncio.run(build_ai_reply_action(make_context("second"), services))

        self.assertIn("AI 正在处理上一条请求", action.content)
        self.assertFalse(runtime.chat_async_called)
        task_manager.finish(ticket)

    def test_chat_service_releases_task_status_after_runtime_error(self):
        task_manager = AiTaskManager()
        runtime = FakeAiRuntime(error=AiChatFailedError("boom"))
        services = CommandServices(
            reply_templates=self.reply_templates,
            ai_config=AiConfig(enabled=True),
            ai_runtime=runtime,
            ai_task_manager=task_manager,
        )

        action = asyncio.run(build_ai_reply_action(make_context("hello"), services))

        self.assertIn("AI 回复失败", action.content)
        self.assertIsNone(task_manager.current_status())

    def test_chat_service_reports_timeout(self):
        client = FakeAiClient(chat_error=LlamaCppError("llama.cpp 请求超时"))
        services, _, _ = self.make_memory_services(
            ai_client=client,
            ai_config=AiConfig(
                enabled=True,
                timeout_seconds=300,
                sensory_memory_path=str(self.directory / "sensory.json"),
                short_term_memory_path=str(self.directory / "short.json"),
                long_term_memory_path=str(self.directory / "long.json"),
            ),
        )

        action = asyncio.run(build_ai_reply_action(make_context(), services))

        self.assertIn("AI 回复超时", action.content)
        self.assertIn("300 秒", action.content)

    def test_chat_service_reports_empty_reply(self):
        client = FakeAiClient(reply="")
        services, _, _ = self.make_memory_services(ai_client=client)

        action = asyncio.run(build_ai_reply_action(make_context(), services))

        self.assertIn("没有返回", action.content)

    def test_dsh_backend_returns_delivery_bound_reply_action(self):
        gateway = Mock()
        gateway.generate_reply = AsyncMock(
            return_value=DshGatewayReply(
                request_id="req_001",
                action_id="act_001",
                text="DSH 回复",
                reply_to_message_id="message-1",
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
            )
        )
        recorder = Mock()
        recorder.get_display_name_info.return_value = {"display_name": "测试昵称"}
        services = CommandServices(
            message_recorder=recorder,
            reply_templates=self.reply_templates,
            ai_config=AiConfig(enabled=True, backend="dsh"),
            dsh_gateway_client=gateway,
        )

        action = asyncio.run(build_ai_reply_action(make_context(), services))

        self.assertEqual(action.content, "DSH 回复")
        self.assertEqual(action.delivery_action_id, "act_001")
        gateway.generate_reply.assert_awaited_once_with(
            make_context(),
            display_name="测试昵称",
        )

    def test_dsh_backend_maps_unavailable_gateway_to_safe_reply(self):
        gateway = Mock()
        gateway.generate_reply = AsyncMock(
            side_effect=DshGatewayUnavailableError("gateway unavailable")
        )
        services = CommandServices(
            reply_templates=self.reply_templates,
            ai_config=AiConfig(enabled=True, backend="dsh"),
            dsh_gateway_client=gateway,
        )

        action = asyncio.run(build_ai_reply_action(make_context(), services))

        self.assertIn("暂时不可用", action.content)

    def test_dsh_backend_logs_safe_configuration_failure_category(self):
        gateway = Mock()
        gateway.generate_reply = AsyncMock(
            side_effect=DshGatewayConfigurationError("secret-marker")
        )
        services = CommandServices(
            reply_templates=self.reply_templates,
            ai_config=AiConfig(enabled=True, backend="dsh"),
            dsh_gateway_client=gateway,
        )

        with self.assertLogs("nyar_bot.ai.chat_service", level="WARNING") as logs:
            action = asyncio.run(build_ai_reply_action(make_context(), services))

        output = "\n".join(logs.output)
        self.assertIn("event=dsh_bot_request_failed category=configuration", output)
        self.assertNotIn("secret-marker", output)
        self.assertIn("暂时不可用", action.content)

    def test_dsh_backend_never_generates_proactive_reply(self):
        gateway = Mock()
        gateway.generate_reply = AsyncMock()
        services = CommandServices(
            reply_templates=self.reply_templates,
            ai_config=AiConfig(enabled=True, backend="dsh"),
            dsh_gateway_client=gateway,
        )

        action = asyncio.run(
            build_ai_reply_action(
                make_context(),
                services,
                rag_request_kind="proactive",
            )
        )

        self.assertEqual(action.type, "none")
        gateway.generate_reply.assert_not_awaited()

    def test_runtime_appends_program_generated_citations_to_reply(self):
        client = FakeAiClient(reply="根据资料，侦查需要检定。")
        prompt_builder = Mock()
        prompt_builder.build.return_value = PromptBuildResult(
            messages=[ChatMessage("system", "system"), ChatMessage("user", "问题")],
            knowledge_citations=(KnowledgeCitation(1, "rules.md:L10-L12"),),
        )
        config = AiConfig(
            enabled=True,
            check_models=False,
            sensory_memory_path=str(self.directory / "sensory.json"),
            short_term_memory_path=str(self.directory / "short.json"),
            long_term_memory_path=str(self.directory / "long.json"),
        )

        with patch("nyar_bot.ai.runtime.PromptBuilder", return_value=prompt_builder):
            result = AiRuntime(config=config, client=client).chat(
                make_context("侦查规则"),
                "侦查规则",
                allow_file_rag=False,
            )

        self.assertIn("参考资料（程序生成）", result.reply)
        self.assertIn("[1] rules.md:L10-L12", result.reply)
        self.assertEqual(result.knowledge_citations[0].number, 1)
        self.assertFalse(prompt_builder.build.call_args.kwargs["allow_file_rag"])
        self.assertEqual(
            prompt_builder.build.call_args.kwargs["rag_request_kind"],
            "automatic",
        )
        short_term_contents = [
            entry["content"]
            for entry in ShortTermMemoryStore(
                config.short_term_memory_path,
                max_entries=config.short_term_memory_max_entries,
                max_chars=config.short_term_memory_max_chars,
            ).recent()
        ]
        self.assertIn("根据资料，侦查需要检定。", short_term_contents)
        self.assertFalse(any("rules.md" in content for content in short_term_contents))


if __name__ == "__main__":
    unittest.main()
