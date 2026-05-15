import json
from pathlib import Path


class ConfigError(Exception):
    pass


def load_config(config_path: str = "config.json") -> dict:
    path = Path(config_path)

    if not path.exists():
        raise ConfigError(f"配置文件不存在：{config_path}")

    try:
        with path.open("r", encoding="utf-8") as f:
            config = json.load(f)
    except json.JSONDecodeError as e:
        raise ConfigError(f"配置文件格式错误：{e}") from e

    required_fields = ["appid", "secret"]
    missing_fields = [field for field in required_fields if not config.get(field)]

    if missing_fields:
        raise ConfigError(f"配置文件缺少字段：{', '.join(missing_fields)}")

    return config