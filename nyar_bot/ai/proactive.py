from dataclasses import dataclass
from threading import RLock

from nyar_bot.ai.chat_state import is_command_message
from nyar_bot.core.context import MessageContext


@dataclass(frozen=True, slots=True)
class AiProactiveGroupSnapshot:
    """一次主动回复检查时使用的群聊快照。"""

    group_id: str
    context: MessageContext
    last_message_id: str


@dataclass(slots=True)
class _AiProactiveGroupState:
    group_id: str
    context: MessageContext
    last_message_id: str
    last_replied_message_id: str = ""


class AiProactiveGroupTracker:
    """记录群聊新消息；只有上次主动回复后出现新普通消息的群才会进入待回复列表。"""

    def __init__(self):
        self._lock = RLock()
        self._groups: dict[str, _AiProactiveGroupState] = {}

    def mark_message(self, context: MessageContext) -> None:
        if not self._should_track(context):
            return

        group_id = context.group_id or context.chat_id
        with self._lock:
            previous = self._groups.get(group_id)
            self._groups[group_id] = _AiProactiveGroupState(
                group_id=group_id,
                context=_copy_group_context(context),
                last_message_id=context.message_id,
                last_replied_message_id=(
                    previous.last_replied_message_id if previous is not None else ""
                ),
            )

    def mark_replied(self, group_id: str, message_id: str) -> None:
        """只确认当前快照对应的消息，避免回复生成期间的新消息被误清掉。"""
        with self._lock:
            state = self._groups.get(group_id)
            if state is None:
                return
            if state.last_message_id == message_id:
                state.last_replied_message_id = message_id

    def pending_snapshots(self) -> list[AiProactiveGroupSnapshot]:
        with self._lock:
            return [
                AiProactiveGroupSnapshot(
                    group_id=state.group_id,
                    context=state.context,
                    last_message_id=state.last_message_id,
                )
                for state in self._groups.values()
                if state.last_message_id
                and state.last_message_id != state.last_replied_message_id
            ]

    @staticmethod
    def _should_track(context: MessageContext) -> bool:
        if not context.is_group_chat():
            return False
        if not context.clean_content.strip():
            return False
        # 指令消息已有明确业务回复，不作为周期主动接话的依据。
        if is_command_message(context.clean_content):
            return False
        return bool(context.group_id or context.chat_id)


def build_proactive_context(
    snapshot: AiProactiveGroupSnapshot,
    *,
    prompt: str,
) -> MessageContext:
    """构造一次主动回复用的虚拟上下文，避免排除最新真实群消息。"""
    source = snapshot.context
    message_id = f"ai-proactive:{snapshot.group_id}:{snapshot.last_message_id}"
    return MessageContext(
        chat_type="group",
        event_type="ai_proactive_reply",
        chat_id=source.chat_id,
        group_id=source.group_id,
        user_id=source.user_id,
        content=prompt,
        clean_content=prompt,
        message_id=message_id,
        message_seq="",
        timestamp=source.timestamp,
        is_at=False,
        is_admin=False,
        is_from_bot=False,
        attachments=[],
        raw_content=None,
    )


def _copy_group_context(context: MessageContext) -> MessageContext:
    return MessageContext(
        chat_type=context.chat_type,
        event_type=context.event_type,
        chat_id=context.chat_id,
        group_id=context.group_id,
        private_id=context.private_id,
        user_id=context.user_id,
        content=context.content,
        clean_content=context.clean_content,
        message_id=context.message_id,
        message_seq=context.message_seq,
        timestamp=context.timestamp,
        is_at=context.is_at,
        is_admin=context.is_admin,
        is_from_bot=context.is_from_bot,
        attachments=list(context.attachments),
        raw_content=context.raw_content,
    )
