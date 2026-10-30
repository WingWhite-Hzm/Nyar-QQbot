import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class ConfigError(Exception):
    """配置文件缺失或内容不合法。"""


@dataclass(frozen=True, slots=True)
class AppConfig:
    """纯骰娘配置，不加载 AI、模型路径或聊天记忆。"""
    appid: str
    secret: str
    admin_openid: str
    qq_http_timeout_seconds: int = 30


def _load_json_object(file_path: str | Path) -> dict[str, Any]:
    """读取 JSON 对象，并把底层异常转换为易理解的配置错误。"""
    path = Path(file_path)

    if not path.exists():
        raise ConfigError(f"配置文件不存在：{path}")

    try:
        with path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except json.JSONDecodeError as error:
        raise ConfigError(f"配置文件格式错误：{path}：{error}") from error
    except OSError as error:
        raise ConfigError(f"无法读取配置文件：{path}：{error}") from error

    if not isinstance(data, dict):
        raise ConfigError(f"配置文件根对象必须是字典：{path}")

    return data


def _required_string(data: dict[str, Any], field_name: str, source: str | Path) -> str:
    """读取必填字符串，并拒绝空值和其他数据类型。"""
    value = data.get(field_name)

    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"配置文件缺少有效字段：{source} -> {field_name}")

    return value.strip()


def _optional_positive_int(
    data: dict[str, Any],
    field_name: str,
    default: int,
    source: str | Path,
) -> int:
    value = data.get(field_name, default)
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ConfigError(f"配置字段必须是正整数：{source} -> {field_name}")
    return value


def load_config(account_path: str | Path = "account.json",
                settings_path: str | Path = "config.json") -> AppConfig:
    account = _load_json_object(account_path)
    settings = _load_json_object(settings_path)
    # 兼容旧配置；不校验或读取已退役字段内部的模型路径和凭据。
    if "ai" in settings:
        logging.getLogger(__name__).warning(
            "旧配置 ai 字段已忽略：轻量版不提供 AI/DSH；原配置和数据未被修改。"
        )
    return AppConfig(
        appid=_required_string(account, "appid", account_path),
        secret=_required_string(account, "secret", account_path),
        admin_openid=_required_string(settings, "admin_openid", settings_path),
        qq_http_timeout_seconds=_optional_positive_int(
            settings, "qq_http_timeout_seconds", 30, settings_path),
    )
