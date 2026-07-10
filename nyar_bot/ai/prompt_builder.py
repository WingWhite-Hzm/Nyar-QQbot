from pathlib import Path

from nyar_bot.ai.llama_cpp_client import ChatMessage
from nyar_bot.ai.memory import (
    GLOBAL_MEMORY_KEY,
    MemoryIdentity,
    SensoryMemoryStore,
    ShortTermMemoryStore,
    format_memory_identity,
    render_memory_records,
)
from nyar_bot.config import AiConfig
from nyar_bot.storage.json_store import JsonStore


DEFAULT_SYSTEM_PROMPT = (
    "你是 QQ 跑团骰娘的本地 AI 助手。请用简洁中文回答，不要展示思考过程。"
)
MEMORY_IDENTITY_RULES = (
    "上下文中的“内部用户 U-xxxx”和“群聊 G-xxxx”只用于区分说话者和会话域；"
    "不要在回复中用这些内部编号称呼用户。回复时优先使用用户昵称；"
    "没有昵称时使用“你”“这位用户”等自然称呼。"
)
PROMPT_CONTEXT_SAFETY_TOKENS = 768
PROMPT_CHARS_PER_TOKEN = 2
PROMPT_MEMORY_MIN_CHARS = 1200


class PromptBuildError(Exception):
    """AI 提示词或记忆内容无法读取。"""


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

    def __init__(self, file_path: str | Path = "data/ai_memory/long_term_memory.json"):
        self.store = JsonStore(file_path)

    def get_memory(self, scope_key: str) -> str:
        normalized_key = self._normalize_scope_key(scope_key)
        memory_data = self.store.load().get(normalized_key, {})
        if not isinstance(memory_data, dict):
            return ""
        return str(memory_data.get("content", "")).strip()

    def set_memory(self, scope_key: str, content: str) -> None:
        normalized_key = self._normalize_scope_key(scope_key)
        with self.store.locked():
            data = self.store.load()
            data[normalized_key] = {"content": content.strip()}
            self.store.save(data)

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
    ):
        self.config = config
        self.static_store = static_store or StaticPromptStore(config)
        self.dynamic_store = dynamic_store or DynamicMemoryStore(config.long_term_memory_path)
        self.sensory_store = sensory_store or SensoryMemoryStore(
            config.sensory_memory_path,
            max_entries=config.sensory_memory_max_entries,
            max_chars=config.sensory_memory_max_chars,
        )
        self.short_term_store = short_term_store or ShortTermMemoryStore(
            config.short_term_memory_path,
            max_entries=config.short_term_memory_max_entries,
            max_chars=config.short_term_memory_max_chars,
            compact_recent_entries=config.short_term_memory_compact_recent_entries,
            summary_max_chars=config.short_term_memory_summary_max_chars,
        )

    def build_messages(
        self,
        user_content: str,
        *,
        dynamic_scope_key: str = "",
        exclude_message_id: str = "",
        current_identity: MemoryIdentity | None = None,
    ) -> list[ChatMessage]:
        """生成一次聊天请求所需 messages；各层记忆为空时自动跳过。"""
        current_user_message = self._format_current_user_message(
            user_content,
            current_identity,
        )
        sections = [self.static_store.load_system_prompt(), MEMORY_IDENTITY_RULES]

        static_memory = self.static_store.load_static_memory()
        if static_memory:
            sections.append(f"静态记忆：\n{static_memory}")

        # 当前不按聊天域拆分长时记忆；dynamic_scope_key 只保留为兼容旧调用。
        memory_budget = self._dynamic_memory_char_budget(
            sections,
            current_user_message,
        )

        long_term_memory = self.dynamic_store.get_memory(GLOBAL_MEMORY_KEY)
        if long_term_memory:
            long_term_budget = min(
                self.config.long_term_memory_prompt_chars,
                max(0, memory_budget // 3),
            )
            long_term_memory = _trim_text(long_term_memory, long_term_budget)
            if long_term_memory:
                sections.append(
                    "长时记忆：\n"
                    f"{long_term_memory}"
                )
                memory_budget = max(0, memory_budget - len(long_term_memory))

        short_term_records = self.short_term_store.recent(
            limit=self.config.short_term_memory_prompt_entries,
        )
        short_term_budget = max(0, int(memory_budget * 0.65))
        short_term_memory = self.short_term_store.render_recent_for_prompt(
            limit=self.config.short_term_memory_prompt_entries,
            max_chars=short_term_budget,
            recent_entries=self.config.short_term_memory_prompt_recent_entries,
        )
        if short_term_memory:
            sections.append(f"短时记忆：\n{short_term_memory}")
            memory_budget = max(0, memory_budget - len(short_term_memory))

        short_term_message_ids = _message_ids_from_records(short_term_records)

        sensory_records = self.sensory_store.recent(
            limit=self.config.sensory_memory_prompt_entries,
            exclude_message_id=exclude_message_id,
            exclude_message_ids=short_term_message_ids,
        )
        sensory_memory = render_memory_records(
            sensory_records,
            max_chars=memory_budget,
        )
        if sensory_memory:
            sections.append(f"感觉记忆（最近消息）：\n{sensory_memory}")

        return [
            ChatMessage("system", "\n\n".join(section for section in sections if section)),
            ChatMessage("user", current_user_message),
        ]

    def _dynamic_memory_char_budget(
        self,
        fixed_sections: list[str],
        current_user_message: str,
    ) -> int:
        """按 llama.cpp 上下文窗口估算动态记忆可用字符数，避免多轮后挤占当前问题。"""
        prompt_char_budget = _estimate_prompt_char_budget(self.config)
        fixed_chars = len("\n\n".join(section for section in fixed_sections if section))
        fixed_chars += len(current_user_message)
        return max(0, prompt_char_budget - fixed_chars)

    @staticmethod
    def _format_current_user_message(
        user_content: str,
        current_identity: MemoryIdentity | None,
    ) -> str:
        content = user_content.strip()
        if current_identity is None:
            return content
        return f"当前发言者：{format_memory_identity(current_identity)}\n当前消息：{content}"


def _estimate_prompt_char_budget(config: AiConfig) -> int:
    usable_tokens = config.ctx_size - config.max_tokens - PROMPT_CONTEXT_SAFETY_TOKENS
    usable_tokens = max(PROMPT_MEMORY_MIN_CHARS // PROMPT_CHARS_PER_TOKEN, usable_tokens)
    return usable_tokens * PROMPT_CHARS_PER_TOKEN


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
