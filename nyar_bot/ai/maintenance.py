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
    memory_scope_keys_from_record,
    primary_memory_scope_key_from_record,
    render_memory_records,
)
from nyar_bot.ai.long_term_memory import (
    LongTermMemoryCompactionResult,
    LongTermMemoryCompactor,
    LongTermMemoryCandidateReviewer,
    LongTermMemoryReviewResult,
)
from nyar_bot.ai.memory_extraction import (
    ModelMemoryExtractionError,
    ModelMemoryExtractionResult,
)
from nyar_bot.ai.memory_admission import (
    MEMORY_ADMISSION_ADD,
    MEMORY_ADMISSION_FORGET_REQUEST,
    classify_memory_admission,
    infer_memory_polarity,
)
from nyar_bot.ai.memory_rag import (
    LongTermMemoryIndexSyncService,
    LongTermMemorySyncResult,
)
from nyar_bot.ai.memory_repository import (
    JsonMaintenanceStateRepository,
    LongTermMemoryCandidate,
    LongTermMemoryCandidateRepository,
    MaintenanceStateRepository,
    MemoryRepositoryError,
)


DEFAULT_MAINTENANCE_STATE_PATH = "data/ai_memory/maintenance_state.json"
DEFAULT_MAINTENANCE_STATE_KEY = "memory_maintenance"
DEFAULT_MAINTENANCE_INTERVAL_SECONDS = 120.0
DEFAULT_MAINTENANCE_IDLE_SECONDS = 60.0
DEFAULT_MAINTENANCE_BATCH_ENTRIES = 30
DEFAULT_MAINTENANCE_MIN_ENTRIES = 3
PROCESSED_KEY_LIMIT = 800
LONG_TERM_SIGNAL_WORDS = (
    "记住",
    "以后",
    "长期",
    "偏好",
    "喜欢",
    "讨厌",
    "设定",
    "约定",
    "决定",
)
LONG_TERM_GROUP_WORDS = ("本群", "这个群", "群设定", "团设定", "公共设定")
LONG_TERM_PRIVATE_WORDS = ("我", "我的", "本人", "偏好", "喜欢", "讨厌")

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MemoryMaintenanceResult:
    """一次后台记忆整理的结果，用于测试和日志。"""

    processed_count: int
    summary_written: bool
    candidate_count: int = 0
    reviewed_candidate_count: int = 0
    accepted_candidate_count: int = 0
    duplicate_candidate_count: int = 0
    rejected_candidate_count: int = 0
    needs_review_candidate_count: int = 0
    model_extraction_used: bool = False
    model_candidate_count: int = 0
    compacted_scope_count: int = 0
    removed_duplicate_memory_count: int = 0
    summarized_memory_count: int = 0
    indexed_long_term_memory_count: int = 0
    failed_long_term_memory_count: int = 0


class MemoryMaintenanceStateStore:
    """记录感觉记忆整理进度，避免后台任务重复压缩同一批消息。"""

    def __init__(
        self,
        file_path: str | Path = DEFAULT_MAINTENANCE_STATE_PATH,
        *,
        repository: MaintenanceStateRepository | None = None,
        state_key: str = DEFAULT_MAINTENANCE_STATE_KEY,
    ):
        self.repository = repository or JsonMaintenanceStateRepository(file_path)
        self.state_key = state_key

    def load_processed_keys(self) -> set[str]:
        data = self.repository.load_state(self.state_key)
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
        self.repository.save_state(
            self.state_key,
            {
                "processed_keys": ordered_keys,
                "last_run_at": _now_text(),
                "last_processed_count": processed_count,
            }
        )


