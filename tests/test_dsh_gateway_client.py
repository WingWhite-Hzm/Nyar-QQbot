import asyncio
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock, patch

from nyar_bot.ai.dsh_gateway_client import (
    DshGatewayClient,
    DshGatewayClientConfig,
    DshGatewayConfigurationError,
    DshGatewayProtocolError,
    DshGatewayRequestError,
    DshGatewayTimeoutError,
)
from nyar_bot.core.context import MessageContext


TOKEN = "client-test-token-" + "x" * 32


def make_context(*, group: bool = True, is_at: bool = True) -> MessageContext:
    return MessageContext(
        chat_type="group" if group else "private",
        event_type="group_at_message_create" if group and is_at else "c2c_message_create",
        chat_id="group-1" if group else "user-1",
        group_id="group-1" if group else "",
        private_id="" if group else "user-1",
        user_id="user-1",
        content="奈亚子在吗",
        clean_content="奈亚子在吗",
        message_id="message-1",
        timestamp="2026-09-20T10:00:00+08:00",
        is_at=is_at,
    )


def success_view(*, reply_target: str = "message-1") -> dict:
    return {
        "request_id": "req_001",
        "status": "succeeded",
        "action": {
            "action_id": "act_001",
            "kind": "reply",
            "text": "DSH 回复",
            "reply_to_message_id": reply_target,
            "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(),
        },
        "error": None,
    }


