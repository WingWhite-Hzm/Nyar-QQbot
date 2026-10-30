from dataclasses import replace
import botpy
from botpy import logging
from botpy.message import C2CMessage, GroupMessage
from nyar_bot.adapters.botpy_compat import install_group_message_parsers
from nyar_bot.adapters.qq_message import (
    ImageActionError, build_c2c_message_context, build_group_message_context, execute_actions,
)
from nyar_bot.core.action import Action, TargetType
from nyar_bot.core.context import MessageContext
from nyar_bot.core.deduplicator import MessageDeduplicator
from nyar_bot.core.dispatcher import dispatch_message
from nyar_bot.core.help_catalog import HelpCatalog
from nyar_bot.core.reply_templates import DEFAULT_REPLY_TEMPLATES, ReplyTemplates
from nyar_bot.core.services import CommandServices
from nyar_bot.storage.message_recorder import MessageRecorder

_log = logging.get_logger()


class NyarClient(botpy.Client):
    """接收 QQ 事件并执行业务命令，无 AI 后台任务。"""

    def __init__(self, intents: botpy.Intents, admin_openid: str,
                 message_recorder: MessageRecorder | None = None,
                 deduplicator: MessageDeduplicator | None = None, **kwargs):
        super().__init__(intents=intents, **kwargs)
        self.admin_openid = admin_openid
        self.message_recorder = message_recorder or MessageRecorder()
        self.deduplicator = deduplicator or MessageDeduplicator()
        self.command_services = CommandServices(
            message_recorder=self.message_recorder,
            reply_templates=ReplyTemplates("reply_templates.json"),
            help_catalog=HelpCatalog("help_topics.json"),
        )

    async def on_ready(self):
        _log.info(f"robot 「{self.robot.name}」 on_ready! (dice-only)")

    async def _bot_login(self, token):
        """登录后为旧版 SDK 安装官方新增的群全量消息解析器。"""
        await super()._bot_login(token)
        install_group_message_parsers(self)
        _log.info("已注册 GROUP_MESSAGE_CREATE 群全量消息事件解析器")

    async def on_group_at_message_create(self, message: GroupMessage):
        """处理 QQ 群 @ 消息。"""
        context = build_group_message_context(message)
        await self._handle_message(message._api, context)

    async def on_group_message_create(self, message: GroupMessage):
        """处理群主授权后的 QQ 群全量消息。"""
        # 全量消息事件不提供可可靠识别的机器人 @ 标记，不能把 @ 当作独立触发条件。
        context = build_group_message_context(
            message,
            event_type="group_message_create",
            is_at=False,
        )
        await self._handle_message(message._api, context)

    async def on_c2c_message_create(self, message: C2CMessage):
        """处理 QQ 单聊消息。"""
        context = build_c2c_message_context(message, self.admin_openid)
        await self._handle_message(message._api, context)

    async def _handle_message(self, api, context: MessageContext) -> None:
        """统一执行消息过滤、记录、分发和回复。"""
        if context.is_from_bot:
            _log.debug("忽略机器人发送的消息：%s", context.message_id)
            return

        if self._should_skip_group_full_message(context):
            _log.debug("忽略未启用功能的群全量普通消息：%s", context.message_id)
            return

        if self.deduplicator.is_duplicate(context.message_id):
            _log.debug("忽略重复消息：%s", context.message_id)
            return

        try:
            self.message_recorder.record(context)
        except Exception as error:
            _log.exception("消息准备阶段失败")
            await self._send_failure_reply(
                api,
                context,
                "system.prepare_failed",
                error,
            )
            return

        try:
            actions = dispatch_message(context, self.command_services)
        except Exception as error:
            _log.exception("消息分发阶段失败")
            await self._send_failure_reply(
                api,
                context,
                "system.dispatch_failed",
                error,
            )
            return

        try:
            await self._execute_actions(api, context, actions)
        except ImageActionError as error:
            _log.exception("图片动作执行失败")
            await self._send_failure_reply(
                api,
                context,
                "system.image_failed",
                error,
            )
            return
        except Exception as error:
            _log.exception("消息动作执行失败")
            await self._send_failure_reply(
                api,
                context,
                "system.action_failed",
                error,
            )
            return

    async def _send_failure_reply(
        self,
        api,
        context: MessageContext,
        template_key: str,
        error: Exception,
    ) -> None:
        """尽力回复错误提示；若 QQ 文字接口也失败，只记录日志并结束。"""
        template_values = {
            "error": str(error),
            "error_type": type(error).__name__,
            "message_id": context.message_id,
            "chat_type": context.chat_type,
            "chat_id": context.chat_id,
        }
        try:
            content = self.command_services.reply_templates.render(
                template_key,
                **template_values,
            )
        except Exception:
            _log.exception("错误回复模板渲染失败，改用内置默认模板：%s", template_key)
            content = DEFAULT_REPLY_TEMPLATES[template_key].format_map(template_values)

        try:
            await self._execute_actions(
                api,
                context,
                [Action.reply_text(content)],
            )
        except Exception:
            _log.exception("错误提示发送失败，无法继续向当前会话回复")

    async def _execute_actions(self, api, context: MessageContext, actions: list[Action]) -> None:
        # 只有平台确认发送后的正文才进入目标域回放，暗骰私聊不能泄漏到群回放。
        async def on_sent(action: Action, target_type: TargetType, target_id: str) -> None:
            self._record_replay_reply(context, action, target_type, target_id)
        await execute_actions(api, context, actions, on_sent=on_sent)

    def _should_skip_group_full_message(self, context: MessageContext) -> bool:
        if not _is_group_full_message(context):
            return False
        if context.clean_content.strip().startswith((".", "/")):
            return False
        return not self._is_replay_enabled(context)


    def _record_replay_reply(
        self,
        source_context: MessageContext,
        action: Action,
        target_type: TargetType,
        target_id: str,
    ) -> None:
        content = str(action.content).strip()
        if not content:
            return

        if target_type == "group":
            target_context = replace(
                source_context,
                chat_type="group",
                chat_id=target_id,
                group_id=target_id,
                private_id="",
            )
        else:
            target_context = replace(
                source_context,
                chat_type="private",
                chat_id=target_id,
                user_id=target_id,
                group_id="",
                private_id=target_id,
            )

        try:
            self.message_recorder.record_replay_reply(target_context, content)
        except Exception as error:
            _log.warning("机器人回复写入回放失败：%s", error)

    def _is_replay_enabled(self, context: MessageContext) -> bool:
        try:
            return self.message_recorder.replay_store.is_enabled(context)
        except Exception as error:
            _log.warning("回放状态读取失败，按未启用处理：%s", error)
            return False


def _is_group_full_message(context: MessageContext) -> bool:
    return (
        context.is_group_chat()
        and context.event_type == "group_message_create"
        and not context.is_at
    )