class MemoryMaintenanceService:
    """空闲时整理感觉记忆；可选调用模型生成摘要和候选，默认本地兜底。"""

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
        candidate_repository: LongTermMemoryCandidateRepository | None = None,
        candidate_reviewer: LongTermMemoryCandidateReviewer | None = None,
        memory_extractor: Any = None,
        long_term_compactor: LongTermMemoryCompactor | None = None,
        long_term_index_syncer: LongTermMemoryIndexSyncService | None = None,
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
        self.candidate_repository = candidate_repository
        self.candidate_reviewer = candidate_reviewer
        self.memory_extractor = memory_extractor
        self.long_term_compactor = long_term_compactor
        self.long_term_index_syncer = long_term_index_syncer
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
            return self._result_with_index_sync()

        batch = self._next_scoped_batch(unprocessed_records)
        if len(batch) < self.min_entries:
            return self._result_with_index_sync()
        model_result = self._extract_model_memory(batch)
        summary_record = self._build_summary_record(
            batch,
            model_summary=model_result.summary,
        )
        if not summary_record["content"].strip():
            return self._result_with_index_sync()

        self.short_term_store.append(summary_record)
        candidates = _merge_long_term_candidates(
            [*model_result.candidates],
            self._build_long_term_candidates(batch),
        )
        candidate_count = self._append_long_term_candidates(candidates)
        review_result = self._review_long_term_candidates()
        compaction_result = self._compact_long_term_memory(batch, candidates)
        index_sync_result = self._sync_long_term_memory_index()
        processed_keys.update(_record_key(record) for record in batch)
        self.state_store.save_processed_keys(
            processed_keys,
            processed_count=len(batch),
        )
        return MemoryMaintenanceResult(
            len(batch),
            True,
            candidate_count,
            reviewed_candidate_count=review_result.scanned_count,
            accepted_candidate_count=review_result.accepted_count,
            duplicate_candidate_count=review_result.duplicate_count,
            rejected_candidate_count=review_result.rejected_count,
            needs_review_candidate_count=review_result.needs_review_count,
            model_extraction_used=bool(model_result.summary or model_result.candidates),
            model_candidate_count=len(model_result.candidates),
            compacted_scope_count=compaction_result.compacted_scope_count,
            removed_duplicate_memory_count=compaction_result.removed_duplicate_count,
            summarized_memory_count=compaction_result.summarized_entry_count,
            indexed_long_term_memory_count=index_sync_result.indexed_count,
            failed_long_term_memory_count=index_sync_result.failed_count,
        )

    def _result_with_index_sync(self) -> MemoryMaintenanceResult:
        result = self._sync_long_term_memory_index()
        return MemoryMaintenanceResult(
            0,
            False,
            indexed_long_term_memory_count=result.indexed_count,
            failed_long_term_memory_count=result.failed_count,
        )

    def _sync_long_term_memory_index(self) -> LongTermMemorySyncResult:
        if self.long_term_index_syncer is None:
            return LongTermMemorySyncResult(0, 0, 0, 0, 0)
        try:
            result = self.long_term_index_syncer.sync()
        except Exception as error:
            _log.warning("AI 正式长时记忆索引同步异常：%s", error)
            return LongTermMemorySyncResult(0, 0, 0, 0, 1, str(error))
        if result.error:
            _log.warning("AI 正式长时记忆索引同步失败：%s", result.error)
        return result

    def _next_scoped_batch(self, records: list[dict[str, str]]) -> list[dict[str, str]]:
        scoped_records: dict[str, list[dict[str, str]]] = {}
        scope_order: list[str] = []
        for record in records:
            scope_key = primary_memory_scope_key_from_record(record)
            if not scope_key:
                continue
            if scope_key not in scoped_records:
                scoped_records[scope_key] = []
                scope_order.append(scope_key)
            scoped_records[scope_key].append(record)

        for scope_key in scope_order:
            records_in_scope = scoped_records[scope_key]
            if len(records_in_scope) >= self.min_entries:
                return records_in_scope[: self.batch_entries]
        return []

    def _build_summary_record(
        self,
        records: list[dict[str, str]],
        *,
        model_summary: str = "",
    ) -> dict[str, str]:
        if model_summary.strip():
            summary_content = "模型辅助整理的感觉记忆摘要：\n" + model_summary.strip()
        else:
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
            "scope_key": latest_record.get("scope_key", ""),
            "scope_keys": latest_record.get("scope_keys", []),
            "message_id": f"sensory-maintenance:{_stable_hash(summary_content)}",
            "timestamp": latest_record.get("timestamp", "") or _now_text(),
        }

    def _extract_model_memory(
        self,
        records: list[dict[str, str]],
    ) -> ModelMemoryExtractionResult:
        if self.memory_extractor is None:
            return ModelMemoryExtractionResult()
        try:
            return self.memory_extractor.extract(records)
        except ModelMemoryExtractionError as error:
            _log.warning("AI 模型辅助记忆整理失败：%s", error)
            return ModelMemoryExtractionResult()
        except Exception as error:
            _log.warning("AI 模型辅助记忆整理异常：%s", error)
            return ModelMemoryExtractionResult()

    def _build_long_term_candidates(
        self,
        records: list[dict[str, str]],
    ) -> list[LongTermMemoryCandidate]:
        """从感觉记忆中提取长时记忆候选；候选不会直接写入正式长时记忆。"""
        candidates: list[LongTermMemoryCandidate] = []
        seen_candidates: set[tuple[str, str]] = set()
        for record in records:
            content = str(record.get("content", "")).strip()
            if not _is_user_memory_text(record, content):
                continue
            admission = classify_memory_admission(content)
            if admission.action == "ignore":
                continue
            if (
                admission.action == MEMORY_ADMISSION_ADD
                and not _has_long_term_signal(content)
            ):
                continue
            scope_key = _candidate_scope_key(record, content)
            if not scope_key:
                continue
            candidate_content = _clean_candidate_content(content)
            unique_key = (scope_key, candidate_content)
            if unique_key in seen_candidates:
                continue
            seen_candidates.add(unique_key)
            category = (
                MEMORY_ADMISSION_FORGET_REQUEST
                if admission.action == MEMORY_ADMISSION_FORGET_REQUEST
                else _candidate_category(record, content, scope_key)
            )
            candidates.append(
                LongTermMemoryCandidate(
                    scope_key=scope_key,
                    content=candidate_content,
                    action=admission.action,
                    category=category,
                    tags=tuple(_candidate_tags(content, category)),
                    visibility=_candidate_visibility(scope_key),
                    importance=_candidate_importance(content),
                    polarity=(
                        "neutral"
                        if admission.action == MEMORY_ADMISSION_FORGET_REQUEST
                        else infer_memory_polarity(content)
                    ),
                    source_type="sensory_memory",
                    source_key=_record_key(record),
                    source_scope_key=primary_memory_scope_key_from_record(record),
                )
            )
        return candidates

    def _append_long_term_candidates(
        self,
        candidates: list[LongTermMemoryCandidate],
    ) -> int:
        if self.candidate_repository is None or not candidates:
            return 0
        try:
            return self.candidate_repository.append_candidates(candidates)
        except MemoryRepositoryError as error:
            _log.warning("AI 长时记忆候选写入失败：%s", error)
            return 0

    def _review_long_term_candidates(self) -> LongTermMemoryReviewResult:
        if self.candidate_reviewer is None:
            return LongTermMemoryReviewResult()
        try:
            return self.candidate_reviewer.run_once()
        except MemoryRepositoryError as error:
            _log.warning("AI 长时记忆候选审核失败：%s", error)
            return LongTermMemoryReviewResult()

    def _compact_long_term_memory(
        self,
        records: list[dict[str, str]],
        candidates: list[LongTermMemoryCandidate],
    ) -> LongTermMemoryCompactionResult:
        if self.long_term_compactor is None:
            return LongTermMemoryCompactionResult()
        scope_keys = _compaction_scope_keys(records, candidates)
        if not scope_keys:
            return LongTermMemoryCompactionResult()
        try:
            return self.long_term_compactor.run_once(scope_keys=scope_keys)
        except MemoryRepositoryError as error:
            _log.warning("AI 长时记忆压缩失败：%s", error)
            return LongTermMemoryCompactionResult()
        except Exception as error:
            _log.warning("AI 长时记忆压缩异常：%s", error)
            return LongTermMemoryCompactionResult()


