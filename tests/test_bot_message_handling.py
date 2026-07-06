import unittest
from unittest.mock import AsyncMock, Mock

from nyar_bot.bot import NyarClient
from nyar_bot.core.context import MessageContext
from nyar_bot.core.deduplicator import MessageDeduplicator
from nyar_bot.core.services import CommandServices


def make_group_context(message_id: str, is_from_bot: bool = False) -> MessageContext:
    return MessageContext(
        chat_type="group",
        event_type="group_message_create",
        chat_id="group-1",
        group_id="group-1",
        user_id="member-1",
        content="普通消息",
        clean_content="普通消息",
        message_id=message_id,
        is_from_bot=is_from_bot,
    )


class BotMessageHandlingTest(unittest.IsolatedAsyncioTestCase):
    def make_client(self) -> NyarClient:
        # 绕过 SDK 网络初始化，只测试项目自己的消息过滤链路。
        client = object.__new__(NyarClient)
        client.message_recorder = Mock()
        client.deduplicator = MessageDeduplicator()
        client.command_services = CommandServices(client.message_recorder)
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


if __name__ == "__main__":
    unittest.main()
