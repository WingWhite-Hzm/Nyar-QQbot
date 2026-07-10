import json
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Any


class StorageError(Exception):
    pass


class JsonStore:
    """
    通用 JSON 文件存储。

    职责：
        1. 读取 JSON 文件
        2. 写入 JSON 文件
        3. 文件不存在时自动初始化
        4. 写入时使用临时文件，降低写坏风险
    """

    _locks_guard = RLock()
    _locks: dict[str, RLock] = {}

    def __init__(self, file_path: str | Path):
        self.file_path = Path(file_path)
        self._lock = self._lock_for_path(self.file_path)

    @classmethod
    def _lock_for_path(cls, file_path: Path) -> RLock:
        normalized_path = str(file_path.resolve())
        with cls._locks_guard:
            if normalized_path not in cls._locks:
                cls._locks[normalized_path] = RLock()
            return cls._locks[normalized_path]

    @contextmanager
    def locked(self):
        """锁定同一 JSON 文件的连续读写流程，避免后台任务和消息处理互相覆盖。"""
        with self._lock:
            yield

    def load(self) -> dict[str, Any]:
        with self._lock:
            if not self.file_path.exists():
                return {}

            try:
                with self.file_path.open("r", encoding="utf-8") as f:
                    data = json.load(f)
            except json.JSONDecodeError as e:
                raise StorageError(f"JSON 文件格式错误：{self.file_path}") from e

            if not isinstance(data, dict):
                raise StorageError(f"JSON 根对象必须是字典：{self.file_path}")

            return data

    def save(self, data: dict[str, Any]) -> None:
        with self._lock:
            self.file_path.parent.mkdir(parents=True, exist_ok=True)

            temp_path = self.file_path.with_suffix(self.file_path.suffix + ".tmp")

            with temp_path.open("w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)

            temp_path.replace(self.file_path)

    def update(self, key: str, value: Any) -> None:
        with self._lock:
            data = self.load()
            data[key] = value
            self.save(data)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            data = self.load()
            return data.get(key, default)
