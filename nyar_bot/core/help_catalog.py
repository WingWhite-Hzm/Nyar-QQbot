import copy
import json
from pathlib import Path
from typing import Any

from nyar_bot.core.reply_templates import ReplyTemplates


DEFAULT_HELP_ORDER = [
    "help",
    "ai",
    "rag",
    "replay",
    "r",
    "rh",
    "rd",
    "rc",
    "sc",
    "st",
    "add",
    "pic",
    "jrrp",
    "nn",
    "admin",
]

DEFAULT_HELP_TOPICS: dict[str, dict[str, Any]] = {
    "help": {
        "summary": ".help [命令]：查看命令说明。",
        "detail": (
            ".help [命令]\n"
            "不带命令时列出所有命令的简要说明。\n"
            "带命令时查看该命令的详细说明，例如：.help r、.help rd。\n"
            "帮助内容可复制 help_topics.example.json 为 help_topics.json 后自行修改。"
        ),
    },
    "ai": {
        "summary": ".ai [on|off]：查看或切换当前聊天的 AI 聊天。",
        "detail": (
            ".ai / .ai status：查看当前聊天的 AI 状态。\n"
            ".ai on：开启当前单聊或群聊的 AI 聊天。\n"
            ".ai off：关闭当前聊天的 AI 聊天。\n"
            "使用前需要在 config.json 中设置 ai.enabled=true。\n"
            "单聊开启后会回复所有非命令消息；群聊全量消息中的 @ 标记不可见，"
            "消息正文必须包含配置的触发词才会回复，"
            "并可按配置主动参与群聊。"
        ),
    },
    "rag": {
        "summary": ".rag <问题>：显式使用当前聊天域允许的本地资料。",
        "detail": (
            ".rag <问题>\n"
            "只在 RAG 发布模式为 explicit 或 auto 时可用。\n"
            "检索范围严格限制为 global 和当前聊天域绑定的知识库；"
            "回复末尾的路径、行号或页码引用由程序生成。\n"
            "外部 API 还需要管理员显式允许本地资料外发。"
        ),
    },
    "replay": {
        "summary": ".replay [on|off|status]：记录当前聊天的本地回放文本。",
        "detail": (
            ".replay / .replay status：查看当前聊天的回放记录状态。\n"
            ".replay on：开启当前聊天域的本地回放记录。\n"
            ".replay off：关闭当前聊天域的本地回放记录。\n"
            "开启后会按事件写入顺序追加保存当前聊天域内的文字消息和奈亚子的回复；"
            "每条只保存发送人和文字内容。发送人优先使用本群昵称或全局昵称，"
            "没有昵称时使用本聊天域内稳定的用户序号。"
        ),
    },
    "r": {
        "summary": ".r 表达式 [原因]：普通骰点。",
        "detail": (
            ".r [表达式] [原因]\n"
            "进行普通骰点；省略表达式时默认掷 d100。\n"
            "示例：.r 1d100、.r 3#d100、.r 1d20 灵感。\n"
            "表达式支持整数、D、+、-、* 和括号，不支持 /。"
        ),
        "aliases": ["roll"],
    },
    "rh": {
        "summary": ".rh 表达式：暗骰，群内提示并私聊结果。",
        "detail": (
            ".rh [表达式] [原因]\n"
            "在群聊中执行暗骰，群内只显示暗骰提示，结果会私聊发送给掷骰者。\n"
            "在单聊中使用时直接返回结果。\n"
            "示例：.rh d100 侦查暗骰。"
        ),
    },
    "rd": {
        "summary": ".rd [角色名] 属性[修正]：D100 属性检定。",
        "detail": (
            ".rd [角色名] 属性名[+/-修正|#奖惩次数[+/-修正]]\n"
            "对角色卡属性进行 D100 检定，省略角色名时按当前默认选卡规则处理。\n"
            "示例：.rd 侦查、.rd 调查员 侦查+1d6、.rd 侦查#-1+20。\n"
            "@all 可对当前窗口可访问的所有角色卡批量检定，例如：.rd @all 侦查。"
        ),
    },
    "rc": {
        "summary": ".rc A B [闪避|反击]：对抗骰。",
        "detail": (
            ".rc 数值A[修正] 数值B[修正] [闪避|反击]\n"
            "A、B 双方各进行 D100 检定，先比成功等级，同级时按点数或指示字段判定。\n"
            "示例：.rc 60 50、.rc 60#1+10 50#-1、.rc 60 50 闪避。"
        ),
    },
    "sc": {
        "summary": ".sc [角色名] 成功减值/失败减值：理智检定并写回。",
        "detail": (
            ".sc [角色名] <成功减值/失败减值>\n"
            "对角色卡的理智属性进行 D100 检定，并按结果扣除理智。\n"
            "示例：.sc 调查员 0/1D6、.sc 1/1D4、.sc @all 0/1D6。\n"
            "该命令会修改角色卡；单张检定不能修改不属于自己的角色卡。"
        ),
    },
    "st": {
        "summary": ".st：角色卡录入、查看和删除。",
        "detail": (
            ".st 角色名-属性...：新建角色卡，例如 .st 调查员-力量40str40敏捷50dex50\n"
            ".st 属性...：使用当前昵称作为角色名建卡。\n"
            ".st list：列出当前可访问角色卡。\n"
            ".st show <角色名|序号|card_id|@all> [属性]：查看角色卡或指定属性。\n"
            ".st del <序号|card_id|角色名>：删除当前聊天域内的角色卡。\n"
            ".st clr：清空当前作用域下自己拥有的角色卡。"
        ),
    },
    "add": {
        "summary": ".add [角色名] 属性 变动值：修改角色卡属性。",
        "detail": (
            ".add [角色名] <属性> <变动值>\n"
            "修改已有角色卡的指定属性，变动值可以是整数或普通 D 表达式。\n"
            "示例：.add 调查员 侦查 +5、.add 体力 -2D3。\n"
            "可以修改当前聊天域内可访问的角色卡。"
        ),
    },
    "pic": {
        "summary": ".pic：随机发送一张图片。",
        "detail": (
            ".pic\n"
            "从 asset/picture/ 中随机抽取一张本地图片，上传后发送。\n"
            "支持 jpg、jpeg、png、gif、webp 和 bmp 格式。"
        ),
    },
    "jrrp": {
        "summary": ".jrrp：每日人品和抽签图。",
        "detail": (
            ".jrrp\n"
            "每天为当前用户抽取一次 1~100 的幸运值。\n"
            "优先从 asset/sign/ 抽取本地抽签图；本地目录没有可用图片时，"
            "再回退到 resources/jrrp_picture_urls.txt。"
        ),
    },
    "nn": {
        "summary": ".nn 昵称：设置昵称。",
        "detail": (
            ".nn <昵称>\n"
            "设置当前用户昵称；单聊设置全局昵称，群聊设置本群昵称。\n"
            "回复会优先使用昵称；未设置时使用当前作用域内你创建的第 0 张角色卡名称。\n"
            "昵称最多 20 个字符，不能包含空白字符。"
        ),
    },
    "admin": {
        "summary": ".admin：管理员主动消息和广播。",
        "detail": (
            ".admin send group <群OpenID> <消息>\n"
            ".admin send private <用户OpenID或昵称> <消息>\n"
            ".admin broadcast group <消息>\n"
            ".admin broadcast private <消息>\n"
            "管理员指令仅允许配置管理员在单聊中使用。"
        ),
    },
}


