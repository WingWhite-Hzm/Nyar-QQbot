from nyar_bot.core.action import TargetType
from nyar_bot.core.context import MessageContext
from nyar_bot.storage.character_card_store import CharacterCardStore
from nyar_bot.storage.group_store import GroupStore
from nyar_bot.storage.replay_store import ReplayStatus, ReplayStore
from nyar_bot.storage.user_store import UserStore


class MessageRecorder:
    """统一记录消息，并为主动发送提供用户和群聊目录。"""

    def __init__(
        self,
        user_store: UserStore | None = None,
        group_store: GroupStore | None = None,
        character_card_store: CharacterCardStore | None = None,
        replay_store: ReplayStore | None = None,
    ):
        self.user_store = user_store or UserStore()
        self.group_store = group_store or GroupStore()
        self.character_card_store = character_card_store or CharacterCardStore()
        self.replay_store = replay_store or ReplayStore()

    def record(self, context: MessageContext) -> None:
        if context.is_private_chat():
            self.user_store.record_private_message(context)
            self.record_replay_message(context)
            return

        if context.is_group_chat():
            self.group_store.record_group_message(context)
            # 已通过实际 QQ 环境确认群聊 member_openid 与单聊 user_openid 同值。
            # 因此群聊发言者可以自然进入全局用户表，便于后续私聊主动消息和 AI 记忆索引；
            # 这里只补齐用户身份，不覆盖单聊昵称、属性或最近单聊消息。
            if str(context.user_id).strip():
                self.user_store.ensure_user(context.user_id)
            self.record_replay_message(context)
            return

        raise ValueError(f"不支持的聊天类型：{context.chat_type}")

    def replay_status(self, context: MessageContext) -> ReplayStatus:
        return self.replay_store.status(context)

    def set_replay_enabled(
        self,
        context: MessageContext,
        enabled: bool,
    ) -> ReplayStatus:
        return self.replay_store.set_enabled(context, enabled)

    def record_replay_message(self, context: MessageContext) -> ReplayStatus | None:
        display_info = self.get_display_name_info(context)
        return self.replay_store.append_message(
            context,
            display_name=str(display_info.get("display_name", "")),
        )

    def record_replay_reply(
        self,
        context: MessageContext,
        content: str,
    ) -> ReplayStatus | None:
        """记录奈亚子已成功发送到目标聊天域的文字内容。"""
        return self.replay_store.append_reply(context, content)

    def list_targets(self, target_type: TargetType) -> list[str]:
        if target_type == "private":
            return self.user_store.list_user_ids()
        return self.group_store.list_group_ids()

    def find_private_targets_by_nickname(self, nickname: str) -> list[str]:
        """提供管理员单聊寻址所需的昵称查询。"""
        return self.user_store.find_user_ids_by_nickname(nickname)

    def get_attributes(self, context: MessageContext) -> dict[str, int]:
        card = self.get_current_character_card(context)
        if card is None:
            return {}

        attributes = card.get("attributes", {})
        if not isinstance(attributes, dict):
            return {}
        return {str(key): int(value) for key, value in attributes.items()}

    def save_attributes(
        self,
        context: MessageContext,
        attributes: dict[str, int],
        card_name: str = "",
    ) -> dict:
        # 带角色名的 .st 视为新建一张角色卡；无角色名时更新当前可访问的第一张卡。
        if card_name.strip():
            return self.create_character_card(context, card_name, attributes)

        card = self.get_current_character_card(context)
        if card is None:
            return self.create_character_card(context, "未命名角色", attributes)

        return self.character_card_store.save_attributes(
            str(card.get("card_id", "")),
            attributes,
        )

    def save_character_card_attributes(
        self,
        card_id: str,
        attributes: dict[str, int],
    ) -> dict:
        """按角色卡 ID 更新属性，用于 .add 这类只修改已有卡的命令。"""
        return self.character_card_store.save_attributes(card_id, attributes)

    def create_character_card(
        self,
        context: MessageContext,
        card_name: str,
        attributes: dict[str, int],
    ) -> dict:
        """按当前窗口创建私聊或群聊作用域角色卡，并写入用户/群聊指针。"""
        if context.is_group_chat():
            group_id = context.group_id or context.chat_id
            card = self.character_card_store.create_card(
                name=card_name,
                owner_openid=context.user_id,
                scope="group",
                group_openid=group_id,
                attributes=attributes,
                created_in="group",
            )
            card_id = str(card.get("card_id", ""))
            self.user_store.add_character_card(context.user_id, card_id, group_id)
            self.group_store.add_character_card(group_id, card_id)
            return card

        card = self.character_card_store.create_card(
            name=card_name,
            owner_openid=context.user_id,
            scope="private",
            attributes=attributes,
            created_in="private",
        )
        self.user_store.add_character_card(context.user_id, str(card.get("card_id", "")))
        return card

    def clear_character_cards(self, context: MessageContext) -> int:
        """删除当前作用域下当前用户拥有的角色卡，并清理用户/群聊中的 ID 指针。"""
        if context.is_group_chat():
            group_id = context.group_id or context.chat_id
            cards = self.character_card_store.list_cards_by_owner_scope(
                owner_openid=context.user_id,
                scope="group",
                group_openid=group_id,
            )
            card_ids = [str(card.get("card_id", "")) for card in cards]
            deleted_count = self.character_card_store.delete_cards(card_ids)
            self.user_store.remove_character_cards(context.user_id, card_ids, group_id)
            self.group_store.remove_character_cards(group_id, card_ids)
            return deleted_count

        cards = self.character_card_store.list_cards_by_owner_scope(
            owner_openid=context.user_id,
            scope="private",
        )
        card_ids = [str(card.get("card_id", "")) for card in cards]
        deleted_count = self.character_card_store.delete_cards(card_ids)
        self.user_store.remove_character_cards(context.user_id, card_ids)
        return deleted_count

    def delete_character_cards(
        self,
        context: MessageContext,
        selectors: list[str],
    ) -> dict[str, list[str] | int]:
        """按序号、card_id 或唯一角色名删除当前聊天域可访问的角色卡。"""
        accessible_cards = self.get_accessible_character_cards(context)
        selected_cards: list[dict] = []
        ambiguous: list[str] = []
        not_found: list[str] = []

        for selector in selectors:
            selector = str(selector).strip()
            if not selector:
                continue

            card = self._resolve_card_selector(accessible_cards, selector)
            if card == "ambiguous":
                ambiguous.append(selector)
                continue
            if card is None:
                not_found.append(selector)
                continue

            selected_cards.append(card)

        unique_cards: dict[str, dict] = {}
        for card in selected_cards:
            card_id = str(card.get("card_id", "")).strip()
            if card_id:
                unique_cards[card_id] = card

        deleted_count = self.character_card_store.delete_cards(list(unique_cards))
        for card_id, card in unique_cards.items():
            scope = str(card.get("scope", "")).strip()
            group_id = str(card.get("group_openid", "")).strip()
            owner_openid = str(card.get("owner_openid", "")).strip()
            if scope == "group":
                self.user_store.remove_character_cards(owner_openid, [card_id], group_id)
                self.group_store.remove_character_cards(group_id, [card_id])
            else:
                self.user_store.remove_character_cards(owner_openid, [card_id])

        return {
            "deleted": deleted_count,
            "ambiguous": ambiguous,
            "not_found": not_found,
        }

    @staticmethod
    def _resolve_card_selector(
        cards: list[dict],
        selector: str,
    ) -> dict | str | None:
        if selector.isdigit():
            index = int(selector) - 1
            if 0 <= index < len(cards):
                return cards[index]
            return None

        for card in cards:
            if str(card.get("card_id", "")).strip() == selector:
                return card

        normalized_selector = selector.casefold()
        name_matches = [
            card
            for card in cards
            if str(card.get("name", "")).strip().casefold() == normalized_selector
        ]
        if len(name_matches) == 1:
            return name_matches[0]
        if len(name_matches) > 1:
            return "ambiguous"
        return None

    def get_accessible_character_cards(self, context: MessageContext) -> list[dict]:
        return self.character_card_store.list_accessible_cards(
            chat_type=context.chat_type,
            user_openid=context.user_id,
            group_openid=context.group_id or context.chat_id,
        )

    def get_owned_accessible_character_cards(self, context: MessageContext) -> list[dict]:
        """返回当前窗口可访问且属于发言者自己的角色卡。"""
        return [
            card
            for card in self.get_accessible_character_cards(context)
            if str(card.get("owner_openid", "")).strip() == context.user_id
        ]

    def resolve_accessible_character_card(
        self,
        context: MessageContext,
        selector: str,
    ) -> dict | str | None:
        """在当前窗口可访问角色卡中按序号、card_id 或唯一角色名定位一张卡。"""
        return self._resolve_card_selector(
            self.get_accessible_character_cards(context),
            selector,
        )

    def get_current_character_card(self, context: MessageContext) -> dict | None:
        cards = self.get_accessible_character_cards(context)
        return cards[0] if cards else None

    def get_character_card_display_name(self, context: MessageContext) -> str:
        """兼容旧调用；回复称呼不再直接采用当前域第一张可访问角色卡。"""
        return self.get_reply_display_name(context)

    def get_reply_display_name(self, context: MessageContext) -> str:
        """返回回复称呼：昵称优先，否则取当前作用域内用户首张角色卡。"""
        info = self.get_display_name_info(context)
        nickname = str(info.get("display_name", "")).strip()
        if nickname:
            return nickname

        card_name = self._get_first_owned_scope_card_name(context)
        if card_name:
            return card_name
        return "用户" if context.is_private_chat() else "调查员"

    def _get_first_owned_scope_card_name(self, context: MessageContext) -> str:
        """按 character_cards.json 字典顺序取当前用户在当前作用域的第 0 张卡。"""
        if context.is_group_chat():
            cards = self.character_card_store.list_cards_by_owner_scope(
                owner_openid=context.user_id,
                scope="group",
                group_openid=context.group_id or context.chat_id,
            )
        else:
            cards = self.character_card_store.list_cards_by_owner_scope(
                owner_openid=context.user_id,
                scope="private",
            )

        if not cards:
            return ""
        return str(cards[0].get("name", "")).strip()

    def get_display_name(self, context: MessageContext) -> str:
        info = self.get_display_name_info(context)
        display_name = str(info.get("display_name", "")).strip()
        if display_name:
            return display_name
        return "用户" if context.is_private_chat() else "调查员"

    def get_display_name_info(self, context: MessageContext) -> dict[str, str]:
        """返回 AI 记忆可用的显示名和来源，避免把 OpenID 当称呼。"""
        if context.is_private_chat():
            user = self.user_store.get_user(context.user_id) or {}
            nickname = str(user.get("nickname", "")).strip()
            if nickname:
                return {
                    "display_name": nickname,
                    "display_name_source": "global_nickname",
                }
            return {"display_name": "", "display_name_source": "fallback"}

        member = self.group_store.get_member(
            context.group_id or context.chat_id,
            context.user_id,
        ) or {}
        member_nickname = str(member.get("nickname", "")).strip()
        if member_nickname:
            return {
                "display_name": member_nickname,
                "display_name_source": "group_nickname",
            }

        # 群内没有单独昵称时，退回全局昵称；群昵称仍然拥有最高优先级。
        user = self.user_store.get_user(context.user_id) or {}
        nickname = str(user.get("nickname", "")).strip()
        if nickname:
            return {
                "display_name": nickname,
                "display_name_source": "global_nickname",
            }
        return {"display_name": "", "display_name_source": "fallback"}