def _record_key(record: dict[str, Any]) -> str:
    timestamp = str(record.get("timestamp", "")).strip()
    message_id = str(record.get("message_id", "")).strip()
    role = str(record.get("role", "")).strip()
    content_hash = _stable_hash(str(record.get("content", "")))
    return f"{timestamp}|{message_id}|{role}|{content_hash}"


def _looks_like_long_term_candidate(record: dict[str, Any], content: str) -> bool:
    if not _is_user_memory_text(record, content):
        return False
    admission = classify_memory_admission(content)
    if admission.action == "ignore":
        return False
    return admission.action != MEMORY_ADMISSION_ADD or _has_long_term_signal(content)


def _is_user_memory_text(record: dict[str, Any], content: str) -> bool:
    if str(record.get("role", "")).strip() != "user":
        return False
    if not content or content.startswith((".", "/")):
        return False
    return True


def _has_long_term_signal(content: str) -> bool:
    return any(word in content for word in LONG_TERM_SIGNAL_WORDS)


def _candidate_scope_key(record: dict[str, Any], content: str) -> str:
    scope_keys = memory_scope_keys_from_record(record)
    if any(word in content for word in LONG_TERM_GROUP_WORDS):
        group_scope = _first_scope_with_prefix(scope_keys, "group:")
        if group_scope:
            return group_scope
    if any(word in content for word in LONG_TERM_PRIVATE_WORDS):
        private_scope = _first_scope_with_prefix(scope_keys, "private:user:")
        if private_scope:
            return private_scope
        group_user_scope = _first_scope_with_prefix(scope_keys, "group_user:")
        if group_user_scope:
            return group_user_scope
    return primary_memory_scope_key_from_record(record)