class HelpCatalogError(Exception):
    """帮助文案配置无法读取或格式不合法。"""


class HelpCatalog:
    """加载命令帮助文案，并允许用本地 JSON 覆盖内置内容。"""

    def __init__(
        self,
        file_path: str | Path | None = None,
        overrides: dict[str, Any] | None = None,
    ):
        self.order = list(DEFAULT_HELP_ORDER)
        self.topics = copy.deepcopy(DEFAULT_HELP_TOPICS)

        # 默认只使用内置帮助，避免本地 help_topics.json 让单元测试随用户文案变化；
        # Bot 运行时会显式传入外部帮助路径。
        path = Path(file_path) if file_path is not None else None
        if path is not None and path.exists():
            try:
                data: Any = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                raise HelpCatalogError(f"帮助文案读取失败：{path}：{error}") from error
            self._apply_data(data, str(path))

        if overrides:
            self._apply_data(overrides, "overrides")

    def render_summary(self, reply_templates: ReplyTemplates | None = None) -> str:
        templates = reply_templates or ReplyTemplates()
        lines = [templates.render("help.summary_header")]
        listed_names: set[str] = set()

        for name in self.order:
            topic = self.topics.get(name)
            if topic is None:
                continue
            lines.append(self._format_summary_line(name, topic, templates))
            listed_names.add(name)

        for name in sorted(name for name in self.topics if name not in listed_names):
            lines.append(self._format_summary_line(name, self.topics[name], templates))

        lines.append(templates.render("help.summary_footer"))
        return "\n".join(lines)

    def render_detail(
        self,
        command_name: str,
        reply_templates: ReplyTemplates | None = None,
    ) -> str:
        templates = reply_templates or ReplyTemplates()
        normalized_name = self.normalize_command_name(command_name)
        topic_name = self._resolve_topic_name(normalized_name)
        if topic_name is None:
            return templates.render(
                "help.not_found",
                command=command_name.strip(),
            )

        topic = self.topics[topic_name]
        detail = str(topic.get("detail", "")).strip()
        if detail:
            return detail
        return str(topic.get("summary", "")).strip() or f".{topic_name}"

    @staticmethod
    def normalize_command_name(command_name: str) -> str:
        normalized = command_name.strip()
        while normalized.startswith((".", "/")):
            normalized = normalized[1:].strip()
        return normalized.casefold()

    def _resolve_topic_name(self, command_name: str) -> str | None:
        if command_name in self.topics:
            return command_name

        for name, topic in self.topics.items():
            aliases = topic.get("aliases", [])
            if not isinstance(aliases, list):
                continue
            normalized_aliases = {
                self.normalize_command_name(str(alias))
                for alias in aliases
            }
            if command_name in normalized_aliases:
                return name
        return None

    def _format_summary_line(
        self,
        name: str,
        topic: dict[str, Any],
        reply_templates: ReplyTemplates,
    ) -> str:
        summary = str(topic.get("summary", "")).strip()
        if summary.startswith((".", "/")):
            return summary
        if summary:
            return reply_templates.render(
                "help.summary_line",
                name=name,
                summary=summary,
            )
        return reply_templates.render("help.summary_name_only", name=name)

    def _apply_data(self, data: Any, source: str) -> None:
        if not isinstance(data, dict):
            raise HelpCatalogError(f"帮助文案根对象必须是字典：{source}")

        if "order" in data:
            self.order = self._load_order(data["order"], source)

        topics = data.get("topics", {})
        if not isinstance(topics, dict):
            raise HelpCatalogError(f"帮助文案 topics 必须是字典：{source}")

        for raw_name, raw_topic in topics.items():
            name = self.normalize_command_name(str(raw_name))
            if not name:
                raise HelpCatalogError(f"帮助命令名不能为空：{source}")
            self.topics[name] = self._merge_topic(
                self.topics.get(name, {}),
                raw_topic,
                f"{source} -> {raw_name}",
            )

    def _load_order(self, raw_order: Any, source: str) -> list[str]:
        if not isinstance(raw_order, list):
            raise HelpCatalogError(f"帮助文案 order 必须是列表：{source}")
        return [
            self.normalize_command_name(str(name))
            for name in raw_order
            if self.normalize_command_name(str(name))
        ]

    def _merge_topic(
        self,
        current_topic: dict[str, Any],
        raw_topic: Any,
        source: str,
    ) -> dict[str, Any]:
        if isinstance(raw_topic, str):
            topic = dict(current_topic)
            topic["summary"] = raw_topic
            topic["detail"] = raw_topic
            return topic

        if not isinstance(raw_topic, dict):
            raise HelpCatalogError(f"帮助条目必须是字符串或字典：{source}")

        topic = dict(current_topic)
        for field_name in ("summary", "detail"):
            if field_name in raw_topic:
                value = raw_topic[field_name]
                if not isinstance(value, str):
                    raise HelpCatalogError(
                        f"帮助条目 {field_name} 必须是字符串：{source}"
                    )
                topic[field_name] = value

        if "aliases" in raw_topic:
            aliases = raw_topic["aliases"]
            if not isinstance(aliases, list) or not all(
                isinstance(alias, str) for alias in aliases
            ):
                raise HelpCatalogError(f"帮助条目 aliases 必须是字符串列表：{source}")
            topic["aliases"] = list(aliases)
        return topic