class DshGatewayClientTest(unittest.IsolatedAsyncioTestCase):
    def make_client(self, **updates) -> DshGatewayClient:
        values = {
            "token_env": "TEST_DSH_GATEWAY_TOKEN",
            "poll_interval_seconds": 0.001,
            "http_timeout_seconds": 1.0,
            "request_timeout_seconds": 1.0,
        }
        values.update(updates)
        return DshGatewayClient(DshGatewayClientConfig(**values))

    async def test_submit_poll_and_parse_reply(self):
        client = self.make_client()
        transport = Mock(
            side_effect=[
                {"request_id": "req_001", "status": "queued"},
                {"request_id": "req_001", "status": "running"},
                success_view(),
            ]
        )
        context = make_context()

        with (
            patch.dict(os.environ, {"TEST_DSH_GATEWAY_TOKEN": TOKEN}),
            patch.object(client, "_request_json", transport),
        ):
            reply = await client.generate_reply(context, display_name="测试昵称")

        self.assertEqual(reply.text, "DSH 回复")
        self.assertEqual(reply.action_id, "act_001")
        submit_call = transport.call_args_list[0].args
        self.assertEqual(submit_call[0:2], ("POST", "/v1/requests"))
        payload = submit_call[2]
        self.assertEqual(payload["scope"], {"kind": "group", "scope_id": "group-1"})
        self.assertEqual(payload["sender"]["sender_id"], "user-1")
        self.assertEqual(payload["sender"]["display_name"], "测试昵称")
        self.assertEqual(payload["source_message_id"], "message-1")
        self.assertEqual(payload["trigger"], "group_at")
        self.assertEqual(payload["text"], "奈亚子在吗")
        self.assertRegex(payload["idempotency_key"], r"^qq:[0-9a-f]{64}$")
        self.assertEqual(submit_call[3], TOKEN)

    async def test_private_message_uses_private_scope_and_trigger(self):
        client = self.make_client()
        transport = Mock(
            side_effect=[
                {"request_id": "req_001", "status": "queued"},
                success_view(),
            ]
        )
        with (
            patch.dict(os.environ, {"TEST_DSH_GATEWAY_TOKEN": TOKEN}),
            patch.object(client, "_request_json", transport),
        ):
            await client.generate_reply(make_context(group=False))

        payload = transport.call_args_list[0].args[2]
        self.assertEqual(payload["scope"], {"kind": "private", "scope_id": "user-1"})
        self.assertEqual(payload["trigger"], "private_message")

    def test_repeated_event_builds_a_stable_deadline(self):
        client = self.make_client(request_timeout_seconds=30)
        context = make_context()

        first = client._submit_payload(context, display_name="测试昵称")
        second = client._submit_payload(context, display_name="测试昵称")

        self.assertEqual(first["deadline_at"], second["deadline_at"])
        occurred_at = datetime.fromisoformat(first["occurred_at"])
        deadline_at = datetime.fromisoformat(first["deadline_at"])
        self.assertEqual(deadline_at - occurred_at, timedelta(seconds=30))

    async def test_rejects_gateway_reply_for_a_different_message(self):
        client = self.make_client()
        transport = Mock(
            side_effect=[
                {"request_id": "req_001", "status": "queued"},
                success_view(reply_target="attacker-message"),
            ]
        )
        with (
            patch.dict(os.environ, {"TEST_DSH_GATEWAY_TOKEN": TOKEN}),
            patch.object(client, "_request_json", transport),
            self.assertRaises(DshGatewayProtocolError),
        ):
            await client.generate_reply(make_context())

    async def test_failed_request_exposes_only_safe_error_code(self):
        client = self.make_client()
        transport = Mock(
            side_effect=[
                {"request_id": "req_001", "status": "queued"},
                {
                    "request_id": "req_001",
                    "status": "failed",
                    "action": None,
                    "error": {
                        "code": "dsh_unavailable",
                        "message": "safe remote text is intentionally ignored",
                        "retryable": True,
                    },
                },
            ]
        )
        with (
            patch.dict(os.environ, {"TEST_DSH_GATEWAY_TOKEN": TOKEN}),
            patch.object(client, "_request_json", transport),
            self.assertRaises(DshGatewayRequestError) as raised,
        ):
            await client.generate_reply(make_context())

        self.assertEqual(raised.exception.code, "dsh_unavailable")
        self.assertTrue(raised.exception.retryable)
        self.assertNotIn("remote text", str(raised.exception))

    async def test_failed_request_rejects_unsafe_error_code(self):
        client = self.make_client()
        transport = Mock(
            side_effect=[
                {"request_id": "req_001", "status": "queued"},
                {
                    "request_id": "req_001",
                    "status": "failed",
                    "action": None,
                    "error": {
                        "code": "secret value\ninternal path",
                        "retryable": False,
                    },
                },
            ]
        )
        with (
            patch.dict(os.environ, {"TEST_DSH_GATEWAY_TOKEN": TOKEN}),
            patch.object(client, "_request_json", transport),
            self.assertRaises(DshGatewayRequestError) as raised,
        ):
            await client.generate_reply(make_context())

        self.assertEqual(raised.exception.code, "unknown")
        self.assertNotIn("secret value", str(raised.exception))

    async def test_poll_timeout_cancels_request(self):
        client = self.make_client(
            poll_interval_seconds=0.001,
            request_timeout_seconds=0.01,
        )

        def transport(_method, path, _payload, _token):
            if path == "/v1/requests":
                return {"request_id": "req_001", "status": "queued"}
            return {"request_id": "req_001", "status": "running"}

        client.cancel_request = AsyncMock(return_value={"status": "cancelled"})
        with (
            patch.dict(os.environ, {"TEST_DSH_GATEWAY_TOKEN": TOKEN}),
            patch.object(client, "_request_json", side_effect=transport),
            self.assertRaises(DshGatewayTimeoutError),
        ):
            await client.generate_reply(make_context())

        client.cancel_request.assert_awaited_once_with("req_001")

    async def test_task_cancellation_cancels_gateway_request(self):
        client = self.make_client(poll_interval_seconds=1.0)

        def transport(_method, path, _payload, _token):
            if path == "/v1/requests":
                return {"request_id": "req_001", "status": "queued"}
            return {"request_id": "req_001", "status": "running"}

        client.cancel_request = AsyncMock(return_value={"status": "cancelled"})
        with (
            patch.dict(os.environ, {"TEST_DSH_GATEWAY_TOKEN": TOKEN}),
            patch.object(client, "_request_json", side_effect=transport),
        ):
            task = asyncio.create_task(client.generate_reply(make_context()))
            await asyncio.sleep(0.02)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        client.cancel_request.assert_awaited_once_with("req_001")

    async def test_delivery_receipt_is_posted_without_message_content(self):
        client = self.make_client()
        transport = Mock(return_value={"action_id": "act_001", "status": "sent"})
        with (
            patch.dict(os.environ, {"TEST_DSH_GATEWAY_TOKEN": TOKEN}),
            patch.object(client, "_request_json", transport),
        ):
            await client.record_delivery("act_001", status="sent")

        method, path, payload, token = transport.call_args.args
        self.assertEqual(method, "POST")
        self.assertEqual(path, "/v1/deliveries/act_001/receipt")
        self.assertEqual(payload["action_id"], "act_001")
        self.assertEqual(payload["status"], "sent")
        self.assertNotIn("text", payload)
        self.assertEqual(token, TOKEN)

    async def test_session_reset_is_bound_to_current_scope(self):
        client = self.make_client()
        transport = Mock(
            return_value={
                "generation": 1,
                "reset_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        with (
            patch.dict(os.environ, {"TEST_DSH_GATEWAY_TOKEN": TOKEN}),
            patch.object(client, "_request_json", transport),
        ):
            generation = await client.reset_session(make_context())

        self.assertEqual(generation, 1)
        method, path, payload, token = transport.call_args.args
        self.assertEqual(method, "POST")
        self.assertEqual(path, "/v1/sessions/reset")
        self.assertEqual(payload["bot_id"], "nyar-qqbot")
        self.assertEqual(payload["scope"], {"kind": "group", "scope_id": "group-1"})
        self.assertNotIn("sender", payload)
        self.assertNotIn("text", payload)
        self.assertEqual(token, TOKEN)

    async def test_missing_token_fails_before_http_call(self):
        client = self.make_client()
        transport = Mock()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(client, "_request_json", transport),
            self.assertRaises(DshGatewayConfigurationError),
        ):
            await client.generate_reply(make_context())

        transport.assert_not_called()

    def test_non_loopback_gateway_is_rejected(self):
        with self.assertRaises(DshGatewayConfigurationError):
            DshGatewayClientConfig(base_url="https://gateway.example.com").validate()

    def test_gateway_url_with_extra_components_is_rejected(self):
        for base_url in (
            "http://127.0.0.1:8765/api",
            "http://127.0.0.1:8765/?token=secret",
            "http://127.0.0.1:8765/#fragment",
        ):
            with self.subTest(base_url=base_url):
                with self.assertRaises(DshGatewayConfigurationError):
                    DshGatewayClientConfig(base_url=base_url).validate()

    def test_invalid_token_environment_name_is_rejected(self):
        with self.assertRaises(DshGatewayConfigurationError):
            DshGatewayClientConfig(token_env="TOKEN=secret").validate()


if __name__ == "__main__":
    unittest.main()
