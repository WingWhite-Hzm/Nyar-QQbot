import asyncio
import logging
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any

from nyar_bot.ai.llama_cpp_client import (
    LlamaCppChatConfig,
    LlamaCppClient,
    LlamaCppError,
)
from nyar_bot.ai.memory import (
    MemoryIdentity,
    MemoryStoreError,
    ShortTermMemoryStore,
    memory_identity_from_context,
)
from nyar_bot.ai.prompt_builder import PromptBuildError, PromptBuilder
from nyar_bot.config import AiConfig
from nyar_bot.core.context import MessageContext
from nyar_bot.storage.json_store import StorageError


_log = logging.getLogger(__name__)


class AiRuntimeError(Exception):
    """AI 运行时错误基类；命令层负责把它转换成用户可读回复。"""


class AiServerUnavailableError(AiRuntimeError):
    pass


class AiNoModelsError(AiRuntimeError):
    pass


class AiPromptBuildRuntimeError(AiRuntimeError):
    pass


class AiChatTimeoutError(AiRuntimeError):
    pass


class AiChatFailedError(AiRuntimeError):
    pass


class AiEmptyReplyError(AiRuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class AiRuntimeResult:
    """一次 AI 回复的结果，保留身份信息便于后续扩展日志和记忆整理。"""

    reply: str
    memory_identity: MemoryIdentity


class AiRuntime:
    """集中管理本地 AI 调用、prompt 构建和短时记忆写入。"""

    def __init__(
        self,
        *,
        config: AiConfig,
        client: Any = None,
        sensory_store=None,
        short_term_store: ShortTermMemoryStore | None = None,
        message_recorder=None,
        task_lock=None,
    ):
        self.config = config
        self.client = client
        self.sensory_store = sensory_store
        self.short_term_store = short_term_store
        self.message_recorder = message_recorder
        self.task_lock = task_lock

    def chat(self, context: MessageContext, prompt: str) -> AiRuntimeResult:
        """同步执行一次 AI 回复；适合单元测试和兼容旧命令入口。"""
        client = self.client or LlamaCppClient(
            LlamaCppChatConfig.from_ai_config(self.config)
        )
        with self._task_guard():
            self._check_models(client)
            memory_identity = self._memory_identity(context)
            messages = self._build_messages(context, prompt, memory_identity)
            reply = self._chat(client, messages)

        # 记忆写入失败时不影响本次回复发送，避免存储波动拖垮聊天主流程。
        try:
            self._record_short_term_memory(context, prompt, reply, memory_identity)
        except Exception as error:
            _log.warning("AI 短时记忆写入失败：%s", error)
        return AiRuntimeResult(reply=reply, memory_identity=memory_identity)

    async def chat_async(
        self,
        context: MessageContext,
        prompt: str,
    ) -> AiRuntimeResult:
        """在线程中执行阻塞 HTTP 调用，避免卡住 botpy 事件循环。"""
        return await asyncio.to_thread(self.chat, context, prompt)

    def _check_models(self, client) -> None:
        try:
            models = client.list_models()
        except LlamaCppError as error:
            raise AiServerUnavailableError(str(error)) from error
        if not models:
            raise AiNoModelsError("llama.cpp 没有返回可用模型")

    def _build_messages(
        self,
        context: MessageContext,
        prompt: str,
        memory_identity: MemoryIdentity,
    ):
        try:
            prompt_builder = PromptBuilder(
                self.config,
                sensory_store=self.sensory_store,
                short_term_store=self.short_term_store,
            )
            return prompt_builder.build_messages(
                prompt,
                dynamic_scope_key=context.user_key(),
                exclude_message_id=context.message_id,
                current_identity=memory_identity,
            )
        except (
            OSError,
            MemoryStoreError,
            PromptBuildError,
            StorageError,
            ValueError,
        ) as error:
            raise AiPromptBuildRuntimeError(str(error)) from error

    def _chat(self, client, messages) -> str:
        try:
            reply = client.chat(messages).strip()
        except LlamaCppError as error:
            message = str(error)
            if "超时" in message:
                raise AiChatTimeoutError(message) from error
            raise AiChatFailedError(message) from error

        if not reply:
            raise AiEmptyReplyError("AI 没有返回可发送内容")
        return reply

    def _record_short_term_memory(
        self,
        context: MessageContext,
        prompt: str,
        reply: str,
        memory_identity: MemoryIdentity,
    ) -> None:
        short_term_store = self.short_term_store or ShortTermMemoryStore(
            self.config.short_term_memory_path,
            max_entries=self.config.short_term_memory_max_entries,
            max_chars=self.config.short_term_memory_max_chars,
            compact_recent_entries=self.config.short_term_memory_compact_recent_entries,
            summary_max_chars=self.config.short_term_memory_summary_max_chars,
        )
        short_term_store.append_exchange(
            context,
            prompt=prompt,
            reply=reply,
            identity=memory_identity,
        )

    def _memory_identity(self, context: MessageContext) -> MemoryIdentity:
        display_info = {}
        if self.message_recorder is not None:
            display_info = self.message_recorder.get_display_name_info(context)
        return memory_identity_from_context(
            context,
            display_name=str(display_info.get("display_name", "")),
            display_name_source=str(display_info.get("display_name_source", "fallback")),
        )

    def _task_guard(self):
        if self.task_lock is None:
            return nullcontext()
        return self.task_lock
