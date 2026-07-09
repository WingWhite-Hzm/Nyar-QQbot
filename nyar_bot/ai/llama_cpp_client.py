import json
import re
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from nyar_bot.config import AiConfig


class LlamaCppError(Exception):
    """调用本地 llama.cpp 服务失败。"""


@dataclass(frozen=True, slots=True)
class ChatMessage:
    """OpenAI-compatible chat message。"""

    role: str
    content: str

    def to_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


@dataclass(frozen=True, slots=True)
class LlamaCppChatConfig:
    """连接本地 llama.cpp server 的最小配置。"""

    base_url: str = "http://127.0.0.1:8080/v1"
    model: str = "qwen3-8b-q4_k_m"
    timeout_seconds: float = 300.0
    temperature: float = 0.7
    max_tokens: int = 512
    strip_reasoning: bool = True

    def endpoint(self, path: str) -> str:
        return f"{self.base_url.rstrip('/')}/{path.lstrip('/')}"

    @classmethod
    def from_ai_config(cls, config: AiConfig) -> "LlamaCppChatConfig":
        return cls(
            base_url=config.base_url,
            model=config.model,
            timeout_seconds=config.timeout_seconds,
            temperature=config.temperature,
            max_tokens=config.max_tokens,
            strip_reasoning=config.strip_reasoning,
        )


class LlamaCppClient:
    """通过 OpenAI-compatible HTTP API 调用 llama.cpp server。"""

    def __init__(self, config: LlamaCppChatConfig | None = None):
        self.config = config or LlamaCppChatConfig()

    def chat(
        self,
        messages: list[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        """发送一次非流式聊天请求，并返回 assistant 的文本回复。"""
        payload = {
            "model": self.config.model,
            "messages": [message.to_dict() for message in messages],
            "temperature": self.config.temperature if temperature is None else temperature,
            "max_tokens": self.config.max_tokens if max_tokens is None else max_tokens,
            "stream": False,
        }
        data = self._post_json("chat/completions", payload)

        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as error:
            raise LlamaCppError(f"llama.cpp 返回格式不符合预期：{data}") from error

        reply = str(content).strip()
        if self.config.strip_reasoning:
            return strip_thinking_blocks(reply)
        return reply

    def list_models(self) -> list[str]:
        """读取 server 当前暴露的模型名，用于连通性检查。"""
        data = self._get_json("models")
        models = data.get("data", [])
        if not isinstance(models, list):
            raise LlamaCppError(f"模型列表格式不符合预期：{data}")
        return [
            str(model.get("id", "")).strip()
            for model in models
            if isinstance(model, dict) and str(model.get("id", "")).strip()
        ]

    def _get_json(self, path: str) -> dict[str, Any]:
        request = urllib.request.Request(
            self.config.endpoint(path),
            headers={"Accept": "application/json"},
            method="GET",
        )
        return self._open_json(request)

    def _post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.config.endpoint(path),
            data=body,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        return self._open_json(request)

    def _open_json(self, request: urllib.request.Request) -> dict[str, Any]:
        try:
            with urllib.request.urlopen(
                request,
                timeout=self.config.timeout_seconds,
            ) as response:
                raw_body = response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", errors="replace")
            raise LlamaCppError(
                f"llama.cpp HTTP {error.code}：{body}"
            ) from error
        except urllib.error.URLError as error:
            if isinstance(error.reason, (TimeoutError, socket.timeout)):
                raise LlamaCppError("llama.cpp 请求超时") from error
            raise LlamaCppError(f"无法连接 llama.cpp：{error.reason}") from error
        except (TimeoutError, socket.timeout) as error:
            raise LlamaCppError("llama.cpp 请求超时") from error

        try:
            data = json.loads(raw_body)
        except json.JSONDecodeError as error:
            raise LlamaCppError(f"llama.cpp 返回的不是 JSON：{raw_body}") from error
        if not isinstance(data, dict):
            raise LlamaCppError(f"llama.cpp JSON 根对象不是字典：{data}")
        return data


def strip_thinking_blocks(content: str) -> str:
    """移除 Qwen3 等模型可能返回的 thinking 标签，避免直接发进 QQ 聊天。"""
    cleaned = re.sub(
        r"\s*<think>.*?</think>\s*",
        "\n",
        content,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return cleaned.strip()
