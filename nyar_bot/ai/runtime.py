import asyncio
import logging
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any

from nyar_bot.ai.model_api_client import (
    ModelApiChatConfig,
    ModelApiClient,
    ModelApiError,
)
from nyar_bot.ai.memory import (
    MemoryIdentity,
    MemoryStoreError,
    ShortTermMemoryStore,
    allowed_memory_scope_keys_from_context,
    build_short_term_memory_store,
    memory_identity_from_context,
)
from nyar_bot.ai.knowledge_rag import KnowledgeCitation, append_knowledge_citations
from nyar_bot.ai.prompt_builder import PromptBuildError, PromptBuildResult, PromptBuilder
from nyar_bot.ai.rag_rollout import RAG_REQUEST_AUTOMATIC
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
    knowledge_citations: tuple[KnowledgeCitation, ...] = ()


class AiRuntime:
    """集中管理 AI 调用、prompt 构建和短时记忆写入。"""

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

    def chat(
        self,
        context: MessageContext,
        prompt: str,
        *,
        allow_file_rag: bool = True,
        rag_request_kind: str = RAG_REQUEST_AUTOMATIC,
    ) -> AiRuntimeResult:
        """同步执行一次 AI 回复。"""
        client = self.client or ModelApiClient(
            ModelApiChatConfig.from_ai_config(self.config)
        )
        with self._task_guard():
            self._check_models(client)
            memory_identity = self._memory_identity(context)
            prompt_result = self._build_prompt(
                context,
                prompt,
                memory_identity,
                allow_file_rag=allow_file_rag,
                rag_request_kind=rag_request_kind,
            )
            raw_reply = self._chat(client, prompt_result.messages)
            reply = append_knowledge_citations(
                raw_reply,
                prompt_result.knowledge_citations,
            )

        # 记忆写入失败时不影响本次回复发送，避免存储波动拖垮聊天主流程。
        try:
            # 程序引用只用于本轮对外回复，不回灌短时记忆，避免后续外部后端
            # 从历史上下文间接收到本地文件名或页码。
            self._record_short_term_memory(
                context,
                prompt,
                raw_reply,
                memory_identity,
            )
        except Exception as error:
            _log.warning("AI 短时记忆写入失败：%s", error)
        return AiRuntimeResult(
            reply=reply,
            memory_identity=memory_identity,
            knowledge_citations=prompt_result.knowledge_citations,
        )

    async def chat_async(
        self,
        context: MessageContext,
        prompt: str,
        *,
        allow_file_rag: bool = True,
        rag_request_kind: str = RAG_REQUEST_AUTOMATIC,
    ) -> AiRuntimeResult:
        """在线程中执行阻塞 HTTP 调用，避免卡住 botpy 事件循环。"""
        return await asyncio.to_thread(
            self.chat,
            context,
            prompt,
            allow_file_rag=allow_file_rag,
            rag_request_kind=rag_request_kind,
        )

    def _check_models(self, client) -> None:
        if not self.config.check_models:
            return
        try:
            models = client.list_models()
        except ModelApiError as error:
            raise AiServerUnavailableError(str(error)) from error
        if not models:
            raise AiNoModelsError("模型服务没有返回可用模型")

    def _build_prompt(
        self,
        context: MessageContext,
        prompt: str,
        memory_identity: MemoryIdentity,
        *,
        allow_file_rag: bool,
        rag_request_kind: str,
    ) -> PromptBuildResult:
        try:
            prompt_builder = PromptBuilder(
                self.config,
                sensory_store=self.sensory_store,
                short_term_store=self.short_term_store,
            )
            return prompt_builder.build(
                prompt,
                exclude_message_id=context.message_id,
                current_identity=memory_identity,
                allowed_scope_keys=allowed_memory_scope_keys_from_context(context),
                allow_file_rag=allow_file_rag,
                rag_request_kind=rag_request_kind,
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
        except ModelApiError as error:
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
        short_term_store = self.short_term_store or build_short_term_memory_store(
            self.config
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
