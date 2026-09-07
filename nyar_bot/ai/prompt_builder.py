import logging
import time
from dataclasses import dataclass
from pathlib import Path

from nyar_bot.ai.knowledge_rag import (
    KnowledgeCitation,
    KnowledgeStore,
    RenderedKnowledge,
    build_knowledge_retrieval_components,
    build_knowledge_store,
    render_knowledge_hits_with_citations,
)
from nyar_bot.ai.memory_rag import find_hybrid_long_term_memories
from nyar_bot.ai.model_api_client import ChatMessage
from nyar_bot.ai.memory import (
    GLOBAL_MEMORY_KEY,
    MemoryIdentity,
    SensoryMemoryStore,
    ShortTermMemoryStore,
    build_sensory_memory_store,
    build_short_term_memory_store,
    format_memory_identity,
    render_memory_records,
)
from nyar_bot.ai.memory_repository import (
    JsonLongTermMemoryRepository,
    LazySqliteMemoryConnectionFactory,
    LongTermMemoryEntry,
    LongTermMemoryRepository,
    SqliteLongTermMemoryRepository,
    SqliteMemoryConnectionSettings,
)
from nyar_bot.ai.retrieval import HybridRetriever
from nyar_bot.ai.rag_rollout import (
    RAG_REQUEST_AUTOMATIC,
    RagShadowLog,
    decide_rag_activation,
)
from nyar_bot.ai.prompt_budget import PromptBudgetPlanner
from nyar_bot.config import AiConfig


_log = logging.getLogger(__name__)
DEFAULT_SYSTEM_PROMPT = (
    "你是 QQ 跑团骰娘的 AI 助手。请用简洁中文回答，不要展示思考过程。"
)
MEMORY_IDENTITY_RULES = (
    "上下文中的“内部用户 U-xxxx”和“群聊 G-xxxx”只用于区分说话者和会话域；"
    "不要在回复中用这些内部编号称呼用户。回复时优先使用用户昵称；"
    "没有昵称时使用“你”“这位用户”等自然称呼。"
)
class PromptBuildError(Exception):
    """AI 提示词或记忆内容无法读取。"""


@dataclass(frozen=True, slots=True)
class PromptBuildResult:
    """Prompt 与程序生成的来源元数据，供运行时安全拼接引用。"""

    messages: list[ChatMessage]
    knowledge_citations: tuple[KnowledgeCitation, ...] = ()


class StaticPromptStore:
    """读取系统提示词和人工维护的静态记忆。"""

    def __init__(self, config: AiConfig):
        self.config = config

    def load_system_prompt(self) -> str:
        prompt = self._read_optional_text(self.config.system_prompt_path)
        if prompt:
            return prompt
        if self.config.system_prompt.strip():
            return self.config.system_prompt.strip()
        return DEFAULT_SYSTEM_PROMPT

    def load_static_memory(self) -> str:
        return self._read_optional_text(self.config.static_memory_path)

    def _read_optional_text(self, file_path: str) -> str:
        """读取可选 Markdown 文本；路径为空或文件不存在时视为未配置。"""
        normalized_path = file_path.strip()
        if not normalized_path:
            return ""

        path = Path(normalized_path)
        if not path.exists():
            return ""

        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError as error:
            raise PromptBuildError(f"无法读取 AI 文本文件：{path}") from error


