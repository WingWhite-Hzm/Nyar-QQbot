"""Bot 侧逐域调度；关键词与周期检查共享同一个批次领取入口。"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from nyar_bot.ai.chat_state import chat_domain_key, is_command_message
from nyar_bot.ai.dsh_gateway_client import DshGatewayError, DshGatewayTimeoutError, DshGatewayUnavailableError
from nyar_bot.ai.reply_window import ReplyWindowStore, TERMINAL_STATES, WindowBatch
from nyar_bot.ai.decision_window import DecisionWindowStore
from nyar_bot.ai.decision_dispatch import drain_decision
from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.reply_templates import ReplyTemplates


_log = logging.getLogger(__name__)
STORAGE_RETRY_SECONDS = 5.0


@dataclass(frozen=True)
class _Settlement:
    batch: WindowBatch
    action: Action | None
    outcome: str
    reason: str


class WindowReplyService:
    def __init__(self, *, config, state_store, gateway, outbox, send_actions,
                 record_delivery, error_action, display_name, reply_templates=None,
                 clock: Callable[[], float] = time.time):
        self.config = config
        self.state_store = state_store
        self.gateway = gateway
        self.outbox = outbox
        self.send_actions = send_actions
        self.record_delivery = record_delivery
        self.error_action = error_action
        self.display_name = display_name
        self.reply_templates = reply_templates or ReplyTemplates()
        self.clock = clock
        self.store = DecisionWindowStore(config.window_reply_store_path)
        self._tasks: dict[str, asyncio.Task] = {}
        self._actions: dict[str, WindowBatch] = {}
        self._delivery_results: dict[str, tuple[str, str | None, str | None]] = {}
        self._epochs: dict[str, int] = {}
        self._batch_epochs: dict[str, int] = {}
        self._paused: set[str] = set()
        self._settlements: dict[str, _Settlement] = {}
        self._pending_cancellations: set[str] = set()
        self._reply_times: dict[str, tuple[MessageContext, float]] = {}
        self._last_reply_at: dict[str, float] = {}
        self._retry_at: dict[str, float] = {}
        self._ticker: asyncio.Task | None = None
        self._recovered = False
        self._closed = False
        self.api = None

    @property
    def interval(self) -> float:
        return self.config.window_reply_interval_seconds

    def applies(self, context: MessageContext) -> bool:
        return chat_domain_key(context) in self.config.window_reply_scope_keys

    def decisions_apply(self, context: MessageContext) -> bool:
        return (self.config.context_decision_enabled
                and chat_domain_key(context) in self.config.context_decision_scope_keys)

    def start(self, api) -> None:
        self.api = api
        if not self._recovered:
            self.store.recover(self._delivery_outcome, now=self.clock())
            self._recovered = True
        for scope in self.config.window_reply_scope_keys:
            group = scope.startswith("group:")
            target = scope[6:] if group else scope[13:]
            context = MessageContext(
                chat_type="group" if group else "private", event_type="window_timer",
                chat_id=target, group_id=target if group else "",
                private_id="" if group else target, user_id="" if group else target,
                content="", clean_content="", message_id="",
            )
            self.store.touch_domain(context, now=self.clock(), interval=self.interval)
        if self._ticker is None or self._ticker.done():
            self._ticker = asyncio.create_task(self._run_timer())

    async def close(self) -> None:
        self._closed = True
        tasks = [*self._tasks.values()]
        if self._ticker is not None:
            tasks.append(self._ticker)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def offer(self, api, context: MessageContext) -> bool:
        if self._closed or not self.applies(context) or context.is_from_bot:
            return False
        if not context.clean_content.strip() or is_command_message(context.clean_content):
            return False
        try:
            state = self.state_store.snapshot(context)
        except Exception as error:
            _log.error("event=window_state_unavailable error_type=%s", type(error).__name__)
            return True
        if not state.enabled:
            return False
        self.api = api
        urgent = context.is_at or any(
            keyword in context.clean_content for keyword in self.config.trigger_keywords if keyword
        )
        try:
            scope = chat_domain_key(context)
            if scope in self._pending_cancellations:
                raise RuntimeError("window cancellation has not been persisted")
            admitted = self.store.enqueue(
                context, display_name=self.display_name(context), revision=state.revision,
                urgent=urgent, now=self.clock(), interval=self.interval,
                lifetime=self.config.timeout_seconds,
            )
        except ValueError:
            # 超长单条消息显式拒绝；多条正常消息则由 claim 自动分批。
            await self.send_actions(api, context, [Action.reply_text(
                self.reply_templates.render("ai.window.invalid_message")
            )])
            return True
        except Exception as error:
            _log.error("event=window_enqueue_failed error_type=%s", type(error).__name__)
            await self.send_actions(api, context, [self.error_action(
                DshGatewayUnavailableError("message window storage unavailable")
            )])
            return True
        if admitted and urgent:
            self._spawn(chat_domain_key(context), context, force=True)
        return True

    def note_reply(self, context: MessageContext, *, now: float | None = None) -> None:
        if self.applies(context):
            scope = chat_domain_key(context)
            replied_at = self.clock() if now is None else now
            replied_at = max(replied_at, self._last_reply_at.get(scope, replied_at))
            self._last_reply_at[scope] = replied_at
            self._reply_times[scope] = (context, replied_at)
            try:
                self.store.touch_domain(context, now=replied_at, interval=self.interval, reset=True)
                del self._reply_times[scope]
            except Exception as error:
                self._defer(scope, error)

    def cancel_scope(self, context: MessageContext) -> None:
        scope = chat_domain_key(context)
        self._epochs[scope] = self._epochs.get(scope, 0) + 1
        task = self._tasks.get(scope)
        if task is not None:
            task.cancel()
        self._pending_cancellations.add(scope)
        try:
            self.store.cancel_cycles(scope, now=self.clock())
            self.store.cancel_pending(scope)
            self._pending_cancellations.discard(scope)
            self.store.refresh(scope, now=self.clock(), interval=self.interval)
        except Exception as error:
            self._defer(scope, error)
            raise

    def can_send(self, action: Action) -> bool:
        batch = self._actions.get(action.delivery_action_id)
        if batch is None:
            return True
        state = self.state_store.snapshot(batch.context)
        return (state.enabled and state.revision == batch.revision and self.applies(batch.context)
                and self._batch_epochs.get(batch.batch_id) == self._epochs.get(batch.scope_key, 0))

    def note_delivery(self, action: Action, *, status: str, error_code: str | None,
                      error_message: str | None) -> None:
        # QQ API 的实际结果先留在内存；本地 outbox 短暂写失败时仍可按原回执补偿。
        if action.delivery_action_id in self._actions:
            self._delivery_results[action.delivery_action_id] = (status, error_code, error_message)

    def note_sent(self, context: MessageContext, action: Action) -> None:
        if not action.delivery_action_id or not self.applies(context):
            return
        batch = self._actions.get(action.delivery_action_id)
        revision = batch.revision if batch else self.state_store.snapshot(context).revision
        try:
            self.store.record_sent(bot_id=self.config.dsh_bot_id, scope=chat_domain_key(context), revision=revision,
                action_id=action.delivery_action_id, text=action.content, now=self.clock())
        except Exception as error:
            self._defer(chat_domain_key(context), error)

    def pause_scope(self, context: MessageContext) -> None:
        self._paused.add(chat_domain_key(context))

    def resume_scope(self, context: MessageContext) -> None:
        scope = chat_domain_key(context)
        self._paused.discard(scope)
        self.note_reply(context)
        self._schedule_urgent(scope, context)

    async def tick(self) -> None:
        if self._closed or self.api is None:
            return
        now = self.clock()
        domains = {scope: (context, due) for scope, context, due in self.store.domains()}
        for scope, (context, replied_at) in self._reply_times.items():
            domains.setdefault(scope, (context, replied_at + self.interval))
        for scope, (context, due) in domains.items():
            if self._retry_at.get(scope, 0) > now:
                continue
            try:
                if scope not in self._tasks and not self._repair(scope):
                    continue
                if due > now and scope not in self._tasks:
                    self._schedule_urgent(scope, context)
                    continue
                state = self.state_store.snapshot(context)
                if not self.applies(context) or not state.enabled:
                    self.cancel_scope(context)
                    continue
                if due <= now:
                    if scope in self._tasks:
                        # 忙碌检查也刷新时间；关键词会在当前生成结束后立即领取。
                        self.store.refresh(scope, now=now, interval=self.interval)
                    else:
                        self._spawn(scope, context, force=False)
            except Exception as error:
                self._defer(scope, error)

    def _defer(self, scope: str, error: Exception) -> None:
        self._retry_at[scope] = self.clock() + STORAGE_RETRY_SECONDS
        _log.error("event=window_storage_retry error_type=%s retry_seconds=%s",
                   type(error).__name__, STORAGE_RETRY_SECONDS)

    def _delivery_outcome(self, action_id: str) -> str:
        status = self.outbox.delivery_status(action_id)
        if status in {None, "pending"}:
            status, error_code, error_message = self._delivery_results.get(action_id, (
                "uncertain" if status == "pending" else "failed", "window_interrupted",
                "Window delivery did not finish normally",
            ))
            self.outbox.mark_receipt(
                action_id, status=status, error_code=error_code, error_message=error_message,
            )
        return status if status in TERMINAL_STATES else "uncertain"

    def _repair(self, scope: str) -> bool:
        """只补偿状态落盘，绝不重新生成或发送已经领取的批次。"""
        if self._retry_at.get(scope, 0) > self.clock():
            return False
        try:
            if scope in self._pending_cancellations:
                self.store.cancel_pending(scope)
                self._pending_cancellations.remove(scope)
            settlement = self._settlements.get(scope)
            if settlement is not None:
                outcome = (self._delivery_outcome(settlement.action.delivery_action_id)
                           if settlement.action else settlement.outcome)
                self.store.finish(settlement.batch.batch_id, outcome, now=self.clock(),
                                  reason=settlement.reason)
                self.store.refresh(scope, now=self.clock(), interval=self.interval)
                del self._settlements[scope]
                if settlement.action is not None:
                    self._delivery_results.pop(settlement.action.delivery_action_id, None)
                _log.info("event=window_batch_finished batch_id=%s status=%s count=%s next_check=%s",
                          settlement.batch.batch_id, outcome, len(settlement.batch.messages),
                          self.clock() + self.interval)
            if scope in self._reply_times:
                context, replied_at = self._reply_times[scope]
                self.store.touch_domain(context, now=replied_at, interval=self.interval, reset=True)
                del self._reply_times[scope]
            self._retry_at.pop(scope, None)
            return True
        except Exception as error:
            self._defer(scope, error)
            return False

    def _schedule_urgent(self, scope: str, context: MessageContext) -> None:
        if self._closed or scope in self._tasks or scope in self._paused or not self._repair(scope):
            return
        try:
            if self.store.has_urgent(scope):
                self._spawn(scope, context, force=True)
        except Exception as error:
            self._defer(scope, error)

    async def _run_timer(self) -> None:
        while not self._closed:
            try:
                await self.tick()
            except Exception as error:
                _log.error("event=window_check_failed error_type=%s", type(error).__name__)
            await asyncio.sleep(min(1.0, self.interval))

    def _spawn(self, scope: str, context: MessageContext, *, force: bool) -> None:
        # create_task 前同步占据域槽位，避免关键词和定时器同时领取。
        if scope in self._tasks or self._closed or scope in self._paused or not self._repair(scope):
            return
        task = asyncio.create_task(self._drain(scope, context, force=force))
        self._tasks[scope] = task
        task.add_done_callback(lambda done: self._done(scope, context, done))

    def _done(self, scope: str, context: MessageContext, task: asyncio.Task) -> None:
        if self._tasks.get(scope) is task:
            del self._tasks[scope]
        if not task.cancelled() and task.exception() is not None:
            self._defer(scope, task.exception())
            return
        # 取消旧请求期间仍可能收到新的关键词；旧批次不会吞掉它们。
        if task.cancelled() or task.result():
            self._schedule_urgent(scope, context)

    async def _drain(self, scope: str, context: MessageContext, *, force: bool) -> bool:
        cycle = self.store.active_cycle(scope)
        if cycle is not None or (self.decisions_apply(context) and not force and not self.store.has_urgent(scope)):
            return await drain_decision(self, scope, context, cycle)
        # 当前槽位尚未领取新批次；库内 running 只能是上次异常遗留。
        self.store.recover(self._delivery_outcome, now=self.clock(), scope=scope)
        state = self.state_store.snapshot(context)
        if not state.enabled:
            self.store.cancel_pending(scope)
            return False
        batch = self.store.claim(scope, revision=state.revision, now=self.clock(),
                                 interval=self.interval, force=force)
        _log.info("event=window_checked scope_kind=%s count=%s trigger=%s next_check=%s",
                  context.chat_type, len(batch.messages) if batch else 0,
                  "keyword" if force else "timer", self.clock() + self.interval)
        if batch is None:
            return False
        epoch = self._epochs.get(scope, 0)
        self._batch_epochs[batch.batch_id] = epoch
        action = None
        outcome, reason = "failed", "generation_failed"
        try:
            reply = await self.gateway.generate_window_reply(batch)
            action = Action.reply_text(reply.text, delivery_action_id=reply.action_id,
                                       expires_at=reply.expires_at)
            self.store.bind_action(batch.batch_id, reply.action_id)
            self._actions[reply.action_id] = batch
            if not self.can_send(action):
                await self.record_delivery(action, status="failed", error_code="chat_state_changed",
                                           error_message="AI chat state changed before delivery")
                outcome, reason = "cancelled", "chat_state_changed"
            else:
                await self.send_actions(self.api, batch.context, [action])
                outcome = self.outbox.delivery_status(reply.action_id) or "uncertain"
                reason = "delivery_finished"
        except asyncio.CancelledError:
            outcome, reason = "cancelled", "cancelled"
            raise
        except DshGatewayError as error:
            outcome = "expired" if isinstance(error, DshGatewayTimeoutError) else "failed"
            reason = type(error).__name__
            current = self.state_store.snapshot(context)
            if (batch.urgent and current.enabled and current.revision == batch.revision
                    and self._epochs.get(scope, 0) == epoch and self.clock() < batch.deadline_at):
                await self.send_actions(self.api, batch.context, [self.error_action(error)])
        except Exception as error:
            reason = type(error).__name__
            _log.error("event=window_batch_failed batch_id=%s error_type=%s", batch.batch_id, reason)
        finally:
            # 即使落盘失败也释放内存槽位，由带退避的状态补偿阻止同域新领取。
            if action is not None:
                self._actions.pop(action.delivery_action_id, None)
            self._batch_epochs.pop(batch.batch_id, None)
            self._settlements[scope] = _Settlement(batch, action, outcome, reason)
            self._repair(scope)
        return True
