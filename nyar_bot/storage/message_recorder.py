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
            return

        raise ValueError(f"不支持的聊天类型：{context.chat_type}")

    def list_targets(self, target_type: TargetType) -> list[str]:
        if target_type == "private":
            return self.user_store.list_user_ids()
        return self.group_store.list_group_ids()

    def find_private_targets_by_nickname(self, nickname: str) -> list[str]:
        """提供管理员单聊寻址所需的昵称查询。"""
        return self.user_store.find_user_ids_by_nickname(nickname)