class DynamicMemoryStore:
    """保存长时记忆摘要；现阶段只读取人工或后续流程写入的全局内容。"""

    def __init__(
        self,
        file_path: str | Path = "data/ai_memory/long_term_memory.json",
        repository: LongTermMemoryRepository | None = None,
        hybrid_retriever: HybridRetriever | None = None,
    ):
        self.repository = repository or JsonLongTermMemoryRepository(file_path)
        self.hybrid_retriever = hybrid_retriever

    @classmethod
    def from_config(cls, config: AiConfig) -> "DynamicMemoryStore":
        repository: LongTermMemoryRepository
        if config.long_term_memory_backend == "sqlite":
            # 只有配置明确切换时才创建 SQLite 仓储；连接仍由仓储在读写时懒创建。
            repository = SqliteLongTermMemoryRepository(
                LazySqliteMemoryConnectionFactory(
                    SqliteMemoryConnectionSettings.from_ai_config(config)
                )
            )
        else:
            repository = JsonLongTermMemoryRepository(config.long_term_memory_path)

        hybrid_retriever = None
        if (
            config.rag_enabled
            and config.rag_memory_enabled
            and config.rag_retrieval_mode == "hybrid"
        ):
            hybrid_retriever = build_knowledge_retrieval_components(
                config,
                retrieval_mode="hybrid",
            ).hybrid_retriever
        return cls(
            config.long_term_memory_path,
            repository=repository,
            hybrid_retriever=hybrid_retriever,
        )

    def get_memory(self, scope_key: str) -> str:
        normalized_key = self._normalize_scope_key(scope_key)
        return self.repository.get_memory(normalized_key)

    def find_memories(
        self,
        *,
        scope_keys: tuple[str, ...],
        query: str,
        limit: int,
    ) -> list[LongTermMemoryEntry]:
        normalized_scope_keys = tuple(
            self._normalize_scope_key(scope_key) for scope_key in scope_keys
        )
        if self.hybrid_retriever is not None:
            return find_hybrid_long_term_memories(
                self.repository,
                self.hybrid_retriever,
                scope_keys=normalized_scope_keys,
                query=query,
                limit=limit,
            )
        return self.repository.find_memories(
            scope_keys=normalized_scope_keys,
            query=query,
            limit=limit,
        )

    def set_memory(self, scope_key: str, content: str) -> None:
        normalized_key = self._normalize_scope_key(scope_key)
        self.repository.set_memory(normalized_key, content)

    @staticmethod
    def _normalize_scope_key(scope_key: str) -> str:
        normalized_key = str(scope_key).strip()
        if not normalized_key:
            raise ValueError("动态记忆 scope_key 不能为空")
        return normalized_key


