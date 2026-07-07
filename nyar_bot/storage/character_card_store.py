import copy
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from nyar_bot.storage.json_store import JsonStore, StorageError


CardScope = Literal["private", "group"]


DEFAULT_CHARACTER_CARD: dict[str, Any] = {
    "card_id": "",
    "name": "",
    "owner_openid": "",
    "scope": "private",
    "group_openid": "",
    "attributes": {},
    "created_in": "private",
    "created_at": "",
    "updated_at": "",
}


class CharacterCardStore:
    """独立保存角色卡；角色名只用于展示，不能作为唯一索引。"""

    def __init__(self, file_path: str | Path = "data/character_cards.json"):
        self.store = JsonStore(file_path)

    def get_all_cards(self) -> dict[str, Any]:
        return self.store.load()

    def get_card(self, card_id: str) -> dict[str, Any] | None:
        cards = self.store.load()
        card = cards.get(str(card_id).strip())
        if card is None:
            return None
        if not isinstance(card, dict):
            raise StorageError(f"角色卡数据必须是字典：{card_id}")
        return self._merge_default_fields(card)

    def create_card(
        self,
        *,
        name: str,
        owner_openid: str,
        scope: CardScope,
        attributes: dict[str, int],
        group_openid: str = "",
        created_in: str = "",
    ) -> dict[str, Any]:
        """创建一张新角色卡，并返回完整卡数据。"""
        owner_openid = self._normalize_id(owner_openid, "owner_openid")
        group_openid = str(group_openid).strip()
        if scope == "group" and not group_openid:
            raise ValueError("群作用域角色卡必须包含 group_openid")

        cards = self.store.load()
        card_id = self._generate_card_id(cards)
        now = datetime.now().astimezone().isoformat()
        card = copy.deepcopy(DEFAULT_CHARACTER_CARD)
        card.update(
            {
                "card_id": card_id,
                "name": name.strip(),
                "owner_openid": owner_openid,
                "scope": scope,
                "group_openid": group_openid if scope == "group" else "",
                "attributes": dict(attributes),
                "created_in": created_in or scope,
                "created_at": now,
                "updated_at": now,
            }
        )

        cards[card_id] = card
        self.store.save(cards)
        return card

    def save_attributes(self, card_id: str, attributes: dict[str, int]) -> dict[str, Any]:
        """更新指定角色卡的属性，不改变角色卡作用域。"""
        card_id = self._normalize_id(card_id, "card_id")
        cards = self.store.load()
        current_card = cards.get(card_id)
        if not isinstance(current_card, dict):
            raise StorageError(f"未找到角色卡：{card_id}")

        card = self._merge_default_fields(current_card)
        card["attributes"] = dict(attributes)
        card["updated_at"] = datetime.now().astimezone().isoformat()
        cards[card_id] = card
        self.store.save(cards)
        return card

    def list_cards_by_owner_scope(
        self,
        *,
        owner_openid: str,
        scope: CardScope,
        group_openid: str = "",
    ) -> list[dict[str, Any]]:
        """查找某个用户在指定作用域下拥有的角色卡。"""
        owner_openid = self._normalize_id(owner_openid, "owner_openid")
        group_openid = str(group_openid).strip()
        cards: list[dict[str, Any]] = []

        for raw_card in self.store.load().values():
            if not isinstance(raw_card, dict):
                continue

            card = self._merge_default_fields(raw_card)
            if str(card.get("owner_openid", "")).strip() != owner_openid:
                continue
            if str(card.get("scope", "")).strip() != scope:
                continue
            if scope == "group" and str(card.get("group_openid", "")).strip() != group_openid:
                continue
            cards.append(card)

        return cards

    def delete_cards(self, card_ids: list[str]) -> int:
        """按角色卡 ID 删除角色卡，返回实际删除数量。"""
        normalized_ids = {
            str(card_id).strip()
            for card_id in card_ids
            if str(card_id).strip()
        }
        if not normalized_ids:
            return 0

        cards = self.store.load()
        deleted_count = 0
        for card_id in list(normalized_ids):
            if card_id in cards:
                cards.pop(card_id)
                deleted_count += 1

        if deleted_count:
            self.store.save(cards)
        return deleted_count

    def list_accessible_cards(
        self,
        *,
        chat_type: str,
        user_openid: str,
        group_openid: str = "",
    ) -> list[dict[str, Any]]:
        """按 JSON 存储顺序返回当前窗口可访问的角色卡。"""
        user_openid = self._normalize_id(user_openid, "user_openid")
        group_openid = str(group_openid).strip()
        cards: list[dict[str, Any]] = []

        for raw_card in self.store.load().values():
            if not isinstance(raw_card, dict):
                continue

            card = self._merge_default_fields(raw_card)
            if self._is_accessible(
                card,
                chat_type=chat_type,
                user_openid=user_openid,
                group_openid=group_openid,
            ):
                cards.append(card)

        return cards

    @staticmethod
    def _is_accessible(
        card: dict[str, Any],
        *,
        chat_type: str,
        user_openid: str,
        group_openid: str,
    ) -> bool:
        scope = str(card.get("scope", "")).strip()
        owner_openid = str(card.get("owner_openid", "")).strip()
        card_group_openid = str(card.get("group_openid", "")).strip()

        if chat_type == "group":
            return scope == "group" and bool(group_openid) and card_group_openid == group_openid

        if chat_type == "private":
            if owner_openid != user_openid:
                return False
            return scope in {"private", "group"}

        return False

    @staticmethod
    def _generate_card_id(cards: dict[str, Any]) -> str:
        while True:
            card_id = f"card_{uuid.uuid4().hex}"
            if card_id not in cards:
                return card_id

    @staticmethod
    def _normalize_id(value: str, field_name: str) -> str:
        normalized_value = str(value).strip()
        if not normalized_value:
            raise ValueError(f"{field_name} 不能为空")
        return normalized_value

    @staticmethod
    def _merge_default_fields(card: dict[str, Any]) -> dict[str, Any]:
        merged = copy.deepcopy(DEFAULT_CHARACTER_CARD)
        for key, value in card.items():
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key].update(value)
            else:
                merged[key] = value
        return merged
