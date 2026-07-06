from collections import deque


class MessageDeduplicator:
    """在进程内按消息 ID 过滤平台重推和双事件重复消息。"""

    def __init__(self, max_entries: int = 2000):
        if max_entries < 1:
            raise ValueError("max_entries 必须大于 0")

        self.max_entries = max_entries
        self._message_ids: set[str] = set()
        self._order: deque[str] = deque()

    def is_duplicate(self, message_id: str) -> bool:
        normalized_id = str(message_id).strip()
        if not normalized_id:
            return False

        if normalized_id in self._message_ids:
            return True

        self._message_ids.add(normalized_id)
        self._order.append(normalized_id)

        if len(self._order) > self.max_entries:
            expired_id = self._order.popleft()
            self._message_ids.remove(expired_id)

        return False