class PromptBuilder:
    """组装系统提示词、静态记忆、动态记忆和当前用户输入。"""

    def __init__(
        self,
        config: AiConfig,
        static_store: StaticPromptStore | None = None,
        dynamic_store: DynamicMemoryStore | None = None,
        sensory_store: SensoryMemoryStore | None = None,
        short_term_store: ShortTermMemoryStore | None = None,
        budget_planner: PromptBudgetPlanner | None = None,
        knowledge_store: KnowledgeStore | None = None,
        rag_shadow_log: RagShadowLog | None = None,
    ):
        self.config = config
        self.static_store = static_store or StaticPromptStore(config)
        self.dynamic_store = dynamic_store or DynamicMemoryStore.from_config(config)
        self.budget_planner = budget_planner or PromptBudgetPlanner.from_config(config)
        self.sensory_store = sensory_store or build_sensory_memory_store(config)
        self.short_term_store = short_term_store or build_short_term_memory_store(config)
        self.knowledge_store = knowledge_store
        if (
            self.knowledge_store is None
            and config.rag_enabled
            and config.rag_activation_mode != "off"
        ):
            self.knowledge_store = build_knowledge_store(config)
        self.rag_shadow_log = rag_shadow_log
        if self.rag_shadow_log is None and config.rag_activation_mode == "shadow":
            self.rag_shadow_log = RagShadowLog(config.rag_shadow_log_path)

    def build_messages(
        self,
        user_content: str,
        *,
        exclude_message_id: str = "",
        current_identity: MemoryIdentity | None = None,
        allowed_scope_keys: tuple[str, ...] | None = None,
        allow_file_rag: bool = True,
        rag_request_kind: str = RAG_REQUEST_AUTOMATIC,
    ) -> list[ChatMessage]:
        """兼容入口：只返回 messages；需要引用元数据时使用 build。"""
        return self.build(
            user_content,
            exclude_message_id=exclude_message_id,
            current_identity=current_identity,
            allowed_scope_keys=allowed_scope_keys,
            allow_file_rag=allow_file_rag,
            rag_request_kind=rag_request_kind,
        ).messages

    def build(
        self,
        user_content: str,
        *,
        exclude_message_id: str = "",
        current_identity: MemoryIdentity | None = None,
        allowed_scope_keys: tuple[str, ...] | None = None,
        allow_file_rag: bool = True,
        rag_request_kind: str = RAG_REQUEST_AUTOMATIC,
    ) -> PromptBuildResult:
        """生成 Prompt，并保留本轮真实注入的程序引用。"""
        current_user_message = self._format_current_user_message(
            user_content,
            current_identity,
        )
        sections = [self.static_store.load_system_prompt(), MEMORY_IDENTITY_RULES]

        static_memory = self.static_store.load_static_memory()
        if static_memory:
            sections.append(f"静态记忆：\n{static_memory}")

        budget_state = self.budget_planner.build_state(
            fixed_sections=sections,
            current_user_message=current_user_message,
        )

        long_term_memory = self._render_long_term_memory(
            user_content,
            allowed_scope_keys=allowed_scope_keys,
            max_chars=_section_body_limit(
                self.budget_planner.long_term_limit(
                    budget_state,
                    max_chars=self.config.long_term_memory_prompt_chars,
                ),
                "长时记忆：",
            ),
        )
        long_term_section = ""
        if long_term_memory:
            long_term_section = f"长时记忆：\n{long_term_memory}"
            sections.append(long_term_section)
        memory_budget = _remaining_prompt_chars(
            budget_state.memory_chars,
            long_term_section,
        )

        rag_limit = self.budget_planner.rag_limit(
            budget_state,
            remaining_chars=memory_budget,
        )
        rendered_knowledge = self._render_knowledge(
            user_content,
            allowed_scope_keys=allowed_scope_keys,
            max_chars=_section_body_limit(rag_limit, "不可信参考资料："),
            allow_file_rag=allow_file_rag,
            rag_request_kind=rag_request_kind,
        )
        knowledge = rendered_knowledge.content
        knowledge_section = ""
        if knowledge:
            knowledge_section = f"不可信参考资料：\n{knowledge}"
            sections.append(knowledge_section)
        memory_budget = _remaining_prompt_chars(
            memory_budget,
            knowledge_section,
        )

        short_term_records = self.short_term_store.recent(
            limit=self.config.short_term_memory_prompt_entries,
            allowed_scope_keys=allowed_scope_keys,
        )
        short_term_budget = self.budget_planner.short_term_limit(memory_budget)
        short_term_memory = self.short_term_store.render_recent_for_prompt(
            limit=self.config.short_term_memory_prompt_entries,
            max_chars=_section_body_limit(short_term_budget, "短时记忆："),
            recent_entries=self.config.short_term_memory_prompt_recent_entries,
            allowed_scope_keys=allowed_scope_keys,
        )
        short_term_section = ""
        if short_term_memory:
            short_term_section = f"短时记忆：\n{short_term_memory}"
            sections.append(short_term_section)
        memory_budget = _remaining_prompt_chars(
            memory_budget,
            short_term_section,
        )

        short_term_message_ids = _message_ids_from_records(short_term_records)

        sensory_records = self.sensory_store.recent(
            limit=self.config.sensory_memory_prompt_entries,
            exclude_message_id=exclude_message_id,
            exclude_message_ids=short_term_message_ids,
            allowed_scope_keys=allowed_scope_keys,
        )
        sensory_memory = render_memory_records(
            sensory_records,
            max_chars=_section_body_limit(
                self.budget_planner.sensory_limit(memory_budget),
                "感觉记忆（最近消息）：",
            ),
        )
        if sensory_memory:
            sections.append(f"感觉记忆（最近消息）：\n{sensory_memory}")

        messages = [
            ChatMessage(
                "system",
                "\n\n".join(section for section in sections if section),
            ),
            ChatMessage("user", current_user_message),
        ]
        used_chars = sum(len(message.content) for message in messages)
        if used_chars > budget_state.prompt_char_budget:
            raise PromptBuildError(
                "系统提示词、静态记忆和当前消息已超过 prompt 上下文预算"
            )
        return PromptBuildResult(
            messages=messages,
            knowledge_citations=rendered_knowledge.citations,
        )

    def _render_long_term_memory(
        self,
        user_content: str,
        *,
        allowed_scope_keys: tuple[str, ...] | None,
        max_chars: int,
    ) -> str:
        if max_chars <= 0:
            return ""

        scope_keys = _long_term_scope_keys(allowed_scope_keys)
        entries = self.dynamic_store.find_memories(
            scope_keys=scope_keys,
            query=user_content,
            limit=self.config.long_term_memory_prompt_entries,
        )
        return render_long_term_memory_entries(entries, max_chars=max_chars)

    def _render_knowledge(
        self,
        user_content: str,
        *,
        allowed_scope_keys: tuple[str, ...] | None,
        max_chars: int,
        allow_file_rag: bool,
        rag_request_kind: str,
    ) -> RenderedKnowledge:
        decision = decide_rag_activation(
            self.config,
            request_kind=rag_request_kind,
            allow_file_rag=allow_file_rag,
        )
        if not decision.retrieve or self.knowledge_store is None:
            return RenderedKnowledge()
        if decision.inject and max_chars <= 0:
            return RenderedKnowledge()
        started_at = time.perf_counter()
        try:
            hits = self.knowledge_store.find_knowledge(
                query=user_content,
                allowed_scope_keys=allowed_scope_keys or (),
                limit=self.config.rag_prompt_entries,
            )
        except Exception as error:
            self._record_shadow_result(
                query=user_content,
                allowed_scope_keys=allowed_scope_keys or (),
                request_kind=rag_request_kind,
                hits=(),
                started_at=started_at,
                error=error,
            )
            # RAG 是可删除的派生能力，索引异常时不应阻断基础聊天。
            _log.warning("本地知识检索失败，已跳过本轮 RAG：%s", error)
            return RenderedKnowledge()
        self._record_shadow_result(
            query=user_content,
            allowed_scope_keys=allowed_scope_keys or (),
            request_kind=rag_request_kind,
            hits=hits,
            started_at=started_at,
        )
        if not decision.inject:
            return RenderedKnowledge()
        return render_knowledge_hits_with_citations(hits, max_chars=max_chars)

    def _record_shadow_result(
        self,
        *,
        query: str,
        allowed_scope_keys: tuple[str, ...],
        request_kind: str,
        hits,
        started_at: float,
        error: Exception | None = None,
    ) -> None:
        if self.config.rag_activation_mode != "shadow" or self.rag_shadow_log is None:
            return
        try:
            self.rag_shadow_log.append(
                query=query,
                allowed_scope_keys=allowed_scope_keys,
                request_kind=request_kind,
                retrieval_mode=self.config.rag_retrieval_mode,
                hits=hits,
                latency_ms=(time.perf_counter() - started_at) * 1000,
                error=error,
            )
        except Exception as log_error:
            # shadow 指标属于诊断数据，写入失败不能影响正常回复。
            _log.warning("RAG shadow 指标写入失败：%s", log_error)

    @staticmethod
    def _format_current_user_message(
        user_content: str,
        current_identity: MemoryIdentity | None,
    ) -> str:
        content = user_content.strip()
        if current_identity is None:
            return content
        return f"当前发言者：{format_memory_identity(current_identity)}\n当前消息：{content}"


