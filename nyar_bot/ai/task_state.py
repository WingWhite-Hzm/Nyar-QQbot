import time
import uuid
from dataclasses import dataclass
from threading import RLock

from nyar_bot.core.context import MessageContext
from nyar_bot.core.reply_templates import ReplyTemplates


class AiTaskBusyError(Exception):
    """当前已有 AI 请求在运行；命令层负责把状态转换成聊天回复。"""

    def __init__(self, status: "AiTaskStatus"):
        super().__init__("AI 任务正在运行")
        self.status = status


@dataclass(frozen=True, slots=True)
class AiTaskStatus:
    """记录当前 AI 请求的最小安全状态，不保存用户原始提问以避免跨聊天泄漏。"""

    task_id: str
    chat_type: str
    event_type: str
    message_id: str
    started_at: float
    timeout_seconds: float

    def elapsed_seconds(self, now: float | None = None) -> int:
        current_time = time.monotonic() if now is None else now
        return max(0, int(current_time - self.started_at))

    def timeout_remaining_seconds(self, now: float | None = None) -> int:
        remaining = self.timeout_seconds - self.elapsed_seconds(now)
        return max(0, int(remaining))

    def is_timeout_reached(self, now: float | None = None) -> bool:
        return self.elapsed_seconds(now) >= self.timeout_seconds

    def busy_reply(
        self,
        now: float | None = None,
        reply_templates: ReplyTemplates | None = None,
    ) -> str:
        templates = reply_templates or ReplyTemplates()
        return templates.render(
            "ai.busy",
            elapsed_seconds=self.elapsed_seconds(now),
            timeout_seconds=self.timeout_seconds,
        )


@dataclass(frozen=True, slots=True)
class AiTaskTicket:
    """begin 返回的轻量凭据，finish 时用它避免误清理别的任务。"""

    task_id: str


class AiTaskManager:
    """维护 AI 前台任务状态；当前策略是单任务运行，不做隐式排队。"""

    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self._lock = RLock()
        self._current_status: AiTaskStatus | None = None

    def current_status(self) -> AiTaskStatus | None:
        with self._lock:
            return self._current_status

    def begin(
        self,
        context: MessageContext,
        *,
        timeout_seconds: float,
    ) -> AiTaskTicket:
        """尝试登记新任务；已有任务时直接抛出忙碌状态。"""
        with self._lock:
            if self._current_status is not None:
                raise AiTaskBusyError(self._current_status)

            task_id = uuid.uuid4().hex
            self._current_status = AiTaskStatus(
                task_id=task_id,
                chat_type=context.chat_type,
                event_type=context.event_type,
                message_id=context.message_id,
                started_at=self._clock(),
                timeout_seconds=timeout_seconds,
            )
            return AiTaskTicket(task_id=task_id)

    def finish(self, ticket: AiTaskTicket) -> None:
        """只清理自己登记的任务，防止异步竞争时误清空新任务。"""
        with self._lock:
            if self._current_status is None:
                return
            if self._current_status.task_id == ticket.task_id:
                self._current_status = None
