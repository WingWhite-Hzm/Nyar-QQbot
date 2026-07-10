import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nyar_bot.ai.memory import (
    SHORT_TERM_SUMMARY_ROLE,
    SensoryMemoryStore,
    ShortTermMemoryStore,
    render_memory_records,
)
from nyar_bot.storage.json_store import JsonStore


DEFAULT_MAINTENANCE_STATE_PATH = "data/ai_memory/maintenance_state.json"
DEFAULT_MAINTENANCE_INTERVAL_SECONDS = 120.0
DEFAULT_MAINTENANCE_IDLE_SECONDS = 60.0
DEFAULT_MAINTENANCE_BATCH_ENTRIES = 30
DEFAULT_MAINTENANCE_MIN_ENTRIES = 3
PROCESSED_KEY_LIMIT = 800

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MemoryMaintenanceResult:
    """一次后台记忆整理的结果，用于测试和日志。"""

    processed_count: int
    summary_written: bool


class MemoryMaintenanceStateStore:
    """记录感觉记忆整理进度，避免后台任务重复压缩同一批消息。"""

    def __init__(self, file_path: str | Path = DEFAULT_MAINTENANCE_STATE_PATH):
        self.store = JsonStore(file_path)

    def load_processed_keys(self) -> set[str]:
        data = self.store.load()
        keys = data.get("processed_keys", [])
        if not isinstance(keys, list):
            return set()
        return {str(key) for key in keys if str(key).strip()}

    def save_processed_keys(
        self,
        processed_keys: set[str],
        *,
        processed_count: int,
    ) -> None:
        ordered_keys = sorted(processed_keys)[-PROCESSED_KEY_LIMIT:]
        self.store.save(
            {
                "processed_keys": ordered_keys,
                "last_run_at": _now_text(),
                "last_processed_count": processed_count,
            }
        )


class MemoryMaintenanceService:
    """空闲时整理感觉记忆；第一版只做本地摘要，不额外调用模型。"""

    def __init__(
        self,
        *,
        sensory_store: SensoryMemoryStore,
        short_term_store: ShortTermMemoryStore,
        state_store: MemoryMaintenanceStateStore | None = None,
        interval_seconds: float = DEFAULT_MAINTENANCE_INTERVAL_SECONDS,
        idle_seconds: float = DEFAULT_MAINTENANCE_IDLE_SECONDS,
        batch_entries: int = DEFAULT_MAINTENANCE_BATCH_ENTRIES,
        min_entries: int = DEFAULT_MAINTENANCE_MIN_ENTRIES,
        summary_max_chars: int = 1200,
    ):
        if interval_seconds <= 0:
            raise ValueError("后台记忆整理间隔必须大于 0")
        if idle_seconds < 0:
            raise ValueError("后台记忆整理空闲时间不能为负数")
        if batch_entries <= 0:
            raise ValueError("后台记忆整理批量条数必须大于 0")
        if min_entries <= 0:
            raise ValueError("后台记忆整理最小条数必须大于 0")
        if summary_max_chars <= 0:
            raise ValueError("后台记忆整理摘要上限必须大于 0")

        self.sensory_store = sensory_store
        self.short_term_store = short_term_store
        self.state_store = state_store or MemoryMaintenanceStateStore()
        self.interval_seconds = interval_seconds
        self.idle_seconds = idle_seconds
        self.batch_entries = batch_entries
        self.min_entries = min_entries
        self.summary_max_chars = summary_max_chars
        self._last_activity_at = time.monotonic()
        self._run_lock = asyncio.Lock()

    def mark_activity(self) -> None:
        """收到消息或触发 AI 时更新活动时间，避免后台任务抢占前台响应。"""
        self._last_activity_at = time.monotonic()

    def is_idle(self) -> bool:
        return time.monotonic() - self._last_activity_at >= self.idle_seconds

    async def run_forever(self) -> None:
        while True:
            await asyncio.sleep(self.interval_seconds)
            try:
                result = await self.run_once_if_idle()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                _log.warning("AI 后台记忆整理失败：%s", error)
                continue

            if result.summary_written:
                _log.info("AI 后台记忆整理完成：%s 条感觉记忆", result.processed_count)

    async def run_once_if_idle(self) -> MemoryMaintenanceResult:
        if not self.is_idle():
            return MemoryMaintenanceResult(0, False)

        async with self._run_lock:
            if not self.is_idle():
                return MemoryMaintenanceResult(0, False)
            return await asyncio.to_thread(self.run_once)

    def run_once(self) -> MemoryMaintenanceResult:
        """同步执行一次整理，方便测试；后台任务会通过 to_thread 调用它。"""
        processed_keys = self.state_store.load_processed_keys()
        records = self.sensory_store.recent()
        unprocessed_records = [
            record
            for record in records
            if _record_key(record) not in processed_keys
        ]
        if len(unprocessed_records) < self.min_entries:
            return MemoryMaintenanceResult(0, False)

        batch = unprocessed_records[: self.batch_entries]
        summary_record = self._build_summary_record(batch)
        if not summary_record["content"].strip():
            return MemoryMaintenanceResult(0, False)

        self.short_term_store.append(summary_record)
        processed_keys.update(_record_key(record) for record in batch)
        self.state_store.save_processed_keys(
            processed_keys,
            processed_count=len(batch),
        )
        return MemoryMaintenanceResult(len(batch), True)

    def _build_summary_record(self, records: list[dict[str, str]]) -> dict[str, str]:
        rendered_memory = render_memory_records(
            records,
            max_chars=self.summary_max_chars,
        )
        summary_content = "后台整理的感觉记忆摘要：\n" + rendered_memory
        latest_record = records[-1]
        return {
            "role": SHORT_TERM_SUMMARY_ROLE,
            "content": summary_content,
            "chat_type": latest_record.get("chat_type", ""),
            "chat_id": latest_record.get("chat_id", ""),
            "user_id": "",
            "user_ref": "",
            "display_name": "",
            "display_name_source": "maintenance",
            "chat_ref": latest_record.get("chat_ref", ""),
            "chat_label": latest_record.get("chat_label", ""),
            "message_id": f"sensory-maintenance:{_stable_hash(summary_content)}",
            "timestamp": latest_record.get("timestamp", "") or _now_text(),
        }


def _record_key(record: dict[str, Any]) -> str:
    timestamp = str(record.get("timestamp", "")).strip()
    message_id = str(record.get("message_id", "")).strip()
    role = str(record.get("role", "")).strip()
    content_hash = _stable_hash(str(record.get("content", "")))
    return f"{timestamp}|{message_id}|{role}|{content_hash}"


def _stable_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def _now_text() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")
