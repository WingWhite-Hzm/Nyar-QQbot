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
    "common.user_name": "用户",
    "common.unnamed_character": "未命名角色",
    "system.prepare_failed": "消息记录失败，请稍后重试。",
    "system.dispatch_failed": "消息处理失败，请稍后重试。",
    "system.action_failed": "回复发送失败，请稍后重试。",
    "system.image_failed": "图片发送失败，请稍后重试。",
    "admin.usage": (
        "管理员指令格式：\n"
        ".admin send group <群OpenID> <消息>\n"
        ".admin send private <用户OpenID> <消息>\n"
        ".admin broadcast group <消息>\n"
        ".admin broadcast private <消息>"
    ),
    "admin.nickname_ambiguous": "该昵称对应多个用户，暂时无法确定发送目标。",
    "admin.send_submitted": "已提交{target_name}主动消息：{target_id}",
    "admin.recorder_unavailable": "消息记录器尚未初始化，无法执行广播。",
    "admin.broadcast_no_targets": "没有可用的{target_name}广播目标。",
    "admin.broadcast_submitted": "已提交{target_name}广播，共 {count} 个目标。",
    "ai.switch.usage": "AI 聊天开关用法：.ai / .ai on / .ai off / .ai reset",
    "ai.disabled": "AI 功能尚未启用，请先在本地 config.json 中设置 ai.enabled=true。",
    "ai.switch.status": "当前聊天的 AI 聊天：{status}。使用 .ai on / .ai off 切换。",
    "ai.switch.enabled": "已开启当前聊天的 AI 聊天。",
    "ai.switch.disabled": "已关闭当前聊天的 AI 聊天。",
    "ai.switch.state_error": "AI 聊天状态读写失败：{error}",
    "ai.window.invalid_message": "这条消息太长或缺少有效标识，请拆分后再发送。",
    "ai.reply.group": "回复模式：群聊关键词或可识别的 @ 触发。",
    "ai.reply.private": "回复模式：私聊逐条回复。",
    "ai.window.status.disabled": "周期回复未启用。",
    "ai.window.status.decision": "回复模式：每 {interval_seconds} 秒结合上下文决定回复或沉默；已读与发送分别记录，关键词即时触发。",
    "ai.window.status.excluded": "当前聊天未加入周期回复名单。",
    "ai.window.status.enabled": "回复模式：每 {interval_seconds} 秒检查并合并待回复消息；关键词即时触发。",
    "ai.window.status.paused": "已配置每 {interval_seconds} 秒检查；当前聊天已关闭，使用 .ai on 启用。",
    "ai.session.reset_success": "当前聊天的 AI 上下文已重置。",
    "ai.session.reset_unavailable": "当前 AI 后端不支持会话重置。",
    "ai.session.reset_failed": "AI 上下文重置失败，请稍后重试。",
    "rag.usage": "文件检索用法：.rag <问题>",
    "rag.disabled": "本地文件检索尚未启用。",
    "rag.mode_unavailable": "当前 RAG 发布模式为 {mode}，暂不允许把资料注入回复。",
    "rag.external_api_blocked": "当前使用外部模型，但管理员尚未允许本地资料外发。",
    "replay.usage": "回放记录用法：.replay / .replay status / .replay on / .replay off",
    "replay.recorder_unavailable": "消息记录器尚未初始化，无法操作回放记录。",
    "replay.status": "当前聊天的回放记录：{status}。已记录 {count} 条。",
    "replay.enabled": "已开启当前聊天的回放记录。",
    "replay.disabled": "已关闭当前聊天的回放记录。已记录 {count} 条。",
    "replay.state_error": "回放记录状态读写失败：{error}",
    "ai.busy": "AI 正在处理上一条请求，已运行 {elapsed_seconds} 秒。请稍后再试。",
    "ai.busy.timeout": (
        "AI 正在处理上一条请求，已运行 {elapsed_seconds} 秒，"
        "已经超过当前超时设置；请稍后再试，或检查模型服务是否卡住。"
    ),
    "ai.server_unavailable": (
        "AI 模型服务暂时不可用，请确认本地 server 已启动或外部 API 配置正确。\n错误：{error}"
    ),
    "ai.no_models": "AI 模型服务已连接，但没有返回可用模型；如外部 API 不支持模型列表，可设置 ai.check_models=false。",
    "ai.prompt_error": "AI 提示词构建失败：{error}",
    "ai.timeout": "AI 回复超时（当前超时 {timeout_seconds} 秒），请稍后重试或降低 max_tokens。",
    "ai.failed": "AI 回复失败：{error}",
    "ai.empty_reply": "AI 没有返回可发送内容，请稍后重试。",
    "help.usage": "帮助命令格式：.help [命令]，例如 .help r",
    "help.summary_header": "可用命令：",
    "help.summary_footer": "使用 .help <命令> 查看详细说明，例如：.help r",
    "help.not_found": "未找到命令说明：{command}\n使用 .help 查看可用命令。",
    "help.summary_line": ".{name} - {summary}",
    "help.summary_name_only": ".{name}",
    "attribute.import_usage": "角色卡导入格式错误，请使用：.st 角色名-力量40str40 或 .st 力量40str40",
    "attribute.show_usage": "角色卡查看格式：.st show <角色名|序号|card_id|@all> [属性名]；@all 必须指定属性名",
    "attribute.add_usage": "属性变动格式：.add [角色名] <属性> <变动值>，例如 .add 调查员 侦查 -2D3 或 .add 侦查 +5",
    "attribute.recorder_unavailable": "消息记录器尚未初始化，无法操作属性。",
    "attribute.change_recorder_unavailable": "消息记录器尚未初始化，无法修改属性。",
    "attribute.clear_success": "已删除当前作用域下你的 {count} 张角色卡。",
    "attribute.delete_usage": "角色卡删除格式：.st del <序号|card_id|角色名> [更多目标...]",
    "attribute.delete_summary": "已删除 {count} 张角色卡。",
    "attribute.delete_ambiguous": "以下角色名对应多张角色卡，请改用序号或 card_id：{names}",
    "attribute.delete_not_found": "未找到以下角色卡：{names}",
    "attribute.count_too_large": "属性数量不能超过 {max_count} 项。",
    "attribute.value_too_large": "属性值过大：{attribute}",
    "attribute.not_found": "<{card_name}>未找到属性：{attribute}",
    "attribute.change_invalid": "属性变动值错误：{error}",
    "attribute.show_all_usage": "使用 @all 查看时必须指定一个属性名，例如：.st show @all 侦查",
    "attribute.no_viewable_cards": "当前没有可查看的角色卡。",
    "attribute.empty": "<{card_name}>还没有录入属性。",
    "attribute.no_accessible_cards": "当前没有可访问的角色卡。",
    "attribute.list_header": "当前可访问角色卡：",
    "attribute.list_item": "{index}. {card_name}（{scope_name}，属性 {count} 项，card_id={card_id}）",
    "attribute.show_all_header": "当前可访问角色卡的「{attribute}」：",
    "attribute.show_all_missing": "{index}. {card_name}：未录入 {attribute}",
    "attribute.show_all_item": "{index}. {card_name}：{attribute}={value}",
    "attribute.card_ambiguous": "该角色名对应多张角色卡，请先使用 .st list 查看序号或 card_id。",
    "attribute.card_not_found": "未找到角色卡：{selector}",
    "attribute.no_mutable_cards": "当前没有可修改的角色卡。",
    "attribute.card_name_too_long": "角色名过长，最多允许 {max_length} 个字符。",
    "attribute.delta_dice_detail": "变动骰：{details}",
    "attribute.delta_calculation_detail": "计算={expression}",
    "attribute.delta_direct": "直接取值",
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
    "nickname.usage": "昵称指令格式：.nn <昵称>（最多 {max_length} 个字符，不能包含空格）",
    "nickname.recorder_unavailable": "消息记录器尚未初始化，无法修改昵称。",
    "nickname.too_long": "昵称过长，最多允许 {max_length} 个字符。",
    "nickname.whitespace": "昵称不能包含空格或其他空白字符。",
    "nickname.private_conflict": "这个昵称已经被其他用户使用，请更换一个。",
    "nickname.private_updated": "单聊昵称已修改为：{nickname}",
    "nickname.group_conflict": "这个昵称已经被本群其他成员使用，请更换一个。",
    "nickname.group_updated": "本群昵称已修改为：{nickname}{sync_message}",
    "nickname.global_sync_conflict": "（全局昵称未同步：该昵称已被其他用户使用。）",
    "nickname.global_synced": "（已同步为全局昵称。）",
    "picture.usage": "图片命令格式：.pic",
    "picture.failed": "图片发送失败：{error}",
    "jrrp.usage": "今日人品格式：.jrrp",
    "jrrp.failed": "今日人品失败：{error}",
    "jrrp.image_attached": "已附上今日抽签图",
    "jrrp.image_unavailable": "抽签图片暂未配置",
    "jrrp.fallback": "<{name}>今日人品：{luck}/100",
    "dice.roll_error": "骰子表达式错误：{error}",
    "dice.dark_recorder_unavailable": "消息记录器尚未初始化，无法发送暗骰结果。",
    "dice.check_recorder_unavailable": "消息记录器尚未初始化，无法进行检定。",
    "dice.check_no_cards": "当前没有可用于检定的角色卡。",
    "dice.check_error": "检定格式错误：{error}",
    "dice.opposed_error": "对抗骰格式错误：{error}",
    "dice.sanity_recorder_unavailable": "消息记录器尚未初始化，无法进行理智检定。",
    "dice.sanity_no_cards": "当前没有可用于理智检定的角色卡。",
    "dice.sanity_error": "理智检定格式错误：{error}",
    "dice.sanity_forbidden": "<{card_name}>不属于你，不能修改理智。",
    "dice.batch_check_header": "批量检定：{attribute_spec}",
    "dice.batch_check_item": "{index}. <{card_name}>：{success_level}（D100={roll}/{target}）；{details}",
    "dice.batch_check_error": "{index}. <{card_name}>：{error}",
    "dice.batch_sanity_header": "批量理智检定：",
    "dice.batch_sanity_item": (
        "{index}. <{card_name}>：{success_level}（D100={roll}/{old_value}），"
        "理智 {old_value} -> {new_value}（减少 {loss}）；{details}"
    ),
    "dice.batch_sanity_error": "{index}. <{card_name}>：{error}",
    "dice.reason_prefix": "由于{reason}，",
    "dice.opposed_details": "A 明细：{a_details}\nB 明细：{b_details}",
    "dice.single_calculation_detail": "计算={expression}",
    "dice.single_direct_detail": "直接取值",
    "dice.plain_single": "骰点：{expression}\n结果：{total}\n明细：{details}",
    "dice.plain_repeat_header": "重复投掷：{expression}",
    "dice.plain_repeat_item": "{index}. {total}（{details}）",
}


class ReplyTemplateError(Exception):
    """个性化回复模板无法读取或渲染。"""


class ReplyTemplates:
    """加载外部回复文案，并对缺失项使用内置固定格式。"""

    def __init__(
        self,
        file_path: str | Path | None = None,
        overrides: dict[str, str] | None = None,
    ):
        self.templates = dict(DEFAULT_REPLY_TEMPLATES)
        # 记录用户实际配置过的 key，便于命令层在“默认模板”和“用户自定义模板”之间做兼容选择。
        self.custom_keys: set[str] = set()

        # 无参构造只使用内置模板，避免单元测试被本地 reply_templates.json 污染；
        # 真实 Bot 启动时会显式传入外部模板路径。
        path = Path(file_path) if file_path is not None else None

        if path is not None and path.exists():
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
