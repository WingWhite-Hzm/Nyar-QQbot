from nyar_bot.core.action import TargetType
from nyar_bot.core.context import MessageContext
from nyar_bot.storage.group_store import GroupStore
from nyar_bot.storage.user_store import UserStore


class MessageRecorder:
    """统一记录消息，并为主动发送提供用户和群聊目录。"""

    def __init__(
        self,
        user_store: UserStore | None = None,
        group_store: GroupStore | None = None,
    ):
        self.user_store = user_store or UserStore()
        self.group_store = group_store or GroupStore()

    def record(self, context: MessageContext) -> None:
        if context.is_private_chat():
            self.user_store.record_private_message(context)
            return

        if context.is_group_chat():
            self.group_store.record_group_message(context)
            # 已通过实际 QQ 环境确认群聊 member_openid 与单聊 user_openid 同值。
            # 因此群聊发言者可以自然进入全局用户表，便于后续私聊主动消息和 AI 记忆索引；
            # 这里只补齐用户身份，不覆盖单聊昵称、属性或最近单聊消息。
            if str(context.user_id).strip():
                self.user_store.ensure_user(context.user_id)
            return

        raise ValueError(f"不支持的聊天类型：{context.chat_type}")

    def list_targets(self, target_type: TargetType) -> list[str]:
        if target_type == "private":
            return self.user_store.list_user_ids()
        return self.group_store.list_group_ids()

    def find_private_targets_by_nickname(self, nickname: str) -> list[str]:
        """提供管理员单聊寻址所需的昵称查询。"""
        return self.user_store.find_user_ids_by_nickname(nickname)

    def get_attributes(self, context: MessageContext) -> dict[str, int]:
        if context.is_private_chat():
            return self.user_store.get_attributes(context.user_id)
        return self.group_store.get_member_attributes(
            context.group_id or context.chat_id,
            context.user_id,
        )

    def save_attributes(
        self,
        context: MessageContext,
        attributes: dict[str, int],
    ) -> None:
        if context.is_private_chat():
            self.user_store.save_attributes(context.user_id, attributes)
            return
        self.group_store.save_member_attributes(
            context.group_id or context.chat_id,
            context.user_id,
            attributes,
        )

    def get_display_name(self, context: MessageContext) -> str:
        if context.is_private_chat():
            user = self.user_store.get_user(context.user_id) or {}
            return str(user.get("nickname", "")).strip() or "用户"

        member = self.group_store.get_member(
            context.group_id or context.chat_id,
            context.user_id,
        ) or {}
        member_nickname = str(member.get("nickname", "")).strip()
        if member_nickname:
            return member_nickname

        # 群内没有单独昵称时，退回全局昵称；群昵称仍然拥有最高优先级。
        user = self.user_store.get_user(context.user_id) or {}
        return str(user.get("nickname", "")).strip() or "调查员"
