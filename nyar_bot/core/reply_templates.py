import json
from pathlib import Path
from typing import Any


DEFAULT_REPLY_TEMPLATES: dict[str, str] = {
    "dice.single": "{reason_prefix}<{name}>掷出了 {expression} = {total}\n{details}",
    "dice.repeat": "{reason_prefix}<{name}>进行了 {count} 轮骰点：\n{results}",
    "dice.dark_notice": "<{name}>进行了一次暗骰，结果已私聊发送。",
    "dice.dark_result": "来自群聊暗骰：\n{result}",
    "attribute.updated": "<{name}>已更新 {count} 项属性：{attributes}",
    "attribute.show": "<{name}>的属性：{attributes}",
}


class ReplyTemplateError(Exception):
    """个性化回复模板无法读取或渲染。"""


class ReplyTemplates:
    """加载外部回复文案，并对缺失项使用内置固定格式。"""

    def __init__(
        self,
        file_path: str | Path = "reply_templates.json",
        overrides: dict[str, str] | None = None,
    ):
        self.templates = dict(DEFAULT_REPLY_TEMPLATES)
        path = Path(file_path)

        if path.exists():
            try:
                data: Any = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                raise ReplyTemplateError(f"回复模板读取失败：{path}：{error}") from error

            if not isinstance(data, dict):
                raise ReplyTemplateError(f"回复模板根对象必须是字典：{path}")

            for key, value in data.items():
                if not isinstance(value, str):
                    raise ReplyTemplateError(f"回复模板必须是字符串：{key}")
                self.templates[str(key)] = value

        if overrides:
            self.templates.update(overrides)

    def render(self, key: str, **values: object) -> str:
        template = self.templates.get(key)
        if template is None:
            raise ReplyTemplateError(f"回复模板不存在：{key}")

        try:
            return template.format_map(values)
        except KeyError as error:
            raise ReplyTemplateError(
                f"回复模板 {key} 缺少变量：{error.args[0]}"
            ) from error
