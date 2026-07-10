import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock

from nyar_bot.bot import NyarClient, build_command_event_summary
from nyar_bot.config import AiConfig
from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.deduplicator import MessageDeduplicator
from nyar_bot.core.services import CommandServices


def make_group_context(
    message_id: str,
    is_from_bot: bool = False,
    content: str = "普通消息",
) -> MessageContext:
    return MessageContext(
        chat_type="group",
        event_type="group_message_create",
        chat_id="group-1",
        group_id="group-1",
        user_id="member-1",
        content=content,
        clean_content=content,
        message_id=message_id,
        is_from_bot=is_from_bot,
    )


class BotMessageHandlingTest(unittest.IsolatedAsyncioTestCase):
    def make_client(self) -> NyarClient:
        # 绕过 SDK 网络初始化，只测试项目自己的消息过滤链路。
        client = object.__new__(NyarClient)
        client.message_recorder = Mock()
        client.message_recorder.get_character_card_display_name.return_value = "用户"
        client.message_recorder.get_display_name_info.return_value = {
            "display_name": "测试昵称",
            "display_name_source": "group_nickname",
        }
        client.deduplicator = MessageDeduplicator()
        client.command_services = CommandServices(client.message_recorder)
        client.ai_sensory_memory = None
        return client

    async def test_bot_message_is_ignored(self):
        client = self.make_client()
        api = AsyncMock()

        await client._handle_message(
            api,
            make_group_context("message-1", is_from_bot=True),
        )

        client.message_recorder.record.assert_not_called()
        api.post_group_message.assert_not_awaited()

    async def test_same_message_is_recorded_only_once(self):
        client = self.make_client()
        api = AsyncMock()
        context = make_group_context("message-1")

        await client._handle_message(api, context)
        await client._handle_message(api, context)

        client.message_recorder.record.assert_called_once_with(context)

    async def test_message_is_recorded_to_ai_sensory_memory(self):
        client = self.make_client()
        client.ai_sensory_memory = Mock()
        client.ai_memory_maintenance = Mock()
        api = AsyncMock()
        context = make_group_context("message-1")

        await client._handle_message(api, context)

        client.ai_memory_maintenance.mark_activity.assert_called_once_with()
        client.ai_sensory_memory.append_context.assert_called_once_with(
            context,
            identity=ANY,
        )

    async def test_memory_maintenance_task_starts_once(self):
        client = self.make_client()
        started = asyncio.Event()
        release = asyncio.Event()

        async def run_forever():
            started.set()
            await release.wait()

        client.ai_memory_maintenance = Mock()
        client.ai_memory_maintenance.run_forever = run_forever

        client._start_memory_maintenance()
        client._start_memory_maintenance()
        await started.wait()

        task = client.ai_memory_maintenance_task
        self.assertIsNotNone(task)
        self.assertFalse(task.done())

        release.set()
        await task

    async def test_ai_command_is_not_recorded_to_sensory_memory(self):
        client = self.make_client()
        client.ai_sensory_memory = Mock()
        api = AsyncMock()
        context = make_group_context("message-1", content=".ai hello")

        await client._handle_message(api, context)

        client.ai_sensory_memory.append_context.assert_not_called()
        client.ai_sensory_memory.append_event.assert_not_called()

    async def test_ai_command_uses_async_runtime(self):
        class FakeRuntime:
            def __init__(self):
                self.prompt = ""

            async def chat_async(self, context, prompt):
                self.prompt = prompt
                return SimpleNamespace(reply="异步 AI 回复")

        client = self.make_client()
        runtime = FakeRuntime()
        client.command_services = CommandServices(
            message_recorder=client.message_recorder,
            ai_config=AiConfig(enabled=True),
            ai_runtime=runtime,
        )
        client.ai_sensory_memory = Mock()
        api = AsyncMock()
        context = make_group_context("message-1", content=".ai hello")

        await client._handle_message(api, context)

        self.assertEqual(runtime.prompt, "hello")
        api.post_group_message.assert_awaited_once()
        self.assertEqual(
            api.post_group_message.await_args.kwargs["content"],
            "异步 AI 回复",
        )
        client.ai_sensory_memory.append_context.assert_not_called()
        client.ai_sensory_memory.append_event.assert_not_called()

    async def test_command_result_is_recorded_as_ai_sensory_event(self):
        client = self.make_client()
        client.ai_sensory_memory = Mock()
        api = AsyncMock()
        context = make_group_context("message-1", content=".r 1d1")

        await client._handle_message(api, context)

        client.ai_sensory_memory.append_context.assert_called_once_with(
            context,
            identity=ANY,
        )
        event_context, event_content = client.ai_sensory_memory.append_event.call_args.args
        self.assertIs(event_context, context)
        self.assertIn("执行 .r", event_content)
        self.assertIn("命令结果", event_content)
        self.assertIn("1d1", event_content)

    async def test_help_result_is_not_recorded_as_ai_sensory_event(self):
        client = self.make_client()
        client.ai_sensory_memory = Mock()
        api = AsyncMock()
        context = make_group_context("message-1", content=".help")

        await client._handle_message(api, context)

        client.ai_sensory_memory.append_context.assert_called_once_with(
            context,
            identity=ANY,
        )
        client.ai_sensory_memory.append_event.assert_not_called()

    def test_command_event_summary_ignores_active_send_text(self):
        context = make_group_context("message-1", content=".rh 1d1")

        summary = build_command_event_summary(
            context,
            [
                Action.send_text("private", "member-1", "私密暗骰结果：1"),
                Action.reply_text("暗骰已私聊发送"),
            ],
        )

        self.assertIn("暗骰已私聊发送", summary)
        self.assertNotIn("私密暗骰结果", summary)


if __name__ == "__main__":
    unittest.main()
