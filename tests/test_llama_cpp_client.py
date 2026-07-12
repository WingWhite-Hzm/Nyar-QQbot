import json
import os
import socket
import urllib.error
import unittest
from unittest.mock import MagicMock, patch

from nyar_bot.ai.llama_cpp_client import (
    ChatMessage,
    LlamaCppChatConfig,
    LlamaCppClient,
    LlamaCppError,
    strip_thinking_blocks,
)
from nyar_bot.config import AiConfig


class LlamaCppClientTest(unittest.TestCase):
    def test_chat_posts_openai_compatible_payload(self):
        response = make_response(
            {
                "choices": [
                    {"message": {"content": "你好，我是本地模型。"}}
                ]
            }
        )

        with patch("urllib.request.urlopen", return_value=response) as urlopen:
            client = LlamaCppClient(
                LlamaCppChatConfig(
                    base_url="http://localhost:8080/v1",
                    model="test-model",
                    temperature=0.2,
                    max_tokens=32,
                    top_p=0.85,
                    top_k=30,
                    min_p=0.04,
                    repeat_penalty=1.12,
                )
            )
            reply = client.chat([ChatMessage("user", "你好")])

        request = urlopen.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(reply, "你好，我是本地模型。")
        self.assertEqual(request.full_url, "http://localhost:8080/v1/chat/completions")
        self.assertEqual(payload["model"], "test-model")
        self.assertEqual(payload["messages"], [{"role": "user", "content": "你好"}])
        self.assertEqual(payload["temperature"], 0.2)
        self.assertEqual(payload["max_tokens"], 32)
        self.assertEqual(payload["top_p"], 0.85)
        self.assertEqual(payload["top_k"], 30)
        self.assertEqual(payload["min_p"], 0.04)
        self.assertEqual(payload["repeat_penalty"], 1.12)
        self.assertFalse(payload["stream"])

    def test_chat_omits_nullable_sampling_parameters(self):
        response = make_response(
            {"choices": [{"message": {"content": "回答"}}]}
        )

        with patch("urllib.request.urlopen", return_value=response) as urlopen:
            client = LlamaCppClient(
                LlamaCppChatConfig(
                    top_p=None,
                    top_k=None,
                    min_p=None,
                    repeat_penalty=None,
                )
            )
            client.chat([ChatMessage("user", "你好")])

        payload = json.loads(urlopen.call_args.args[0].data.decode("utf-8"))
        self.assertNotIn("top_p", payload)
        self.assertNotIn("top_k", payload)
        self.assertNotIn("min_p", payload)
        self.assertNotIn("repeat_penalty", payload)

    def test_chat_adds_api_key_from_environment(self):
        response = make_response(
            {"choices": [{"message": {"content": "远程 API 回复"}}]}
        )

        with patch.dict(os.environ, {"NYAR_MODEL_API_KEY": "secret-value"}):
            with patch("urllib.request.urlopen", return_value=response) as urlopen:
                client = LlamaCppClient(
                    LlamaCppChatConfig(
                        base_url="https://api.example.com/v1",
                        model="remote-model",
                        api_key_env="NYAR_MODEL_API_KEY",
                        provider_label="模型 API",
                    )
                )
                reply = client.chat([ChatMessage("user", "你好")])

        request = urlopen.call_args.args[0]
        self.assertEqual(reply, "远程 API 回复")
        self.assertEqual(request.full_url, "https://api.example.com/v1/chat/completions")
        self.assertEqual(request.headers["Authorization"], "Bearer secret-value")

    def test_list_models_reads_model_ids(self):
        response = make_response(
            {
                "data": [
                    {"id": "qwen3-8b-q4_k_m"},
                    {"id": ""},
                    {"object": "model"},
                ]
            }
        )

        with patch("urllib.request.urlopen", return_value=response):
            client = LlamaCppClient()
            self.assertEqual(client.list_models(), ["qwen3-8b-q4_k_m"])

    def test_chat_rejects_unexpected_response_shape(self):
        with patch("urllib.request.urlopen", return_value=make_response({})):
            client = LlamaCppClient()

            with self.assertRaisesRegex(LlamaCppError, "返回格式不符合预期"):
                client.chat([ChatMessage("user", "你好")])

    def test_chat_treats_wrapped_socket_timeout_as_timeout(self):
        with patch(
            "urllib.request.urlopen",
            side_effect=urllib.error.URLError(socket.timeout("timed out")),
        ):
            client = LlamaCppClient()

            with self.assertRaisesRegex(LlamaCppError, "请求超时"):
                client.chat([ChatMessage("user", "你好")])

    def test_chat_strips_thinking_tags_by_default(self):
        response = make_response(
            {
                "choices": [
                    {"message": {"content": "<think>\n推理\n</think>\n回答"}}
                ]
            }
        )

        with patch("urllib.request.urlopen", return_value=response):
            client = LlamaCppClient()
            self.assertEqual(client.chat([ChatMessage("user", "你好")]), "回答")

    def test_strip_thinking_blocks_handles_empty_tags(self):
        self.assertEqual(
            strip_thinking_blocks("<think>\n\n</think>\n\n我已准备好。"),
            "我已准备好。",
        )

    def test_chat_config_can_be_created_from_ai_config(self):
        config = LlamaCppChatConfig.from_ai_config(
            AiConfig(
                base_url="http://localhost:8081/v1",
                model="custom-model",
                timeout_seconds=300,
                temperature=0.1,
                max_tokens=128,
                top_p=0.9,
                top_k=20,
                min_p=0.03,
                repeat_penalty=1.15,
                api_key="inline-key",
                api_key_env="NYAR_MODEL_API_KEY",
                api_key_header="X-API-Key",
                api_key_prefix="",
                backend="api",
                strip_reasoning=False,
            )
        )

        self.assertEqual(config.base_url, "http://localhost:8081/v1")
        self.assertEqual(config.model, "custom-model")
        self.assertEqual(config.timeout_seconds, 300)
        self.assertEqual(config.temperature, 0.1)
        self.assertEqual(config.max_tokens, 128)
        self.assertEqual(config.top_p, 0.9)
        self.assertEqual(config.top_k, 20)
        self.assertEqual(config.min_p, 0.03)
        self.assertEqual(config.repeat_penalty, 1.15)
        self.assertEqual(config.api_key, "inline-key")
        self.assertEqual(config.api_key_env, "NYAR_MODEL_API_KEY")
        self.assertEqual(config.api_key_header, "X-API-Key")
        self.assertEqual(config.api_key_prefix, "")
        self.assertEqual(config.provider_label, "模型 API")
        self.assertFalse(config.strip_reasoning)


def make_response(data: dict) -> MagicMock:
    response = MagicMock()
    response.__enter__.return_value.read.return_value = json.dumps(
        data,
        ensure_ascii=False,
    ).encode("utf-8")
    return response


if __name__ == "__main__":
    unittest.main()
