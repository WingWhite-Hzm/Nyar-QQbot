import asyncio
import unittest

from nyar_bot.core.action import Action
from nyar_bot.core.command_registry import CommandRegistry, RegisteredCommand
from nyar_bot.core.context import MessageContext
from nyar_bot.core.dispatcher import ASYNC_COMMAND_REGISTRY, DEFAULT_COMMAND_REGISTRY
from nyar_bot.core.services import CommandServices


def make_context(content: str = ".test") -> MessageContext:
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


class CommandRegistryTest(unittest.TestCase):
    def test_default_command_order_is_explicit(self):
        expected_names = (
            "help",
            "admin",
            "ai",
            "nickname",
            "attributes",
            "picture",
            "jrrp",
            "dice",
        )
        self.assertEqual(DEFAULT_COMMAND_REGISTRY.names, expected_names)
        self.assertEqual(ASYNC_COMMAND_REGISTRY.names, expected_names)

    def test_dispatch_stops_after_first_matching_handler(self):
        called_handlers: list[str] = []

        def first(context, services):
            called_handlers.append("first")
            return None

        def second(context, services):
            called_handlers.append("second")
            return [Action.reply_text("已匹配")]

        def third(context, services):
            called_handlers.append("third")
            return [Action.reply_text("不应执行")]

        registry = CommandRegistry(
            [
                RegisteredCommand("first", first),
                RegisteredCommand("second", second),
                RegisteredCommand("third", third),
            ]
        )

        actions = registry.dispatch(make_context(), CommandServices())

        self.assertEqual(actions[0].content, "已匹配")
        self.assertEqual(called_handlers, ["first", "second"])

    def test_dispatch_returns_empty_list_when_no_handler_matches(self):
        registry = CommandRegistry(
            [RegisteredCommand("skip", lambda context, services: None)]
        )

        self.assertEqual(
            registry.dispatch(make_context(), CommandServices()),
            [],
        )

    def test_dispatch_async_awaits_async_handler(self):
        called_handlers: list[str] = []

        async def first(context, services):
            called_handlers.append("first")
            return [Action.reply_text("异步匹配")]

        def second(context, services):
            called_handlers.append("second")
            return [Action.reply_text("不应执行")]

        registry = CommandRegistry(
            [
                RegisteredCommand("first", first),
                RegisteredCommand("second", second),
            ]
        )

        actions = asyncio.run(registry.dispatch_async(make_context(), CommandServices()))

        self.assertEqual(actions[0].content, "异步匹配")
        self.assertEqual(called_handlers, ["first"])

    def test_dispatch_rejects_async_handler(self):
        async def first(context, services):
            return [Action.reply_text("异步匹配")]

        registry = CommandRegistry([RegisteredCommand("first", first)])

        with self.assertRaisesRegex(RuntimeError, "dispatch_async"):
            registry.dispatch(make_context(), CommandServices())

    def test_duplicate_command_name_is_rejected(self):
        registry = CommandRegistry()
        registry.register("same", lambda context, services: None)

        with self.assertRaisesRegex(ValueError, "已经注册"):
            registry.register("same", lambda context, services: None)


if __name__ == "__main__":
    unittest.main()
