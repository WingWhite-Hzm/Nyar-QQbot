import json
import unittest
from unittest.mock import MagicMock, patch

from nyar_bot.ai.llama_cpp_client import (
    ChatMessage,
    LlamaCppChatConfig,
    LlamaCppClient,
    LlamaCppError,
    strip_thinking_blocks,
)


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
                )
            )
            reply = client.chat([ChatMessage("user", "你好")])

        request = urlopen.call_args.args[0]
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(reply, "你好，我是本地模型。")
        self.assertEqual(request.full_url, "http://localhost:8080/v1/chat/completions")
        self.assertEqual(payload["model"], "test-model")
        self.assertEqual(payload["messages"], [{"role": "user", "content": "你好"}])
        self.assertFalse(payload["stream"])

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


def make_response(data: dict) -> MagicMock:
    response = MagicMock()
    response.__enter__.return_value.read.return_value = json.dumps(
        data,
        ensure_ascii=False,
    ).encode("utf-8")
    return response


if __name__ == "__main__":
    unittest.main()
