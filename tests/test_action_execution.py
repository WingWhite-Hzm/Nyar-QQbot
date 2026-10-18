import base64
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call, patch

from nyar_bot.adapters.qq_message import (
    ActionExpiredError,
    ActionExecutionError,
    ImageSendError,
    ImageUploadError,
    TextSendError,
    execute_actions,
)
from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext


def make_context(chat_type="group") -> MessageContext:
    """构造动作执行测试所需的消息上下文。"""
    chat_id = "group-1" if chat_type == "group" else "user-1"
    return MessageContext(
        chat_type=chat_type,
        event_type="test",
        chat_id=chat_id,
        group_id=chat_id if chat_type == "group" else "",
        private_id=chat_id if chat_type == "private" else "",
        user_id="user-1",
        content=".r 1d1",
        clean_content=".r 1d1",
        message_id="message-1",
    )


class ActionExecutionTest(unittest.IsolatedAsyncioTestCase):
    async def test_reply_text_uses_current_group_message(self):
        api = AsyncMock()
        on_sent = Mock()
        context = make_context("group")
        actions = [Action.reply_text("第一条"), Action.reply_text("第二条")]

        await execute_actions(
            api,
            context,
            actions,
            on_sent=on_sent,
        )

        self.assertEqual(api.post_group_message.await_count, 2)
        first_call = api.post_group_message.await_args_list[0].kwargs
        second_call = api.post_group_message.await_args_list[1].kwargs
        self.assertEqual(first_call["group_openid"], "group-1")
        self.assertEqual(first_call["msg_id"], "message-1")
        self.assertEqual(first_call["msg_seq"], 1)
        self.assertEqual(second_call["msg_seq"], 2)
        self.assertEqual(
            on_sent.call_args_list,
            [
                call(actions[0], "group", "group-1"),
                call(actions[1], "group", "group-1"),
            ],
        )

    async def test_reply_text_uses_current_private_message(self):
        api = AsyncMock()

        await execute_actions(
            api,
            make_context("private"),
            [Action.reply_text("回复内容")],
        )

        api.post_c2c_message.assert_awaited_once_with(
            openid="user-1",
            msg_type=0,
            content="回复内容",
            msg_id="message-1",
            msg_seq=1,
        )

    async def test_send_text_does_not_carry_source_message_id(self):
        api = AsyncMock()

        await execute_actions(
            api,
            make_context("private"),
            [Action.send_text("group", "target-group", "主动消息")],
        )

        api.post_group_message.assert_awaited_once_with(
            group_openid="target-group",
            msg_type=0,
            content="主动消息",
        )

    async def test_text_send_without_response_is_reported(self):
        api = AsyncMock()
        api.post_group_message.return_value = None
        on_sent = Mock()

        with self.assertRaisesRegex(TextSendError, "未返回响应"):
            await execute_actions(
                api,
                make_context("group"),
                [Action.reply_text("回复内容")],
                on_sent=on_sent,
            )

        on_sent.assert_not_called()

    async def test_async_sent_callback_is_awaited(self):
        api = AsyncMock()
        on_sent = AsyncMock()
        action = Action.reply_text("回复内容", delivery_action_id="act_001")

        await execute_actions(
            api,
            make_context("group"),
            [action],
            on_sent=on_sent,
        )

        on_sent.assert_awaited_once_with(action, "group", "group-1")

    async def test_failed_callback_receives_uncertain_send_error(self):
        api = AsyncMock()
        api.post_group_message.return_value = None
        on_failed = AsyncMock()
        action = Action.reply_text("回复内容", delivery_action_id="act_001")

        with self.assertRaises(TextSendError):
            await execute_actions(
                api,
                make_context("group"),
                [action],
                on_failed=on_failed,
            )

        callback_args = on_failed.await_args.args
        self.assertEqual(callback_args[:3], (action, "group", "group-1"))
        self.assertIsInstance(callback_args[3], TextSendError)

    async def test_reply_expiring_during_presend_callback_is_not_sent(self):
        for chat_type in ("group", "private"):
            with self.subTest(chat_type=chat_type):
                api = AsyncMock()
                on_sent = AsyncMock()
                on_failed = AsyncMock()
                now = datetime(2026, 10, 18, tzinfo=timezone.utc)
                expires_at = now + timedelta(seconds=1)
                action = Action.reply_text("过期回复", expires_at=expires_at)
                with patch("nyar_bot.adapters.qq_message.datetime") as clock:
                    clock.now.return_value = now

                    async def before_send(*_):
                        clock.now.return_value = expires_at
                        return True

                    await execute_actions(
                        api, make_context(chat_type), [action],
                        on_before_send=before_send, on_sent=on_sent,
                        on_failed=on_failed,
                    )

                api.post_group_message.assert_not_awaited()
                api.post_c2c_message.assert_not_awaited()
                on_sent.assert_not_awaited()
                on_failed.assert_awaited_once()
                self.assertIsInstance(on_failed.await_args.args[3], ActionExpiredError)

    async def test_expired_reply_is_suppressed_before_qq_api_call(self):
        api = AsyncMock()
        on_sent = AsyncMock()
        on_failed = AsyncMock()
        action = Action.reply_text(
            "已过期回复",
            delivery_action_id="act_expired",
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        )

        await execute_actions(
            api,
            make_context("group"),
            [action],
            on_sent=on_sent,
            on_failed=on_failed,
        )

        api.post_group_message.assert_not_awaited()
        on_sent.assert_not_awaited()
        callback_args = on_failed.await_args.args
        self.assertEqual(callback_args[:3], (action, "group", "group-1"))
        self.assertIsInstance(callback_args[3], ActionExpiredError)

    async def test_before_send_callback_can_suppress_a_tracked_reply(self):
        api = AsyncMock()
        on_before_send = AsyncMock(return_value=False)
        on_sent = AsyncMock()
        action = Action.reply_text("duplicate", delivery_action_id="act_duplicate")

        await execute_actions(
            api,
            make_context("group"),
            [action],
            on_before_send=on_before_send,
            on_sent=on_sent,
        )

        on_before_send.assert_awaited_once_with(action, "group", "group-1")
        api.post_group_message.assert_not_awaited()
        on_sent.assert_not_awaited()

    async def test_reply_image_uploads_group_url_then_sends_media(self):
        api = AsyncMock()
        media = {"file_uuid": "file-1", "file_info": "info", "ttl": 3600}
        api.post_group_file.return_value = media

        await execute_actions(
            api,
            make_context("group"),
            [Action.send_image("随机图片：", "https://example.com/a.jpg")],
        )

        api.post_group_file.assert_awaited_once_with(
            group_openid="group-1",
            file_type=1,
            url="https://example.com/a.jpg",
            srv_send_msg=False,
        )
        api.post_group_message.assert_awaited_once_with(
            group_openid="group-1",
            msg_type=7,
            content="随机图片：",
            media=media,
            msg_id="message-1",
            msg_seq=1,
        )

    async def test_reply_image_uploads_private_url_then_sends_media(self):
        api = AsyncMock()
        media = {"file_uuid": "file-1", "file_info": "info", "ttl": 3600}
        api.post_c2c_file.return_value = media

        await execute_actions(
            api,
            make_context("private"),
            [Action.send_image("随机图片：", "https://example.com/a.jpg")],
        )

        api.post_c2c_file.assert_awaited_once_with(
            openid="user-1",
            file_type=1,
            url="https://example.com/a.jpg",
            srv_send_msg=False,
        )
        api.post_c2c_message.assert_awaited_once_with(
            openid="user-1",
            msg_type=7,
            content="随机图片：",
            media=media,
            msg_id="message-1",
            msg_seq=1,
        )

    async def test_reply_image_uploads_local_file_data(self):
        api = AsyncMock()
        media = {"file_uuid": "file-1", "file_info": "info", "ttl": 3600}
        api._http.request.return_value = media

        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "sign.png"
            image_bytes = b"local-image-bytes"
            image_path.write_bytes(image_bytes)

            await execute_actions(
                api,
                make_context("group"),
                [Action.send_local_image("本地抽签图：", str(image_path))],
            )

        route = api._http.request.await_args.args[0]
        payload = api._http.request.await_args.kwargs["json"]
        self.assertEqual(route.path, "/v2/groups/{group_openid}/files")
        self.assertEqual(route.parameters["group_openid"], "group-1")
        self.assertEqual(payload["file_type"], 1)
        self.assertEqual(
            payload["file_data"],
            base64.b64encode(image_bytes).decode("ascii"),
        )
        self.assertFalse(payload["srv_send_msg"])
        api.post_group_file.assert_not_awaited()
        api.post_group_message.assert_awaited_once_with(
            group_openid="group-1",
            msg_type=7,
            content="本地抽签图：",
            media=media,
            msg_id="message-1",
            msg_seq=1,
        )

    async def test_local_image_missing_file_is_reported(self):
        api = AsyncMock()

        with self.assertRaisesRegex(ImageUploadError, "本地图片不存在"):
            await execute_actions(
                api,
                make_context("private"),
                [Action.send_local_image("本地抽签图：", "missing.png")],
            )

        api._http.request.assert_not_awaited()
        api.post_c2c_message.assert_not_awaited()

    async def test_reply_local_image_uses_private_file_route(self):
        api = AsyncMock()
        media = {"file_uuid": "file-1", "file_info": "info", "ttl": 3600}
        api._http.request.return_value = media

        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "sign.png"
            image_path.write_bytes(b"private-image")

            await execute_actions(
                api,
                make_context("private"),
                [Action.send_local_image("本地抽签图：", str(image_path))],
            )

        route = api._http.request.await_args.args[0]
        self.assertEqual(route.path, "/v2/users/{openid}/files")
        self.assertEqual(route.parameters["openid"], "user-1")
        api.post_c2c_message.assert_awaited_once_with(
            openid="user-1",
            msg_type=7,
            content="本地抽签图：",
            media=media,
            msg_id="message-1",
            msg_seq=1,
        )

    async def test_image_upload_without_file_info_stops_before_message_send(self):
        api = AsyncMock()
        api.post_group_file.return_value = None

        with self.assertRaisesRegex(ImageUploadError, "file_info"):
            await execute_actions(
                api,
                make_context("group"),
                [Action.send_image("随机图片：", "https://example.com/a.jpg")],
            )

        api.post_group_message.assert_not_awaited()

    async def test_image_upload_exception_is_wrapped(self):
        api = AsyncMock()
        api.post_group_file.side_effect = TimeoutError("upload timeout")

        with self.assertRaisesRegex(ImageUploadError, "upload timeout"):
            await execute_actions(
                api,
                make_context("group"),
                [Action.send_image("随机图片：", "https://example.com/a.jpg")],
            )

        api.post_group_message.assert_not_awaited()

    async def test_image_message_failure_is_wrapped(self):
        api = AsyncMock()
        api.post_group_file.return_value = {
            "file_uuid": "file-1",
            "file_info": "info",
            "ttl": 3600,
        }
        api.post_group_message.side_effect = RuntimeError("message failed")

        with self.assertRaisesRegex(ImageSendError, "message failed"):
            await execute_actions(
                api,
                make_context("group"),
                [Action.send_image("随机图片：", "https://example.com/a.jpg")],
            )

    async def test_rejects_empty_image_url(self):
        api = AsyncMock()

        with self.assertRaisesRegex(ActionExecutionError, "图片 URL"):
            await execute_actions(
                api,
                make_context("group"),
                [Action.send_image("随机图片：", "")],
            )

    async def test_rejects_empty_send_target(self):
        api = AsyncMock()

        with self.assertRaisesRegex(ActionExecutionError, "目标 ID"):
            await execute_actions(
                api,
                make_context("private"),
                [Action.send_text("private", "", "消息")],
            )


if __name__ == "__main__":
    unittest.main()
