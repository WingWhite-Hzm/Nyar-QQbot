import asyncio
import re
from threading import RLock

import botpy
from botpy import logging
from botpy.message import C2CMessage, GroupMessage

from nyar_bot.adapters.botpy_compat import install_group_message_parsers
from nyar_bot.adapters.qq_message import (
    build_c2c_message_context,
    build_group_message_context,
    execute_actions,
)
from nyar_bot.ai.memory import (
    MemoryIdentity,
    SensoryMemoryStore,
    ShortTermMemoryStore,
    memory_identity_from_context,
)
from nyar_bot.ai.maintenance import MemoryMaintenanceService, MemoryMaintenanceStateStore
from nyar_bot.ai.runtime import AiRuntime
from nyar_bot.ai.task_state import AiTaskManager
from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.deduplicator import MessageDeduplicator
from nyar_bot.core.dispatcher import dispatch_message_async
from nyar_bot.core.services import CommandServices
from nyar_bot.config import AiConfig
from nyar_bot.storage.message_recorder import MessageRecorder


_log = logging.get_logger()
COMMAND_EVENT_MEMORY_COMMANDS = {
    "r",
    "rh",
    "rd",
    "rc",
    "sc",
    "st",
    "add",
    "jrrp",
    "pic",
    "nn",
}
COMMAND_EVENT_MEMORY_MAX_PARTS = 3
COMMAND_EVENT_MEMORY_MAX_CHARS = 500
COMMAND_NAME_PATTERN = re.compile(r"^[./]([a-zA-Z]+)")


class NyarClient(botpy.Client):
    """负责接收 QQ 事件，并串联适配层和业务分发层。"""

    def __init__(
        self,
        intents: botpy.Intents,
        admin_openid: str,
        ai_config: AiConfig | None = None,
        message_recorder: MessageRecorder | None = None,
        deduplicator: MessageDeduplicator | None = None,
        **kwargs,
    ):
        super().__init__(intents=intents, **kwargs)
        self.admin_openid = admin_openid
        self.ai_config = ai_config or AiConfig()
        self.message_recorder = message_recorder or MessageRecorder()
        self.deduplicator = deduplicator or MessageDeduplicator()
        self.ai_task_lock = RLock()
        self.ai_sensory_memory = self._build_sensory_memory()
        self.ai_short_term_memory = self._build_short_term_memory()
        self.ai_runtime = self._build_ai_runtime()
        self.ai_task_manager = self._build_ai_task_manager()
        self.ai_memory_maintenance = self._build_memory_maintenance()
        self.ai_memory_maintenance_task: asyncio.Task | None = None
        self.command_services = CommandServices(
            message_recorder=self.message_recorder,
            ai_config=self.ai_config,
            ai_sensory_memory=self.ai_sensory_memory,
            ai_short_term_memory=self.ai_short_term_memory,
            ai_task_lock=self.ai_task_lock,
            ai_runtime=self.ai_runtime,
            ai_task_manager=self.ai_task_manager,
        )

    async def _bot_login(self, token):
        """登录后为旧版 SDK 安装官方新增的群全量消息解析器。"""
        await super()._bot_login(token)
        install_group_message_parsers(self)
        _log.info("已注册 GROUP_MESSAGE_CREATE 群全量消息事件解析器")

    async def on_ready(self):
        _log.info(f"robot 「{self.robot.name}」 on_ready!")
        self._start_memory_maintenance()

    async def on_group_at_message_create(self, message: GroupMessage):
        """处理 QQ 群 @ 消息。"""
        context = build_group_message_context(message)
        await self._handle_message(message._api, context)

    async def on_group_message_create(self, message: GroupMessage):
        """处理群主授权后的 QQ 群全量消息。"""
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

        if self.deduplicator.is_duplicate(context.message_id):
            _log.debug("忽略重复消息：%s", context.message_id)
            return

        self._mark_memory_activity()
        self.message_recorder.record(context)
        memory_identity = self._memory_identity(context)
        self._record_ai_sensory_memory(context, memory_identity)
        actions = await dispatch_message_async(context, self.command_services)
        await execute_actions(api, context, actions)
        self._record_ai_command_event_memory(context, actions, self._memory_identity(context))

    def _build_sensory_memory(self) -> SensoryMemoryStore | None:
        if not self.ai_config.enabled:
            return None
        return SensoryMemoryStore(
            self.ai_config.sensory_memory_path,
            max_entries=self.ai_config.sensory_memory_max_entries,
            max_chars=self.ai_config.sensory_memory_max_chars,
        )

    def _build_short_term_memory(self) -> ShortTermMemoryStore | None:
        if not self.ai_config.enabled:
            return None
        return ShortTermMemoryStore(
            self.ai_config.short_term_memory_path,
            max_entries=self.ai_config.short_term_memory_max_entries,
            max_chars=self.ai_config.short_term_memory_max_chars,
            compact_recent_entries=self.ai_config.short_term_memory_compact_recent_entries,
            summary_max_chars=self.ai_config.short_term_memory_summary_max_chars,
        )

    def _build_ai_runtime(self) -> AiRuntime | None:
        if not self.ai_config.enabled:
            return None
        return AiRuntime(
            config=self.ai_config,
            sensory_store=self.ai_sensory_memory,
            short_term_store=self.ai_short_term_memory,
            message_recorder=self.message_recorder,
            task_lock=self.ai_task_lock,
        )

    def _build_ai_task_manager(self) -> AiTaskManager | None:
        if not self.ai_config.enabled:
            return None
        return AiTaskManager()

    def _build_memory_maintenance(self) -> MemoryMaintenanceService | None:
        if not self.ai_config.enabled or not self.ai_config.memory_maintenance_enabled:
            return None
        if self.ai_sensory_memory is None or self.ai_short_term_memory is None:
            return None
        return MemoryMaintenanceService(
            sensory_store=self.ai_sensory_memory,
            short_term_store=self.ai_short_term_memory,
            state_store=MemoryMaintenanceStateStore(
                self.ai_config.memory_maintenance_state_path,
            ),
            interval_seconds=self.ai_config.memory_maintenance_interval_seconds,
            idle_seconds=self.ai_config.memory_maintenance_idle_seconds,
            batch_entries=self.ai_config.memory_maintenance_batch_entries,
            min_entries=self.ai_config.memory_maintenance_min_entries,
            summary_max_chars=self.ai_config.short_term_memory_summary_max_chars,
        )

    def _start_memory_maintenance(self) -> None:
        maintenance = getattr(self, "ai_memory_maintenance", None)
        if maintenance is None:
            return
        task = getattr(self, "ai_memory_maintenance_task", None)
        if task is not None and not task.done():
            return
        self.ai_memory_maintenance_task = asyncio.create_task(
            maintenance.run_forever()
        )

    def _mark_memory_activity(self) -> None:
        maintenance = getattr(self, "ai_memory_maintenance", None)
        if maintenance is not None:
            maintenance.mark_activity()

    def _memory_identity(self, context: MessageContext) -> MemoryIdentity:
        display_info = self.message_recorder.get_display_name_info(context)
        return memory_identity_from_context(
            context,
            display_name=str(display_info.get("display_name", "")),
            display_name_source=str(display_info.get("display_name_source", "fallback")),
        )

    def _record_ai_sensory_memory(
        self,
        context: MessageContext,
        identity: MemoryIdentity,
    ) -> None:
        """AI 启用时记录感觉记忆；写入失败不影响骰娘主流程。"""
        if self.ai_sensory_memory is None:
            return
        if _command_name(context.clean_content) == "ai":
            # .ai 的问答上下文由短时记忆保存，感觉记忆不重复记录命令文本。
            return
        try:
            self.ai_sensory_memory.append_context(context, identity=identity)
        except Exception as error:
            _log.warning("AI 感觉记忆写入失败：%s", error)

    def _record_ai_command_event_memory(
        self,
        context: MessageContext,
        actions: list[Action],
        identity: MemoryIdentity,
    ) -> None:
        """把命令执行结果摘要写入感觉记忆，供后续 AI 理解刚发生的事。"""
        if self.ai_sensory_memory is None:
            return

        event_summary = build_command_event_summary(context, actions)
        if not event_summary:
            return

        try:
            self.ai_sensory_memory.append_event(context, event_summary, identity=identity)
        except Exception as error:
            _log.warning("AI 命令事件记忆写入失败：%s", error)


