import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nyar_bot.core.context import MessageContext
from nyar_bot.storage.json_store import JsonStore


DEFAULT_TRIGGER_KEYWORDS = ("奈亚子",)
COMMAND_MESSAGE_PATTERN = re.compile(r"^[./][a-zA-Z]+")


@dataclass(frozen=True, slots=True)
class AiChatTriggerDecision:
    """触发判断结果；reason 仅用于日志和测试，不直接暴露给用户。"""

    should_reply: bool
    reason: str = ""


def chat_domain_key(context: MessageContext) -> str:
    """聊天域开关：群聊按群保存，单聊按用户保存。"""
    if context.is_group_chat():
        return f"group:{context.group_id or context.chat_id}"
    return f"private:user:{context.user_id or context.private_id or context.chat_id}"


def is_command_message(content: str) -> bool:
    return bool(COMMAND_MESSAGE_PATTERN.match(content.strip()))


class AiChatStateStore:
    """持久化每个聊天域的 AI 聊天开关，默认关闭。"""

    def __init__(self, file_path: str | Path):
        self.store = JsonStore(file_path)

    def is_enabled(self, context: MessageContext) -> bool:
        data = self.store.load()
        record = self._domains(data).get(chat_domain_key(context), {})
        return bool(record.get("enabled", False))

    def set_enabled(self, context: MessageContext, enabled: bool) -> None:
        with self.store.locked():
            data = self.store.load()
            domains = self._domains(data)
            domains[chat_domain_key(context)] = {
                "enabled": bool(enabled),
                "chat_type": context.chat_type,
                "chat_id": context.chat_id,
                "updated_at": int(time.time()),
            }
            data["domains"] = domains
            self.store.save(data)

    @staticmethod
    def _domains(data: dict[str, Any]) -> dict[str, Any]:
        domains = data.get("domains", {})
        if not isinstance(domains, dict):
            return {}
        return domains


class AiChatTrigger:
    """判断非命令消息是否应该触发 AI 被动回复。"""

    def __init__(
        self,
        state_store: AiChatStateStore,
        *,
        keywords: tuple[str, ...] = DEFAULT_TRIGGER_KEYWORDS,
    ):
        self.state_store = state_store
        self.keywords = tuple(keyword for keyword in keywords if keyword.strip())

    def should_reply(self, context: MessageContext) -> AiChatTriggerDecision:
        if not context.clean_content.strip():
            return AiChatTriggerDecision(False, "empty")

        if not self.state_store.is_enabled(context):
            return AiChatTriggerDecision(False, "disabled")

        if is_command_message(context.clean_content):
            return AiChatTriggerDecision(False, "command")

        if context.is_private_chat():
            return AiChatTriggerDecision(True, "private")

        if context.is_group_chat() and context.is_at:
            return AiChatTriggerDecision(True, "group_at")

        if context.is_group_chat() and self._contains_keyword(context.clean_content):
            return AiChatTriggerDecision(True, "keyword")

        return AiChatTriggerDecision(False, "no_trigger")

    def _contains_keyword(self, content: str) -> bool:
        return any(keyword in content for keyword in self.keywords)
