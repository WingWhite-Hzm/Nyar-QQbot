import json
from pathlib import Path
from typing import Any


DEFAULT_DICE_CHECK_TEMPLATE = "<{name}>进行 {attribute} 检定：D100={roll}/{target}，{success_level}\n{details}"
DEFAULT_DICE_OPPOSED_SUCCESS_TEMPLATE = (
    "对抗检定成功：A 方获胜\n"
    "A：D100={a_roll}/{a_target}，{a_success_level}\n"
    "B：D100={b_roll}/{b_target}，{b_success_level}\n"
    "{compare}\n{details}"
)
DEFAULT_DICE_OPPOSED_FAILURE_TEMPLATE = (
    "对抗检定失败：B 方获胜\n"
    "A：D100={a_roll}/{a_target}，{a_success_level}\n"
    "B：D100={b_roll}/{b_target}，{b_success_level}\n"
    "{compare}\n{details}"
)
DEFAULT_DICE_SANITY_SUCCESS_TEMPLATE = (
    "<{name}>理智检定：D100={roll}/{old_value}，{success_level}\n"
    "理智 {old_value} -> {new_value}（减少 {loss}）\n{details}"
)
DEFAULT_DICE_SANITY_FAILURE_TEMPLATE = (
    "<{name}>理智检定：D100={roll}/{old_value}，{success_level}\n"
    "理智 {old_value} -> {new_value}（减少 {loss}）\n{details}"
)

DEFAULT_REPLY_TEMPLATES: dict[str, str] = {
    "dice.single": "{reason_prefix}<{name}>掷出了 {expression} = {total}\n{details}",
    "dice.repeat": "{reason_prefix}<{name}>进行了 {count} 轮骰点：\n{results}",
    "dice.check": DEFAULT_DICE_CHECK_TEMPLATE,
    "dice.check.critical_success": DEFAULT_DICE_CHECK_TEMPLATE,
    "dice.check.extreme_success": DEFAULT_DICE_CHECK_TEMPLATE,
    "dice.check.hard_success": DEFAULT_DICE_CHECK_TEMPLATE,
    "dice.check.success": DEFAULT_DICE_CHECK_TEMPLATE,
    "dice.check.failure": DEFAULT_DICE_CHECK_TEMPLATE,
    "dice.check.fumble": DEFAULT_DICE_CHECK_TEMPLATE,
    "dice.opposed.success": DEFAULT_DICE_OPPOSED_SUCCESS_TEMPLATE,
    "dice.opposed.failure": DEFAULT_DICE_OPPOSED_FAILURE_TEMPLATE,
    "dice.sanity.success": DEFAULT_DICE_SANITY_SUCCESS_TEMPLATE,
    "dice.sanity.failure": DEFAULT_DICE_SANITY_FAILURE_TEMPLATE,
    "dice.dark_notice": "<{name}>进行了一次暗骰，结果已私聊发送。",
    "dice.dark_result": "来自群聊暗骰：\n{result}",
    "attribute.updated": "<{name}>已更新 {count} 项属性：{attributes}",
    "attribute.show": "<{name}>的属性：{attributes}",
    "attribute.changed": "<{name}>的 {attribute}：{old_value} -> {new_value}（变动 {change}）\n{details}",
    "picture.random": "随机图片：",
    "jrrp.draw": "<{name}>今日人品：{luck}/100\n{image_status}",
    "jrrp.repeat": "<{name}>今天已经抽过啦：{luck}/100\n{image_status}",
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
        # 记录用户实际配置过的 key，便于命令层在“默认模板”和“用户自定义模板”之间做兼容选择。
        self.custom_keys: set[str] = set()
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
                normalized_key = str(key)
                self.templates[normalized_key] = value
                self.custom_keys.add(normalized_key)

        if overrides:
            self.templates.update(overrides)
            self.custom_keys.update(str(key) for key in overrides)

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

    def has_custom_template(self, key: str) -> bool:
        return key in self.custom_keys
