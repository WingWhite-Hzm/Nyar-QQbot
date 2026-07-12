import json
import os
import re
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from nyar_bot.config import AiConfig


class ModelApiError(Exception):
    """调用 OpenAI-compatible 模型 API 失败。"""


@dataclass(frozen=True, slots=True)
class ChatMessage:
    """OpenAI-compatible chat message。"""

    role: str
    content: str

    def to_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


@dataclass(frozen=True, slots=True)
class ModelApiChatConfig:
    """连接 OpenAI-compatible 模型服务的最小配置。"""

    base_url: str = "http://127.0.0.1:8080/v1"
    model: str = "qwen3-8b-q4_k_m"
    timeout_seconds: float = 300.0
    temperature: float = 0.7
    max_tokens: int = 512
    top_p: float | None = 0.95
    top_k: int | None = 40
    min_p: float | None = 0.05
    repeat_penalty: float | None = 1.05
    strip_reasoning: bool = True
    api_key: str = ""
    api_key_env: str = ""
    api_key_header: str = "Authorization"
    api_key_prefix: str = "Bearer"
    provider_label: str = "llama.cpp"

    def endpoint(self, path: str) -> str:
        return f"{self.base_url.rstrip('/')}/{path.lstrip('/')}"

    def auth_headers(self) -> dict[str, str]:
        """按配置生成鉴权头；本地 llama.cpp 默认不需要鉴权。"""
        env_api_key = os.getenv(self.api_key_env, "") if self.api_key_env else ""
        api_key = (self.api_key or env_api_key).strip()
        if not api_key:
            return {}
        prefix = f"{self.api_key_prefix} " if self.api_key_prefix else ""
        return {self.api_key_header: f"{prefix}{api_key}".strip()}

    @classmethod
    def from_ai_config(cls, config: AiConfig) -> "ModelApiChatConfig":
        return cls(
            base_url=config.base_url,
            model=config.model,
            timeout_seconds=config.timeout_seconds,
            temperature=config.temperature,
            max_tokens=config.max_tokens,
            top_p=config.top_p,
            top_k=config.top_k,
            min_p=config.min_p,
            repeat_penalty=config.repeat_penalty,
            strip_reasoning=config.strip_reasoning,
            api_key=config.api_key,
            api_key_env=config.api_key_env,
            api_key_header=config.api_key_header,
            api_key_prefix=config.api_key_prefix,
            provider_label="llama.cpp" if config.backend == "llama_cpp" else "模型 API",
        )


class ModelApiClient:
    """通过 OpenAI-compatible HTTP API 调用本地或远程模型服务。"""

    def __init__(self, config: ModelApiChatConfig | None = None):
        self.config = config or ModelApiChatConfig()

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
        # llama.cpp 会读取这些采样参数；设为 None 时跳过，便于兼容不支持的外部 API。
        for name, value in {
            "top_p": self.config.top_p,
            "top_k": self.config.top_k,
            "min_p": self.config.min_p,
            "repeat_penalty": self.config.repeat_penalty,
        }.items():
            if value is not None:
                payload[name] = value
        data = self._post_json("chat/completions", payload)

        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as error:
            raise ModelApiError(
                f"{self.config.provider_label} 返回格式不符合预期：{data}"
            ) from error

        reply = _content_to_text(content).strip()
        if self.config.strip_reasoning:
            return strip_thinking_blocks(reply)
        return reply

    def list_models(self) -> list[str]:
        """读取服务端当前暴露的模型名，用于连通性检查。"""
        data = self._get_json("models")
        models = data.get("data", [])
        if not isinstance(models, list):
            raise ModelApiError(f"模型列表格式不符合预期：{data}")
        return [
            str(model.get("id", "")).strip()
            for model in models
            if isinstance(model, dict) and str(model.get("id", "")).strip()
        ]

    def _get_json(self, path: str) -> dict[str, Any]:
        request = urllib.request.Request(
            self.config.endpoint(path),
            headers={
                "Accept": "application/json",
                **self.config.auth_headers(),
            },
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
                **self.config.auth_headers(),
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
            raise ModelApiError(
                f"{self.config.provider_label} HTTP {error.code}：{body}"
            ) from error
        except urllib.error.URLError as error:
            if isinstance(error.reason, (TimeoutError, socket.timeout)):
                raise ModelApiError(f"{self.config.provider_label} 请求超时") from error
            raise ModelApiError(
                f"无法连接 {self.config.provider_label}：{error.reason}"
            ) from error
        except (TimeoutError, socket.timeout) as error:
            raise ModelApiError(f"{self.config.provider_label} 请求超时") from error

        try:
            data = json.loads(raw_body)
        except json.JSONDecodeError as error:
            raise ModelApiError(
                f"{self.config.provider_label} 返回的不是 JSON：{raw_body}"
            ) from error
        if not isinstance(data, dict):
            raise ModelApiError(
                f"{self.config.provider_label} JSON 根对象不是字典：{data}"
            )
        return data


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        # 兼容部分 API 把 message.content 返回为分段文本数组的情况。
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text") or item.get("content")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    return str(content)


def strip_thinking_blocks(content: str) -> str:
    """移除 Qwen3 等模型可能返回的 thinking 标签，避免直接发进 QQ 聊天。"""
    cleaned = re.sub(
        r"\s*<think>.*?</think>\s*",
        "\n",
        content,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return cleaned.strip()
