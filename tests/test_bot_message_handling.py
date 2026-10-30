import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from nyar_bot.adapters.qq_message import TextSendError
from nyar_bot.bot import NyarClient
from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.deduplicator import MessageDeduplicator
from nyar_bot.core.services import CommandServices


def make_group_context(
    message_id: str,
    is_from_bot: bool = False,
    content: str = "普通消息",
    is_at: bool = False,
) -> MessageContext:
    return MessageContext(
        chat_type="group",
        event_type="group_at_message_create" if is_at else "group_message_create",
        chat_id="group-1",
        group_id="group-1",
        user_id="member-1",
        content=content,
        clean_content=content,
        message_id=message_id,
        is_from_bot=is_from_bot,
        is_at=is_at,
    )


class BotMessageHandlingTest(unittest.IsolatedAsyncioTestCase):
    def make_client(self):
        client = object.__new__(NyarClient)
        client.message_recorder = Mock()
        client.message_recorder.replay_store.is_enabled.return_value = False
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
        context = make_group_context("message-1", content=".help")

        await client._handle_message(api, context)
        await client._handle_message(api, context)

        client.message_recorder.record.assert_called_once_with(context)

    async def test_successful_bot_reply_is_recorded_in_current_replay_domain(self):
        client = self.make_client()
        api = AsyncMock()
        context = make_group_context("message-1", content="你好", is_at=True)

        with patch(
            "nyar_bot.bot.dispatch_message",
            new=Mock(return_value=[Action.reply_text("奈亚子的回答")]),
        ):
            await client._handle_message(api, context)

        reply_context, content = (
            client.message_recorder.record_replay_reply.call_args.args
        )
        self.assertEqual(content, "奈亚子的回答")
        self.assertEqual(reply_context.chat_type, "group")
        self.assertEqual(reply_context.chat_id, "group-1")
        self.assertEqual(reply_context.group_id, "group-1")

    async def test_group_full_message_without_enabled_feature_is_ignored_before_writes(self):
        client = self.make_client()
        api = AsyncMock()
        context = make_group_context("message-1", content="只是路过聊天")

        with patch("nyar_bot.bot.dispatch_message", new=Mock()) as dispatch:
            await client._handle_message(api, context)

        client.message_recorder.record.assert_not_called()
        dispatch.assert_not_called()
        api.post_group_message.assert_not_awaited()

    async def test_replay_enabled_group_full_message_records(self):
        client = self.make_client()
        client.message_recorder.replay_store.is_enabled.return_value = True
        api = AsyncMock()
        context = make_group_context("message-1", content="回放需要记录")

        await client._handle_message(api, context)

        client.message_recorder.record.assert_called_once_with(context)

    async def test_image_upload_failure_replies_with_template(self):
        client = self.make_client()
        client.command_services.reply_templates.templates["system.image_failed"] = (
            "IMAGE FAILED: {error_type}"
        )
        api = AsyncMock()
        api.post_group_file.return_value = None
        context = make_group_context("message-1", content=".pic")

        with patch(
            "nyar_bot.bot.dispatch_message",
            new=Mock(
                return_value=[
                    Action.send_image("随机图片：", "https://example.com/a.jpg")
                ]
            ),
        ):
            await client._handle_message(api, context)

        api.post_group_message.assert_awaited_once_with(
            group_openid="group-1",
            msg_type=0,
            content="IMAGE FAILED: ImageUploadError",
            msg_id="message-1",
            msg_seq=1,
        )

    async def test_record_failure_replies_instead_of_escaping(self):
        client = self.make_client()
        client.message_recorder.record.side_effect = RuntimeError("storage failed")
        api = AsyncMock()

        await client._handle_message(api, make_group_context("message-1", content=".r 1d1"))

        self.assertEqual(
            api.post_group_message.await_args.kwargs["content"],
            "消息记录失败，请稍后重试。",
        )

    async def test_dispatch_failure_replies_instead_of_escaping(self):
        client = self.make_client()
        api = AsyncMock()

        with patch(
            "nyar_bot.bot.dispatch_message",
            new=Mock(side_effect=RuntimeError("dispatch failed")),
        ):
            await client._handle_message(api, make_group_context("message-1", content=".r 1d1"))

        self.assertEqual(
            api.post_group_message.await_args.kwargs["content"],
            "消息处理失败，请稍后重试。",
        )

    async def test_action_failure_attempts_a_fallback_reply(self):
        client = self.make_client()
        api = AsyncMock()
        api.post_group_message.side_effect = [
            None,
            {"id": "fallback-message"},
        ]

        with patch(
            "nyar_bot.bot.dispatch_message",
            new=Mock(return_value=[Action.reply_text("正常回复")]),
        ):
            await client._handle_message(api, make_group_context("message-1", content=".r 1d1"))

        self.assertEqual(api.post_group_message.await_count, 2)
        self.assertEqual(
            api.post_group_message.await_args_list[1].kwargs["content"],
            "回复发送失败，请稍后重试。",
        )

    async def test_fallback_send_failure_is_swallowed_after_logging(self):
        client = self.make_client()
        api = AsyncMock()
        api.post_group_message.side_effect = RuntimeError("network unavailable")

        with patch(
            "nyar_bot.bot.dispatch_message",
            new=Mock(return_value=[Action.reply_text("正常回复")]),
        ):
            await client._handle_message(api, make_group_context("message-1", content=".r 1d1"))

        self.assertEqual(api.post_group_message.await_count, 2)


    async def test_private_chat_and_retired_commands_do_not_generate_replies(self):
        from dataclasses import replace
        for text in ("你好", ".ai on", ".rag 搜索"):
            with self.subTest(text=text):
                client, api = self.make_client(), AsyncMock()
                context = replace(make_group_context("m", content=text),
                    chat_type="private", chat_id="member-1", private_id="member-1", group_id="")
                await client._handle_message(api, context)
                client.message_recorder.record.assert_called_once_with(context)
                api.post_c2c_message.assert_not_awaited()

    async def test_dark_roll_records_result_only_in_private_replay(self):
        client, api = self.make_client(), AsyncMock()
        client.message_recorder.get_reply_display_name.return_value = "测试用户"
        context = make_group_context("m", content=".rh 1d1")
        await client._handle_message(api, context)
        api.post_c2c_message.assert_awaited_once()
        api.post_group_message.assert_awaited_once()
        calls = client.message_recorder.record_replay_reply.call_args_list
        private = [c.args for c in calls if c.args[0].chat_type == "private"]
        group = [c.args for c in calls if c.args[0].chat_type == "group"]
        self.assertEqual(len(private), 1)
        self.assertEqual(private[0][0].chat_id, "member-1")
        self.assertEqual(len(group), 1)
        self.assertEqual(group[0][0].chat_id, "group-1")
        self.assertEqual(private[0][1], api.post_c2c_message.await_args.kwargs["content"])
        self.assertNotEqual(group[0][1], private[0][1])

    async def test_failed_delivery_is_not_recorded_as_sent(self):
        client, api = self.make_client(), AsyncMock()
        api.post_group_message.side_effect = RuntimeError("network failure")
        with self.assertRaises(RuntimeError):
            await client._execute_actions(api, make_group_context("m"), [Action.reply_text("unsent")])
        client.message_recorder.record_replay_reply.assert_not_called()