def build_command_event_summary(
    context: MessageContext,
    actions: list[Action],
) -> str:
    """从命令回复动作中抽取短摘要；普通消息、help、AI、admin 不写入。"""
    command_name = _command_name(context.clean_content)
    if command_name not in COMMAND_EVENT_MEMORY_COMMANDS:
        return ""

    result_parts = []
    for action in actions:
        summary = _summarize_action_for_memory(action)
        if summary:
            result_parts.append(summary)
        if len(result_parts) >= COMMAND_EVENT_MEMORY_MAX_PARTS:
            break

    if not result_parts:
        return ""

    result_text = "；".join(result_parts)
    return _trim_memory_text(f"执行 .{command_name}，命令结果：{result_text}")


def _command_name(content: str) -> str:
    match = COMMAND_NAME_PATTERN.match(content.strip())
    if not match:
        return ""
    return match.group(1).lower()


def _summarize_action_for_memory(action: Action) -> str:
    if action.type == "reply_text":
        return _trim_memory_text(action.content)

    if action.type == "send_image":
        content = _trim_memory_text(action.content)
        return content or "发送了一张图片"

    # 主动私聊或广播内容可能跨聊天窗口，不放入全局感觉记忆。
    return ""


def _trim_memory_text(content: str) -> str:
    normalized_content = " ".join(str(content).split())
    if len(normalized_content) <= COMMAND_EVENT_MEMORY_MAX_CHARS:
        return normalized_content
    return normalized_content[:COMMAND_EVENT_MEMORY_MAX_CHARS].rstrip() + "..."
