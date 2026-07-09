from pathlib import Path

from nyar_bot.ai.llama_cpp_client import ChatMessage
from nyar_bot.config import AiConfig
from nyar_bot.storage.json_store import JsonStore


DEFAULT_SYSTEM_PROMPT = (
    "你是 QQ 跑团骰娘的本地 AI 助手。请用简洁中文回答，不要展示思考过程。"
)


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
    """保存运行时动态记忆；数据放在 data 下，不提交到仓库。"""

    def __init__(self, file_path: str | Path = "data/ai_memory/dynamic_memory.json"):
        self.store = JsonStore(file_path)

    def get_memory(self, scope_key: str) -> str:
        normalized_key = self._normalize_scope_key(scope_key)
        memory_data = self.store.load().get(normalized_key, {})
        if not isinstance(memory_data, dict):
            return ""
        return str(memory_data.get("content", "")).strip()

    def set_memory(self, scope_key: str, content: str) -> None:
        normalized_key = self._normalize_scope_key(scope_key)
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
    ):
        self.config = config
        self.static_store = static_store or StaticPromptStore(config)
        self.dynamic_store = dynamic_store or DynamicMemoryStore(config.dynamic_memory_path)

    def build_messages(
        self,
        user_content: str,
        *,
        dynamic_scope_key: str = "",
    ) -> list[ChatMessage]:
        """生成一次聊天请求所需 messages；动态记忆为空时自动跳过。"""
        sections = [self.static_store.load_system_prompt()]

        static_memory = self.static_store.load_static_memory()
        if static_memory:
            sections.append(f"静态记忆：\n{static_memory}")

        if dynamic_scope_key:
            dynamic_memory = self.dynamic_store.get_memory(dynamic_scope_key)
            if dynamic_memory:
                sections.append(f"动态记忆：\n{dynamic_memory}")

        return [
            ChatMessage("system", "\n\n".join(section for section in sections if section)),
            ChatMessage("user", user_content.strip()),
        ]
