import json
from pathlib import Path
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

    def __init__(self, file_path: str | Path):
        self.file_path = Path(file_path)

    def load(self) -> dict[str, Any]:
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
        self.file_path.parent.mkdir(parents=True, exist_ok=True)

        temp_path = self.file_path.with_suffix(self.file_path.suffix + ".tmp")

        with temp_path.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

        temp_path.replace(self.file_path)

    def update(self, key: str, value: Any) -> None:
        data = self.load()
        data[key] = value
        self.save(data)

    def get(self, key: str, default: Any = None) -> Any:
        data = self.load()
        return data.get(key, default)