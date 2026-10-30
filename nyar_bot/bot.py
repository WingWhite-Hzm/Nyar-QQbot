import asyncio
import re
from dataclasses import replace
from threading import RLock

import botpy
from botpy import logging
from botpy.message import C2CMessage, GroupMessage

from nyar_bot.adapters.botpy_compat import install_group_message_parsers
from nyar_bot.adapters.qq_message import (
    ActionExpiredError,
    ImageActionError,
    build_c2c_message_context,
    build_group_message_context,
    execute_actions,
)
from nyar_bot.ai.memory import (
    MemoryIdentity,
    SensoryMemoryStore,
    ShortTermMemoryStore,
    build_sensory_memory_store,
    build_short_term_memory_store,
    memory_identity_from_context,
)
from nyar_bot.ai.chat_service import build_ai_reply_action, display_name_for, dsh_error_action
from nyar_bot.ai.window_replies import WindowReplyService
from nyar_bot.ai.chat_state import (
    AiChatStateStore,
    AiChatTrigger,
    chat_domain_key,
    is_command_message,
)
from nyar_bot.ai.dsh_gateway_client import DshGatewayClient
from nyar_bot.ai.dsh_delivery_outbox import (
    DshDeliveryOutbox,
    DshDeliveryOutboxError,
)
from nyar_bot.ai.long_term_memory import (
    LongTermMemoryCandidateReviewer,
    LongTermMemoryCompactor,
)
from nyar_bot.ai.knowledge_rag import build_knowledge_retrieval_components
from nyar_bot.ai.maintenance import MemoryMaintenanceService, MemoryMaintenanceStateStore
from nyar_bot.ai.memory_rag import LongTermMemoryIndexSyncService
from nyar_bot.ai.memory_extraction import ModelMemoryExtractor
from nyar_bot.ai.memory_repository import (
    JsonLongTermMemoryCandidateRepository,
    JsonLongTermMemoryRepository,
    LazySqliteMemoryConnectionFactory,
    SqliteLongTermMemoryCandidateRepository,
    SqliteLongTermMemoryRepository,
    SqliteMaintenanceStateRepository,
    SqliteMemoryConnectionSettings,
)
from nyar_bot.ai.proactive import AiProactiveGroupTracker, build_proactive_context
from nyar_bot.ai.rag_rollout import RAG_REQUEST_PROACTIVE
from nyar_bot.ai.runtime import AiRuntime
from nyar_bot.ai.task_state import AiTaskManager
from nyar_bot.core.action import Action, TargetType
from nyar_bot.core.context import MessageContext
from nyar_bot.core.deduplicator import MessageDeduplicator
from nyar_bot.core.dispatcher import dispatch_message_async
from nyar_bot.core.help_catalog import HelpCatalog
from nyar_bot.core.reply_templates import DEFAULT_REPLY_TEMPLATES, ReplyTemplates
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
        self.ai_task_lock = RLock() if self._uses_legacy_ai_pipeline() else None
        self.ai_sensory_memory = self._build_sensory_memory()
        self.ai_short_term_memory = self._build_short_term_memory()
        ai_runtime = self._build_ai_runtime()
        ai_task_manager = self._build_ai_task_manager()
        ai_chat_state_store = self._build_ai_chat_state_store()
        ai_chat_trigger = self._build_ai_chat_trigger(ai_chat_state_store)
        dsh_gateway_client = self._build_dsh_gateway_client()
        self.dsh_delivery_outbox = self._build_dsh_delivery_outbox()
        self.dsh_delivery_retry_task: asyncio.Task | None = None
        self._dsh_delivery_flush_lock: asyncio.Lock | None = None
        self._dsh_delivery_recovery_completed = False
        self.ai_proactive_group_tracker = self._build_ai_proactive_group_tracker()
        self.ai_group_apis = {}
        self.ai_memory_maintenance = self._build_memory_maintenance()
        self.ai_memory_maintenance_task: asyncio.Task | None = None
        self.ai_proactive_reply_task: asyncio.Task | None = None
        self._dsh_ai_tasks: dict[str, set[asyncio.Task]] = {}
        self.command_services = CommandServices(
            message_recorder=self.message_recorder,
            reply_templates=ReplyTemplates("reply_templates.json"),
            help_catalog=HelpCatalog("help_topics.json"),
            ai_config=self.ai_config,
            ai_sensory_memory=self.ai_sensory_memory,
            ai_short_term_memory=self.ai_short_term_memory,
            ai_task_lock=self.ai_task_lock,
            ai_runtime=ai_runtime,
            ai_task_manager=ai_task_manager,
            ai_chat_state_store=ai_chat_state_store,
            ai_chat_trigger=ai_chat_trigger,
            ai_chat_cancel_pending=self._cancel_pending_ai_chat_tasks,
            ai_chat_reset_session=self._reset_dsh_session,
            dsh_gateway_client=dsh_gateway_client,
        )
        self.window_replies = None
        if self.ai_config.enabled and self._is_dsh_backend() and self.ai_config.window_reply_enabled:
            self.window_replies = WindowReplyService(
                config=self.ai_config, state_store=ai_chat_state_store,
                gateway=dsh_gateway_client, outbox=self.dsh_delivery_outbox,
                send_actions=self._execute_actions, record_delivery=self._record_dsh_delivery,
                error_action=lambda error: dsh_error_action(error, self.command_services),
                display_name=lambda context: display_name_for(context, self.command_services),
                reply_templates=self.command_services.reply_templates,
            )

    async def _bot_login(self, token):
        """登录后为旧版 SDK 安装官方新增的群全量消息解析器。"""
        await super()._bot_login(token)
        install_group_message_parsers(self)
        _log.info("已注册 GROUP_MESSAGE_CREATE 群全量消息事件解析器")

    async def on_ready(self):
        _log.info(f"robot 「{self.robot.name}」 on_ready!")
        self._start_dsh_delivery_recovery()
        self._start_memory_maintenance()
        self._start_ai_proactive_replies()
        if getattr(self, "window_replies", None) is not None:
            self.window_replies.start(self.api)
            scopes = set(self.ai_config.window_reply_scope_keys)
            _log.info(
                "event=window_started interval_seconds=%s configured_groups=%s configured_private=%s",
                self.ai_config.window_reply_interval_seconds,
                sum(scope.startswith("group:") for scope in scopes),
                sum(scope.startswith("private:user:") for scope in scopes),
            )
        elif self.ai_config.enabled and self._is_dsh_backend():
            _log.info("event=window_disabled reply_mode=phase_one")

    async def close(self) -> None:
        if getattr(self, "window_replies", None) is not None:
            await self.window_replies.close()
        await super().close()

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
            self._mark_memory_activity()
            self._remember_group_api(api, context)
            self._mark_ai_proactive_group_activity(context)
            self.message_recorder.record(context)
            if not self._is_dsh_backend():
                memory_identity = self._memory_identity(context)
                self._record_ai_sensory_memory(context, memory_identity)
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
            actions = await dispatch_message_async(context, self.command_services)
            if not actions:
                windows = getattr(self, "window_replies", None)
                if windows is not None and await windows.offer(api, context):
                    return
                actions = await self._build_ai_chat_actions(context)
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

        if not self._is_dsh_backend():
            self._record_ai_command_event_memory(
                context,
                actions,
                self._memory_identity(context),
            )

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

    def _build_sensory_memory(self) -> SensoryMemoryStore | None:
        if not self._uses_legacy_ai_pipeline():
            return None
        return build_sensory_memory_store(self.ai_config)

    def _build_short_term_memory(self) -> ShortTermMemoryStore | None:
        if not self._uses_legacy_ai_pipeline():
            return None
        return build_short_term_memory_store(self.ai_config)

    def _build_ai_runtime(self) -> AiRuntime | None:
        if not self._uses_legacy_ai_pipeline():
            return None
        return AiRuntime(
            config=self.ai_config,
            sensory_store=self.ai_sensory_memory,
            short_term_store=self.ai_short_term_memory,
            message_recorder=self.message_recorder,
            task_lock=self.ai_task_lock,
        )

    def _build_ai_task_manager(self) -> AiTaskManager | None:
        if not self._uses_legacy_ai_pipeline():
            return None
        return AiTaskManager()

    def _uses_legacy_ai_pipeline(self) -> bool:
        return self.ai_config.enabled and not self._is_dsh_backend()

    def _is_dsh_backend(self) -> bool:
        return self.ai_config.backend == "dsh"

    def _build_ai_chat_state_store(self) -> AiChatStateStore | None:
        if not self.ai_config.enabled:
            return None
        return AiChatStateStore(self.ai_config.chat_state_path)

    def _build_ai_chat_trigger(
        self,
        state_store: AiChatStateStore | None,
    ) -> AiChatTrigger | None:
        if state_store is None:
            return None
        return AiChatTrigger(
            state_store,
            keywords=self.ai_config.trigger_keywords,
        )

    def _build_ai_proactive_group_tracker(self) -> AiProactiveGroupTracker | None:
        if (
            not self.ai_config.enabled
            or self.ai_config.backend == "dsh"
            or not self.ai_config.proactive_reply_enabled
        ):
            return None
        return AiProactiveGroupTracker()

    def _build_dsh_gateway_client(self) -> DshGatewayClient | None:
        if not self.ai_config.enabled or self.ai_config.backend != "dsh":
            return None
        return DshGatewayClient.from_ai_config(self.ai_config)

    def _build_dsh_delivery_outbox(self) -> DshDeliveryOutbox | None:
        if not self.ai_config.enabled or self.ai_config.backend != "dsh":
            return None
        outbox = DshDeliveryOutbox(self.ai_config.dsh_delivery_outbox_path)
        outbox.initialize()
        return outbox

    async def _build_ai_chat_actions(self, context: MessageContext) -> list[Action]:
        trigger = self.command_services.ai_chat_trigger
        if trigger is None:
            return []

        decision = trigger.should_reply(context)
        if not decision.should_reply:
            return []

        current_task = asyncio.current_task()
        task_key = chat_domain_key(context)
        if self._is_dsh_backend() and current_task is not None:
            self._dsh_ai_tasks.setdefault(task_key, set()).add(current_task)
        try:
            action = await build_ai_reply_action(context, self.command_services)
        finally:
            if self._is_dsh_backend() and current_task is not None:
                tasks = self._dsh_ai_tasks.get(task_key)
                if tasks is not None:
                    tasks.discard(current_task)
                    if not tasks:
                        self._dsh_ai_tasks.pop(task_key, None)
        try:
            current_state = trigger.state_store.snapshot(context)
            state_changed = (
                not current_state.enabled
                or current_state.revision != decision.state_revision
            )
        except Exception as error:
            _log.warning(
                "event=ai_reply_suppressed reason=chat_state_unavailable "
                "scope_kind=%s error_type=%s",
                context.chat_type,
                type(error).__name__,
            )
            await self._record_dsh_delivery(
                action,
                status="failed",
                error_code="chat_state_unavailable",
                error_message="AI chat state could not be verified before delivery",
            )
            return []
        if state_changed:
            _log.info(
                "event=ai_reply_suppressed reason=chat_state_changed scope_kind=%s",
                context.chat_type,
            )
            await self._record_dsh_delivery(
                action,
                status="failed",
                error_code="chat_state_changed",
                error_message="AI chat state changed before delivery",
            )
            return []
        if action.type != "none":
            self._mark_ai_proactive_reply_done(context)
        return [action]

    def _cancel_pending_ai_chat_tasks(self, context: MessageContext) -> None:
        windows = getattr(self, "window_replies", None)
        if windows is not None:
            windows.cancel_scope(context)
        task_key = chat_domain_key(context)
        current_task = asyncio.current_task()
        cancelled = 0
        for task in tuple(getattr(self, "_dsh_ai_tasks", {}).get(task_key, ())):
            if task is current_task or task.done():
                continue
            task.cancel()
            cancelled += 1
        if cancelled:
            _log.info(
                "event=ai_requests_cancelled reason=chat_disabled "
                "scope_kind=%s count=%s",
                context.chat_type,
                cancelled,
            )

    async def _reset_dsh_session(self, context: MessageContext) -> None:
        if not self._is_dsh_backend():
            raise RuntimeError("DSH session reset is unavailable")
        client = self.command_services.dsh_gateway_client
        if client is None:
            raise RuntimeError("DSH gateway client is unavailable")
        windows = getattr(self, "window_replies", None)
        if windows is not None:
            windows.pause_scope(context)
        try:
            self._cancel_pending_ai_chat_tasks(context)
            await client.reset_session(context)
        finally:
            if windows is not None:
                windows.resume_scope(context)

    def _remember_group_api(self, api, context: MessageContext) -> None:
        if (
            self._is_dsh_backend()
            or self.ai_proactive_group_tracker is None
            or not context.is_group_chat()
        ):
            return
        group_id = context.group_id or context.chat_id
        if group_id:
            self.ai_group_apis[group_id] = api

    def _mark_ai_proactive_group_activity(self, context: MessageContext) -> None:
        tracker = self.ai_proactive_group_tracker
        if tracker is None:
            return
        state_store = self.command_services.ai_chat_state_store
        if state_store is None or not state_store.is_enabled(context):
            return
        tracker.mark_message(context)

    def _mark_ai_proactive_reply_done(self, context: MessageContext) -> None:
        tracker = self.ai_proactive_group_tracker
        if tracker is None or not context.is_group_chat():
            return
        group_id = context.group_id or context.chat_id
        if group_id:
            tracker.mark_replied(group_id, context.message_id)

    def _start_ai_proactive_replies(self) -> None:
        if self._is_dsh_backend() or self.ai_proactive_group_tracker is None:
            return
        task = self.ai_proactive_reply_task
        if task is not None and not task.done():
            return
        self.ai_proactive_reply_task = asyncio.create_task(
            self._run_ai_proactive_replies()
        )

    async def _run_ai_proactive_replies(self) -> None:
        if self._is_dsh_backend():
            return
        while True:
            await asyncio.sleep(self.ai_config.proactive_reply_interval_seconds)
            await self._run_ai_proactive_reply_once()

    async def _run_ai_proactive_reply_once(self) -> None:
        tracker = self.ai_proactive_group_tracker
        if tracker is None:
            return
        state_store = self.command_services.ai_chat_state_store
        if state_store is None:
            return

        for snapshot in tracker.pending_snapshots():
            if not state_store.is_enabled(snapshot.context):
                tracker.mark_replied(snapshot.group_id, snapshot.last_message_id)
                continue
            task_manager = self.command_services.ai_task_manager
            if task_manager is not None and task_manager.current_status() is not None:
                return

            api = self.ai_group_apis.get(snapshot.group_id)
            if api is None:
                continue

            proactive_context = build_proactive_context(
                snapshot,
                prompt=self.ai_config.proactive_reply_prompt,
            )
            action = await build_ai_reply_action(
                proactive_context,
                self.command_services,
                suppress_busy=True,
                suppress_errors=True,
                allow_file_rag=self.ai_config.rag_proactive_enabled,
                rag_request_kind=RAG_REQUEST_PROACTIVE,
            )
            if action.type == "none" or not action.content:
                continue

            try:
                await self._execute_actions(
                    api,
                    proactive_context,
                    [Action.send_text("group", snapshot.group_id, action.content)],
                )
            except Exception as error:
                _log.warning("AI 群聊主动回复发送失败：%s", error)
                continue

            tracker.mark_replied(snapshot.group_id, snapshot.last_message_id)

    async def _execute_actions(
        self,
        api,
        context: MessageContext,
        actions: list[Action],
    ) -> None:
        """执行动作，并在每条消息确认发送后写入目标聊天域的回放。"""
        async def on_before_send(
            action: Action,
            _target_type: TargetType,
            _target_id: str,
        ) -> bool:
            windows = getattr(self, "window_replies", None)
            if windows is not None and not windows.can_send(action):
                await self._record_dsh_delivery(
                    action, status="failed", error_code="chat_state_changed",
                    error_message="AI chat state changed before delivery",
                )
                return False
            action_id = action.delivery_action_id.strip()
            outbox = getattr(self, "dsh_delivery_outbox", None)
            if not action_id or outbox is None:
                return True
            try:
                staged = outbox.stage(action_id)
            except DshDeliveryOutboxError as error:
                _log.warning(
                    "event=dsh_delivery_suppressed reason=outbox_unavailable "
                    "error_type=%s",
                    type(error).__name__,
                )
                await self._record_dsh_delivery_direct(
                    action,
                    status="failed",
                    error_code="delivery_state_unavailable",
                    error_message="Bot delivery state could not be persisted",
                )
                return False
            if not staged:
                _log.info("event=dsh_delivery_suppressed reason=already_tracked")
                await self._flush_dsh_delivery_outbox()
            return staged

        async def on_sent(action: Action, target_type: TargetType, target_id: str) -> None:
            windows = getattr(self, "window_replies", None)
            replied_at = windows.clock() if windows is not None else None
            try:
                await self._record_dsh_delivery(action, status="sent")
            finally:
                self._record_replay_reply(context, action, target_type, target_id)
                if windows is not None and target_type == context.chat_type and target_id == context.chat_id:
                    windows.note_sent(context, action)
                    windows.note_reply(context, now=replied_at)

        async def on_failed(
            action: Action,
            _target_type: TargetType,
            _target_id: str,
            error: Exception,
        ) -> None:
            if isinstance(error, ActionExpiredError):
                await self._record_dsh_delivery(
                    action,
                    status="expired",
                    error_code="action_expired",
                    error_message="DSH reply expired before QQ delivery",
                )
                return
            await self._record_dsh_delivery(
                action,
                status="uncertain",
                error_code=f"qq_{type(error).__name__}"[:128],
                error_message="QQ delivery outcome is uncertain",
            )

        await execute_actions(
            api,
            context,
            actions,
            on_before_send=on_before_send,
            on_sent=on_sent,
            on_failed=on_failed,
        )

    async def _record_dsh_delivery(
        self,
        action: Action,
        *,
        status: str,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        action_id = action.delivery_action_id.strip()
        client = self.command_services.dsh_gateway_client
        if not action_id or client is None:
            return
        windows = getattr(self, "window_replies", None)
        if windows is not None:
            windows.note_delivery(action, status=status, error_code=error_code,
                                  error_message=error_message)
        outbox = getattr(self, "dsh_delivery_outbox", None)
        if outbox is not None:
            try:
                outbox.mark_receipt(
                    action_id,
                    status=status,
                    error_code=error_code,
                    error_message=error_message,
                )
            except DshDeliveryOutboxError as error:
                _log.warning(
                    "event=dsh_delivery_outbox_write_failed error_type=%s",
                    type(error).__name__,
                )
                await self._record_dsh_delivery_direct(
                    action,
                    status=status,
                    error_code=error_code,
                    error_message=error_message,
                )
                return
            await self._flush_dsh_delivery_outbox()
            return
        await self._record_dsh_delivery_direct(
            action,
            status=status,
            error_code=error_code,
            error_message=error_message,
        )

    async def _record_dsh_delivery_direct(
        self,
        action: Action,
        *,
        status: str,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        action_id = action.delivery_action_id.strip()
        client = self.command_services.dsh_gateway_client
        if not action_id or client is None:
            return
        try:
            await client.record_delivery(
                action_id,
                status=status,
                error_code=error_code,
                error_message=error_message,
            )
        except Exception as error:
            _log.warning(
                "DSH 投递回执写入失败：action_id=%s error_type=%s",
                action_id,
                type(error).__name__,
            )

    def _start_dsh_delivery_recovery(self) -> None:
        outbox = getattr(self, "dsh_delivery_outbox", None)
        if outbox is None:
            return
        if not getattr(self, "_dsh_delivery_recovery_completed", False):
            try:
                recovered = outbox.recover_pending()
            except DshDeliveryOutboxError as error:
                _log.warning(
                    "event=dsh_delivery_recovery_failed error_type=%s",
                    type(error).__name__,
                )
                return
            self._dsh_delivery_recovery_completed = True
            if recovered:
                _log.warning(
                    "event=dsh_delivery_recovered status=uncertain count=%s",
                    recovered,
                )
        task = getattr(self, "dsh_delivery_retry_task", None)
        if task is not None and not task.done():
            return
        self.dsh_delivery_retry_task = asyncio.create_task(
            self._run_dsh_delivery_retries()
        )

    async def _run_dsh_delivery_retries(self) -> None:
        while True:
            await self._flush_dsh_delivery_outbox()
            await asyncio.sleep(self.ai_config.dsh_delivery_retry_seconds)

    async def _flush_dsh_delivery_outbox(self) -> None:
        outbox = getattr(self, "dsh_delivery_outbox", None)
        client = self.command_services.dsh_gateway_client
        if outbox is None or client is None:
            return
        lock = getattr(self, "_dsh_delivery_flush_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._dsh_delivery_flush_lock = lock
        async with lock:
            try:
                receipts = outbox.pending_receipts()
            except DshDeliveryOutboxError as error:
                _log.warning(
                    "event=dsh_delivery_outbox_read_failed error_type=%s",
                    type(error).__name__,
                )
                return
            for receipt in receipts:
                try:
                    await client.record_delivery(
                        receipt.action_id,
                        status=receipt.status,
                        error_code=receipt.error_code,
                        error_message=receipt.error_message,
                    )
                    outbox.acknowledge(receipt.action_id)
                except Exception as error:
                    _log.warning(
                        "event=dsh_delivery_retry_failed action_id=%s error_type=%s",
                        receipt.action_id,
                        type(error).__name__,
                    )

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

    def _build_memory_maintenance(self) -> MemoryMaintenanceService | None:
        if (
            not self._uses_legacy_ai_pipeline()
            or not self.ai_config.memory_maintenance_enabled
        ):
            return None
        if self.ai_sensory_memory is None or self.ai_short_term_memory is None:
            return None
        candidate_repository = self._build_long_term_candidate_repository()
        long_term_memory_repository = self._build_long_term_memory_repository()
        return MemoryMaintenanceService(
            sensory_store=self.ai_sensory_memory,
            short_term_store=self.ai_short_term_memory,
            state_store=self._build_memory_maintenance_state_store(),
            interval_seconds=self.ai_config.memory_maintenance_interval_seconds,
            idle_seconds=self.ai_config.memory_maintenance_idle_seconds,
            batch_entries=self.ai_config.memory_maintenance_batch_entries,
            min_entries=self.ai_config.memory_maintenance_min_entries,
            summary_max_chars=self.ai_config.short_term_memory_summary_max_chars,
            candidate_repository=candidate_repository,
            candidate_reviewer=self._build_long_term_candidate_reviewer(
                candidate_repository,
                long_term_memory_repository,
            ),
            memory_extractor=self._build_memory_extractor(),
            long_term_compactor=self._build_long_term_memory_compactor(
                long_term_memory_repository,
            ),
            long_term_index_syncer=self._build_long_term_index_syncer(
                long_term_memory_repository,
            ),
        )

    def _build_memory_maintenance_state_store(self) -> MemoryMaintenanceStateStore:
        if self.ai_config.memory_maintenance_state_backend == "sqlite":
            return MemoryMaintenanceStateStore(
                self.ai_config.memory_maintenance_state_path,
                repository=SqliteMaintenanceStateRepository(
                    LazySqliteMemoryConnectionFactory(
                        SqliteMemoryConnectionSettings.from_ai_config(self.ai_config)
                    )
                ),
            )
        return MemoryMaintenanceStateStore(self.ai_config.memory_maintenance_state_path)

    def _build_long_term_candidate_repository(self):
        if not self.ai_config.long_term_memory_candidate_enabled:
            return None
        if self.ai_config.long_term_memory_backend == "sqlite":
            return SqliteLongTermMemoryCandidateRepository(
                LazySqliteMemoryConnectionFactory(
                    SqliteMemoryConnectionSettings.from_ai_config(self.ai_config)
                )
            )
        return JsonLongTermMemoryCandidateRepository(
            self.ai_config.long_term_memory_candidate_path
        )

    def _build_long_term_candidate_reviewer(
        self,
        candidate_repository,
        long_term_memory_repository,
    ):
        if candidate_repository is None:
            return None
        if not self.ai_config.long_term_memory_auto_review_enabled:
            return None
        return LongTermMemoryCandidateReviewer(
            candidate_repository=candidate_repository,
            memory_repository=long_term_memory_repository,
            batch_entries=self.ai_config.long_term_memory_review_batch_entries,
        )

    def _build_long_term_memory_repository(self):
        if self.ai_config.long_term_memory_backend == "sqlite":
            return SqliteLongTermMemoryRepository(
                LazySqliteMemoryConnectionFactory(
                    SqliteMemoryConnectionSettings.from_ai_config(self.ai_config)
                )
            )
        return JsonLongTermMemoryRepository(self.ai_config.long_term_memory_path)

    def _build_long_term_memory_compactor(self, long_term_memory_repository):
        if not self.ai_config.long_term_memory_compaction_enabled:
            return None
        return LongTermMemoryCompactor(
            memory_repository=long_term_memory_repository,
            max_entries_per_scope=(
                self.ai_config.long_term_memory_compaction_max_entries_per_scope
            ),
            max_chars_per_scope=(
                self.ai_config.long_term_memory_compaction_max_chars_per_scope
            ),
            batch_scopes=self.ai_config.long_term_memory_compaction_batch_scopes,
        )

    def _build_long_term_index_syncer(self, long_term_memory_repository):
        if (
            not self.ai_config.rag_enabled
            or not self.ai_config.rag_memory_enabled
            or self.ai_config.rag_retrieval_mode != "hybrid"
        ):
            return None
        components = build_knowledge_retrieval_components(
            self.ai_config,
            retrieval_mode="hybrid",
        )
        return LongTermMemoryIndexSyncService(
            long_term_memory_repository,
            components.retrieval_index,
        )

    def _build_memory_extractor(self):
        if not self.ai_config.memory_model_extraction_enabled:
            return None
        return ModelMemoryExtractor(
            config=self.ai_config,
            task_lock=self.ai_task_lock,
        )

    def _start_memory_maintenance(self) -> None:
        if self._is_dsh_backend():
            return
        maintenance = self.ai_memory_maintenance
        if maintenance is None:
            return
        task = self.ai_memory_maintenance_task
        if task is not None and not task.done():
            return
        self.ai_memory_maintenance_task = asyncio.create_task(
            maintenance.run_forever()
        )

    def _mark_memory_activity(self) -> None:
        if self._is_dsh_backend():
            return
        maintenance = self.ai_memory_maintenance
        if maintenance is not None:
            maintenance.mark_activity()

    def _should_skip_group_full_message(self, context: MessageContext) -> bool:
        """跳过无功能需求的群全量普通消息，避免高活跃群持续触发磁盘写入。"""
        if not _is_group_full_message(context):
            return False
        if is_command_message(context.clean_content):
            return False
        if self._is_replay_enabled(context):
            return False
        return not self._is_ai_chat_enabled(context)

    def _is_ai_chat_enabled(self, context: MessageContext) -> bool:
        state_store = self.command_services.ai_chat_state_store
        if state_store is None:
            return False
        try:
            return state_store.is_enabled(context)
        except Exception as error:
            _log.warning("AI 聊天状态读取失败，跳过群全量普通消息：%s", error)
            return False

    def _is_replay_enabled(self, context: MessageContext) -> bool:
        try:
            return self.message_recorder.replay_store.is_enabled(context)
        except Exception as error:
            _log.warning("回放状态读取失败，按未启用处理：%s", error)
            return False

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
        if self._is_dsh_backend() or self.ai_sensory_memory is None:
            return
        if _command_name(context.clean_content) == "ai":
            # .ai 的问答上下文由短时记忆保存，感觉记忆不重复记录命令文本。
            return
        if not self._should_collect_ai_memory(context):
            return
        if (
            _is_group_full_message(context)
            and not is_command_message(context.clean_content)
            and not self._is_ai_chat_enabled(context)
        ):
            # 回放开启时群全量消息仍可能进入消息记录，但 AI 未开启的群不写感觉记忆。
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
        if self._is_dsh_backend() or self.ai_sensory_memory is None:
            return
        if not self._should_collect_ai_memory(context):
            return

        event_summary = build_command_event_summary(context, actions)
        if not event_summary:
            return

        try:
            self.ai_sensory_memory.append_event(context, event_summary, identity=identity)
        except Exception as error:
            _log.warning("AI 命令事件记忆写入失败：%s", error)

    def _should_collect_ai_memory(self, context: MessageContext) -> bool:
        """AI 域开关关闭时不采集 AI 记忆；维护工具仍可读取已有数据。"""
        if self._is_dsh_backend():
            return False
        if not self.ai_config.memory_collect_only_when_chat_enabled:
            return True
        return self._is_ai_chat_enabled(context)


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


def _is_group_full_message(context: MessageContext) -> bool:
    return (
        context.is_group_chat()
        and context.event_type == "group_message_create"
        and not context.is_at
    )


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
