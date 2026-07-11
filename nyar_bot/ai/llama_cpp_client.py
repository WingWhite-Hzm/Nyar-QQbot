from nyar_bot.ai.model_api_client import (
    ChatMessage,
    ModelApiChatConfig,
    ModelApiClient,
    ModelApiError,
    strip_thinking_blocks,
)


# 兼容旧模块名：llama.cpp server 本身也是 OpenAI-compatible API。
LlamaCppError = ModelApiError
LlamaCppChatConfig = ModelApiChatConfig
LlamaCppClient = ModelApiClient


__all__ = [
    "ChatMessage",
    "LlamaCppChatConfig",
    "LlamaCppClient",
    "LlamaCppError",
    "strip_thinking_blocks",
]
