import asyncio
import tempfile
import unittest
from pathlib import Path

from nyar_bot.ai.memory import SensoryMemoryStore, ShortTermMemoryStore
from nyar_bot.ai.llama_cpp_client import ChatMessage, LlamaCppError
from nyar_bot.ai.runtime import AiChatFailedError
from nyar_bot.ai.task_state import AiTaskManager
from nyar_bot.commands.ai import handle_ai_command, handle_ai_command_async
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


class FakeLock:
    def __init__(self):
        self.entered = False
        self.exited = False

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.exited = True
        return False


class FakeAiRuntime:
    def __init__(self, reply: str = "runtime reply", error: Exception | None = None):
        self.reply = reply
        self.error = error
        self.chat_called = False
        self.chat_async_called = False

    def chat(self, context, prompt):
        self.chat_called = True
        if self.error is not None:
            raise self.error
        return type("AiRuntimeResult", (), {"reply": self.reply})()

    async def chat_async(self, context, prompt):
        self.chat_async_called = True
        if self.error is not None:
            raise self.error
        return type("AiRuntimeResult", (), {"reply": self.reply})()


class AiCommandTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)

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
                ai_config=config,
                ai_client=ai_client,
                ai_sensory_memory=sensory_store,
                ai_short_term_memory=short_term_store,
            ),
            sensory_store,
            short_term_store,
        )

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
        services, sensory_store, short_term_store = self.make_memory_services(
            ai_client=client,
        )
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
                "content": ".ai 介绍一下你自己",
                "chat_type": "private",
                "user_id": "user-1",
                "message_id": "message-1",
            }
        )

        actions = handle_ai_command(
            make_context(".ai 介绍一下你自己"),
            services,
        )

        self.assertEqual(actions[0].content, "你好，我是本地 AI。")
        self.assertEqual(client.messages[0].role, "system")
        self.assertIn("上一条普通消息", client.messages[0].content)
        self.assertNotIn(".ai 介绍一下你自己", client.messages[0].content)
        self.assertIn("当前发言者：", client.messages[-1].content)
        self.assertIn("内部用户 U-", client.messages[-1].content)
        self.assertIn("当前消息：介绍一下你自己", client.messages[-1].content)
        self.assertNotIn("user-1", client.messages[-1].content)
        short_entries = short_term_store.recent()
        self.assertEqual(short_entries[-2]["content"], "介绍一下你自己")
        self.assertEqual(short_entries[-1]["content"], "你好，我是本地 AI。")

    def test_ai_command_async_returns_chat_reply(self):
        client = FakeAiClient(reply="异步 AI 回复")
        services, _, short_term_store = self.make_memory_services(ai_client=client)

        async def run_command():
            return await handle_ai_command_async(make_context(".ai async"), services)

        actions = asyncio.run(run_command())

        self.assertEqual(actions[0].content, "异步 AI 回复")
        short_entries = short_term_store.recent()
        self.assertEqual(short_entries[-2]["content"], "async")
        self.assertEqual(short_entries[-1]["content"], "异步 AI 回复")

    def test_ai_command_reports_busy_status_without_calling_runtime(self):
        task_manager = AiTaskManager()
        ticket = task_manager.begin(make_context("running"), timeout_seconds=300)
        runtime = FakeAiRuntime()
        services = CommandServices(
            ai_config=AiConfig(enabled=True),
            ai_runtime=runtime,
            ai_task_manager=task_manager,
        )

        actions = handle_ai_command(make_context(".ai second"), services)

        self.assertIn("AI 正在处理上一条请求", actions[0].content)
        self.assertFalse(runtime.chat_called)
        task_manager.finish(ticket)

    def test_ai_command_releases_task_status_after_runtime_error(self):
        task_manager = AiTaskManager()
        runtime = FakeAiRuntime(error=AiChatFailedError("boom"))
        services = CommandServices(
            ai_config=AiConfig(enabled=True),
            ai_runtime=runtime,
            ai_task_manager=task_manager,
        )

        actions = handle_ai_command(make_context(".ai hello"), services)

        self.assertIn("AI 回复失败", actions[0].content)
        self.assertIsNone(task_manager.current_status())

    def test_ai_command_async_uses_task_status(self):
        task_manager = AiTaskManager()
        runtime = FakeAiRuntime(reply="异步状态回复")
        services = CommandServices(
            ai_config=AiConfig(enabled=True),
            ai_runtime=runtime,
            ai_task_manager=task_manager,
        )

        async def run_command():
            return await handle_ai_command_async(make_context(".ai status"), services)

        actions = asyncio.run(run_command())

        self.assertEqual(actions[0].content, "异步状态回复")
        self.assertTrue(runtime.chat_async_called)
        self.assertIsNone(task_manager.current_status())

    def test_ai_command_uses_task_lock_when_available(self):
        client = FakeAiClient(reply="locked reply")
        services, _, _ = self.make_memory_services(ai_client=client)
        lock = FakeLock()
        services.ai_task_lock = lock

        actions = handle_ai_command(make_context(".ai hello"), services)

        self.assertEqual(actions[0].content, "locked reply")
        self.assertTrue(lock.entered)
        self.assertTrue(lock.exited)

    def test_ai_command_reports_timeout(self):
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

        actions = handle_ai_command(
            make_context(),
            services,
        )

        self.assertIn("AI 回复超时", actions[0].content)
        self.assertIn("300 秒", actions[0].content)

    def test_ai_command_reports_empty_reply(self):
        client = FakeAiClient(reply="")
        services, _, _ = self.make_memory_services(ai_client=client)

        actions = handle_ai_command(
            make_context(),
            services,
        )

        self.assertIn("没有返回", actions[0].content)

    def test_non_ai_command_is_ignored(self):
        self.assertIsNone(handle_ai_command(make_context(".a 你好"), CommandServices()))


if __name__ == "__main__":
    unittest.main()