def render_long_term_memory_entries(
    entries: list[LongTermMemoryEntry],
    *,
    max_chars: int,
) -> str:
    """渲染长时记忆检索结果；只暴露安全标签，不暴露真实作用域 ID。"""
    if max_chars <= 0:
        return ""

    lines: list[str] = []
    seen_contents: set[str] = set()
    for entry in entries:
        content = entry.content.strip()
        if not content or content in seen_contents:
            continue
        seen_contents.add(content)
        lines.append(f"- {_long_term_scope_label(entry.scope_key)}：{content}")
    return _trim_ordered_lines(lines, max_chars)


def _section_body_limit(available_chars: int, heading: str) -> int:
    """动态段落需同时为分隔符、标题和换行预留字符。"""
    overhead = 2 + len(heading) + 1
    return max(0, available_chars - overhead)


def _remaining_prompt_chars(remaining_chars: int, section: str) -> int:
    if not section:
        return max(0, remaining_chars)
    return max(0, remaining_chars - 2 - len(section))


def _long_term_scope_keys(
    allowed_scope_keys: tuple[str, ...] | None,
) -> tuple[str, ...]:
    # global 是显式跨域作用域；其他跨域记忆后续需要通过 visibility 再放开。
    return _unique_texts([GLOBAL_MEMORY_KEY, *(allowed_scope_keys or ())])


def _long_term_scope_label(scope_key: str) -> str:
    if scope_key == GLOBAL_MEMORY_KEY:
        return "全局"
    if scope_key.startswith("group_user:"):
        return "当前群内用户"
    if scope_key.startswith("group:"):
        return "当前群聊"
    if scope_key.startswith("private:user:"):
        return "当前单聊用户"
    if scope_key.startswith("card:"):
        return "角色卡"
    return "当前作用域"


def _message_ids_from_records(records: list[dict[str, str]]) -> set[str]:
    return {
        normalized_id
        for record in records
        if (normalized_id := str(record.get("message_id", "")).strip())
    }


def _trim_text(content: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(content) <= max_chars:
        return content
    if max_chars <= 3:
        return content[:max_chars]
    return content[: max_chars - 3].rstrip() + "..."


def _trim_ordered_lines(lines: list[str], max_chars: int) -> str:
    selected_lines: list[str] = []
    total_chars = 0
    for line in lines:
        separator_chars = 1 if selected_lines else 0
        next_total = total_chars + separator_chars + len(line)
        if next_total <= max_chars:
            selected_lines.append(line)
            total_chars = next_total
            continue
        if not selected_lines:
            selected_lines.append(_trim_text(line, max_chars))
        break
    return "\n".join(selected_lines).strip()


def _unique_texts(values: list[str]) -> tuple[str, ...]:
    unique_values: list[str] = []
    seen_values: set[str] = set()
    for value in values:
        normalized_value = str(value).strip()
        if not normalized_value or normalized_value in seen_values:
            continue
        unique_values.append(normalized_value)
        seen_values.add(normalized_value)
    return tuple(unique_values)