def _candidate_category(
    record: dict[str, Any],
    content: str,
    scope_key: str,
) -> str:
    if "偏好" in content or "喜欢" in content or "讨厌" in content:
        return "user_preference" if "user" in scope_key else "group_preference"
    if "设定" in content or "约定" in content or "决定" in content:
        return "group_setting" if str(record.get("chat_type", "")) == "group" else "private_note"
    return "long_term_note"


def _candidate_tags(content: str, category: str) -> list[str]:
    tags = [category]
    for word in LONG_TERM_SIGNAL_WORDS:
        if word in content:
            tags.append(word)
    return _unique_texts(tags)


def _candidate_visibility(scope_key: str) -> str:
    if scope_key.startswith("private:user:"):
        return "private_only"
    return "local"


def _candidate_importance(content: str) -> float:
    importance = 1.0
    if "重要" in content or "必须" in content or "长期" in content:
        importance += 0.5
    if "记住" in content or "决定" in content or "以后" in content:
        importance += 0.3
    return importance


def _merge_long_term_candidates(
    *candidate_groups: list[LongTermMemoryCandidate],
) -> list[LongTermMemoryCandidate]:
    merged_candidates: list[LongTermMemoryCandidate] = []
    seen_keys: set[tuple[str, str]] = set()
    for candidates in candidate_groups:
        for candidate in candidates:
            unique_key = (candidate.scope_key, candidate.content)
            if unique_key in seen_keys:
                continue
            seen_keys.add(unique_key)
            merged_candidates.append(candidate)
    return merged_candidates


def _compaction_scope_keys(
    records: list[dict[str, Any]],
    candidates: list[LongTermMemoryCandidate],
) -> tuple[str, ...]:
    scope_keys: list[str] = []
    for record in records:
        scope_key = primary_memory_scope_key_from_record(record)
        if scope_key:
            scope_keys.append(scope_key)
    scope_keys.extend(candidate.scope_key for candidate in candidates)
    return tuple(_unique_texts(scope_keys))


def _clean_candidate_content(content: str) -> str:
    return content.strip()


def _first_scope_with_prefix(scope_keys: tuple[str, ...], prefix: str) -> str:
    for scope_key in scope_keys:
        if scope_key.startswith(prefix):
            return scope_key
    return ""


def _unique_texts(values: list[str]) -> list[str]:
    unique_values: list[str] = []
    seen_values: set[str] = set()
    for value in values:
        normalized_value = str(value).strip()
        if not normalized_value or normalized_value in seen_values:
            continue
        unique_values.append(normalized_value)
        seen_values.add(normalized_value)
    return unique_values


def _stable_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def _now_text() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")
