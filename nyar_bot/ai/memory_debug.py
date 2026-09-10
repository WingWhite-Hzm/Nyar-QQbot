import hashlib
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from threading import Lock
from typing import Any

from nyar_bot.ai.long_term_memory import (
    LONG_TERM_CANDIDATE_STATUS_ACCEPTED,
    LONG_TERM_CANDIDATE_STATUS_APPLYING,
    LONG_TERM_CANDIDATE_STATUS_DUPLICATE,
    LONG_TERM_CANDIDATE_STATUS_NEEDS_REVIEW,
    LONG_TERM_CANDIDATE_STATUS_REJECTED,
    LONG_TERM_CANDIDATE_STATUS_RESOLVED,
    LONG_TERM_CANDIDATE_STATUS_RESOLUTION_FAILED,
    LongTermMemoryConflict,
    LongTermMemoryConflictDetector,
    LongTermMemoryCompactionPlan,
    LongTermMemoryCompactor,
    LongTermMemoryCandidateReviewer,
    LongTermMemoryReviewDecision,
    LongTermMemoryReviewResult,
    long_term_entry_from_candidate,
)
from nyar_bot.ai.memory_admission import (
    MEMORY_ADMISSION_ADD,
    MEMORY_ADMISSION_FORGET_REQUEST,
    MEMORY_ADMISSION_SUPERSEDE,
    classify_memory_admission,
)
from nyar_bot.ai.memory_repository import (
    JsonLongTermMemoryCandidateRepository,
    JsonLongTermMemoryRepository,
    JsonRollingMemoryRepository,
    LazySqliteMemoryConnectionFactory,
    LongTermMemoryCandidate,
    LongTermMemoryCandidateRepository,
    LongTermMemoryEntry,
    LongTermMemoryRepository,
    MemoryRecord,
    RollingMemoryRepository,
    SqliteLongTermMemoryCandidateRepository,
    SqliteLongTermMemoryRepository,
    SqliteMemoryConnectionSettings,
    SqliteRollingMemoryRepository,
)
from nyar_bot.ai.memory import memory_scope_keys_from_record
from nyar_bot.config import AiConfig


ROLLING_MEMORY_LAYERS = ("sensory", "short_term")


@dataclass(frozen=True, slots=True)
class RollingMemoryScopeSummary:
    """感觉/短时滚动记忆的作用域概览，供本地维护工具按域导航。"""

    layer: str
    scope_key: str
    record_count: int
    char_count: int
    latest_timestamp: str = ""


@dataclass(frozen=True, slots=True)
class RollingMemoryScopeSnapshot:
    """单个作用域下的滚动记忆记录快照。"""

    layer: str
    scope_key: str
    records: tuple[MemoryRecord, ...]
    total_count: int
    char_count: int


@dataclass(frozen=True, slots=True)
class RollingMemoryClearResult:
    """清空某个作用域滚动记忆后的结果。"""

    layer: str
    scope_key: str
    removed_count: int
    kept_count: int


@dataclass(frozen=True, slots=True)
class LongTermMemoryScopeSummary:
    """本地维护工具展示用的长时记忆作用域概览。"""

    scope_key: str
    entry_count: int
    char_count: int
    categories: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LongTermMemoryScopeSnapshot:
    """单个作用域的正式长时记忆快照。"""

    scope_key: str
    entries: tuple[LongTermMemoryEntry, ...]
    char_count: int


@dataclass(frozen=True, slots=True)
class LongTermMemoryCompactionPreview:
    """长时记忆压缩预览；只读 dry-run，不会写回仓库。"""

    scope_key: str
    changed: bool
    original_count: int
    compacted_count: int
    original_chars: int
    compacted_chars: int
    removed_duplicate_count: int = 0
    summarized_entry_count: int = 0
    compacted_entries: tuple[LongTermMemoryEntry, ...] = ()


@dataclass(frozen=True, slots=True)
class LongTermMemoryCandidateConflictPreview:
    """候选记忆的冲突预览，供本地维护界面展示人工审核原因。"""

    candidate: LongTermMemoryCandidate
    conflicts: tuple[LongTermMemoryConflict, ...]


@dataclass(frozen=True, slots=True)
class LongTermMemoryCandidateStatusSummary:
    """候选池状态统计，供控制台和后续本地网页展示。"""

    status: str
    count: int


@dataclass(frozen=True, slots=True)
class LongTermMemoryCandidateView:
    """带稳定短 ID 的候选视图；CLI 和未来 localhost 都用它定位候选。"""

    index: int
    candidate_id: str
    candidate: LongTermMemoryCandidate


@dataclass(frozen=True, slots=True)
class MemoryMaintenanceOverview:
    """本地维护首页需要的轻量总览。"""

    scopes: tuple[LongTermMemoryScopeSummary, ...]
    candidate_statuses: tuple[LongTermMemoryCandidateStatusSummary, ...]


@dataclass(frozen=True, slots=True)
class MemoryMaintenanceSnapshot:
    """可导出的维护快照；后续 localhost 可直接返回同一结构。"""

    schema_version: int
    generated_at: str
    overview: MemoryMaintenanceOverview
    scopes: tuple[LongTermMemoryScopeSnapshot, ...]
    candidates: tuple[LongTermMemoryCandidateView, ...] = ()


@dataclass(frozen=True, slots=True)
class MemoryMaintenanceRestorePlan:
    """维护快照恢复计划；先预览再写回，避免误覆盖记忆。"""

    schema_version: int
    source_generated_at: str
    scope_count: int
    memory_entry_count: int
    candidate_count: int
    candidate_mode: str
    target_scope_keys: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MemoryMaintenanceRestoreResult:
    """维护快照恢复结果，供 CLI 和未来 localhost 统一展示。"""

    plan: MemoryMaintenanceRestorePlan
    applied: bool
    restored_scope_count: int = 0
    restored_memory_entry_count: int = 0
    restored_candidate_count: int = 0


@dataclass(frozen=True, slots=True)
class LongTermMemoryCandidateMutationResult:
    """一次候选状态修改或手动提升的结果。"""

    candidate: LongTermMemoryCandidate
    old_status: str
    new_status: str
    updated: bool
    promoted: bool = False


@dataclass(frozen=True, slots=True)
class LongTermMemoryCandidateResolutionResult:
    """一次已确认遗忘或替代操作的结果；候选本身保留完整前后快照。"""

    candidate: LongTermMemoryCandidate
    action: str
    target_entry_id: str
    before_content: str
    after_content: str
    applied: bool


@dataclass(frozen=True, slots=True)
class LongTermMemoryCompactionApplyResult:
    """长时记忆压缩写回结果；保留预览内容方便人工复核。"""

    preview: LongTermMemoryCompactionPreview
    applied: bool


class MemoryDebugService:
    """本地记忆维护工具的接口层，后续可被 CLI、窗口或 localhost 服务复用。"""

    def __init__(
        self,
        *,
        long_term_repository: LongTermMemoryRepository,
        candidate_repository: LongTermMemoryCandidateRepository | None = None,
        sensory_repository: RollingMemoryRepository | None = None,
        short_term_repository: RollingMemoryRepository | None = None,
        long_term_compactor: LongTermMemoryCompactor | None = None,
        conflict_detector: LongTermMemoryConflictDetector | None = None,
    ):
        self.long_term_repository = long_term_repository
        self.candidate_repository = candidate_repository
        self.sensory_repository = sensory_repository
        self.short_term_repository = short_term_repository
        self.long_term_compactor = long_term_compactor or LongTermMemoryCompactor(
            memory_repository=long_term_repository
        )
        self.conflict_detector = conflict_detector or LongTermMemoryConflictDetector(
            memory_repository=long_term_repository
        )
        self._resolution_lock = Lock()

    def list_rolling_memory_scopes(
        self,
        layer: str,
    ) -> tuple[RollingMemoryScopeSummary, ...]:
        """按作用域汇总感觉记忆或短时记忆；一个群消息可同时属于群域和群成员域。"""
        normalized_layer = _normalize_rolling_layer(layer)
        records = self._rolling_repository(normalized_layer).list_records()
        grouped_records: dict[str, list[MemoryRecord]] = {}
        for record in records:
            for scope_key in memory_scope_keys_from_record(record):
                grouped_records.setdefault(scope_key, []).append(record)

        summaries: list[RollingMemoryScopeSummary] = []
        for scope_key in sorted(grouped_records):
            scope_records = grouped_records[scope_key]
            summaries.append(
                RollingMemoryScopeSummary(
                    layer=normalized_layer,
                    scope_key=scope_key,
                    record_count=len(scope_records),
                    char_count=_record_chars(scope_records),
                    latest_timestamp=_latest_record_timestamp(scope_records),
                )
            )
        return tuple(summaries)

    def get_rolling_memory_scope(
        self,
        layer: str,
        scope_key: str,
        *,
        limit: int | None = 100,
    ) -> RollingMemoryScopeSnapshot:
        """读取某个作用域内的感觉/短时记忆记录；limit<=0 时返回全部记录。"""
        normalized_layer = _normalize_rolling_layer(layer)
        normalized_scope = _normalize_required_scope_key(scope_key)
        records = [
            record
            for record in self._rolling_repository(normalized_layer).list_records()
            if normalized_scope in memory_scope_keys_from_record(record)
        ]
        limited_records = records
        if limit is not None and limit > 0:
            limited_records = records[-limit:]
        return RollingMemoryScopeSnapshot(
            layer=normalized_layer,
            scope_key=normalized_scope,
            records=tuple(dict(record) for record in limited_records),
            total_count=len(records),
            char_count=_record_chars(records),
        )

    def clear_rolling_memory_scope(
        self,
        layer: str,
        scope_key: str,
    ) -> RollingMemoryClearResult:
        """清空某个作用域的感觉/短时记忆；其它作用域记录原样保留。"""
        normalized_layer = _normalize_rolling_layer(layer)
        normalized_scope = _normalize_required_scope_key(scope_key)
        repository = self._rolling_repository(normalized_layer)
        records = repository.list_records()
        kept_records = [
            record
            for record in records
            if normalized_scope not in memory_scope_keys_from_record(record)
        ]
        repository.replace_records(kept_records, trim=lambda entries: entries)
        return RollingMemoryClearResult(
            layer=normalized_layer,
            scope_key=normalized_scope,
            removed_count=len(records) - len(kept_records),
            kept_count=len(kept_records),
        )

    def _rolling_repository(self, layer: str) -> RollingMemoryRepository:
        if layer == "sensory":
            if self.sensory_repository is None:
                raise ValueError("未启用感觉记忆仓库")
            return self.sensory_repository
        if layer == "short_term":
            if self.short_term_repository is None:
                raise ValueError("未启用短时记忆仓库")
            return self.short_term_repository
        raise ValueError(f"未知滚动记忆层：{layer}")

    def list_long_term_scopes(self) -> tuple[LongTermMemoryScopeSummary, ...]:
        """列出已有长时记忆的作用域，作为维护界面的导航入口。"""
        summaries: list[LongTermMemoryScopeSummary] = []
        for scope_key in self.long_term_repository.list_memory_scope_keys():
            entries = tuple(self.long_term_repository.list_memory_entries(scope_key))
            summaries.append(
                LongTermMemoryScopeSummary(
                    scope_key=scope_key,
                    entry_count=len(entries),
                    char_count=_entry_chars(entries),
                    categories=_entry_categories(entries),
                )
            )
        return tuple(summaries)

    def get_long_term_scope(self, scope_key: str) -> LongTermMemoryScopeSnapshot:
        """读取单个作用域的正式长时记忆条目。"""
        entries = tuple(self.long_term_repository.list_memory_entries(scope_key))
        return LongTermMemoryScopeSnapshot(
            scope_key=str(scope_key).strip(),
            entries=entries,
            char_count=_entry_chars(entries),
        )

    def list_long_term_candidates(
        self,
        *,
        status: str | None = "pending",
        limit: int | None = 50,
    ) -> tuple[LongTermMemoryCandidate, ...]:
        """列出长时记忆候选；status=None 时查看全部状态。"""
        if self.candidate_repository is None:
            return ()
        return tuple(
            self.candidate_repository.list_candidates(
                status=status,
                limit=limit,
            )
        )

    def list_long_term_candidate_views(
        self,
        *,
        status: str | None = "pending",
        limit: int | None = 50,
        query: str = "",
        scope_key: str = "",
    ) -> tuple[LongTermMemoryCandidateView, ...]:
        """列出带稳定 ID 的候选视图，方便控制台和网页共同定位候选。"""
        candidates = self.list_long_term_candidates(status=status, limit=None)
        filtered_candidates = [
            candidate
            for candidate in candidates
            if _candidate_matches(candidate, query=query, scope_key=scope_key)
        ]
        if limit is not None and limit > 0:
            filtered_candidates = filtered_candidates[:limit]
        return tuple(
            LongTermMemoryCandidateView(
                index=index,
                candidate_id=_candidate_id(candidate),
                candidate=candidate,
            )
            for index, candidate in enumerate(filtered_candidates, start=1)
        )

    def summarize_long_term_candidates(
        self,
    ) -> tuple[LongTermMemoryCandidateStatusSummary, ...]:
        """统计候选池各状态数量，作为维护工具的总览信息。"""
        if self.candidate_repository is None:
            return ()
        counts: dict[str, int] = {}
        for candidate in self.candidate_repository.list_candidates(status=None):
            counts[candidate.status] = counts.get(candidate.status, 0) + 1
        preferred_statuses = (
            "pending",
            LONG_TERM_CANDIDATE_STATUS_NEEDS_REVIEW,
            LONG_TERM_CANDIDATE_STATUS_ACCEPTED,
            LONG_TERM_CANDIDATE_STATUS_DUPLICATE,
            LONG_TERM_CANDIDATE_STATUS_REJECTED,
            LONG_TERM_CANDIDATE_STATUS_APPLYING,
            LONG_TERM_CANDIDATE_STATUS_RESOLUTION_FAILED,
            LONG_TERM_CANDIDATE_STATUS_RESOLVED,
        )
        summaries: list[LongTermMemoryCandidateStatusSummary] = []
        for status in preferred_statuses:
            if status in counts:
                summaries.append(
                    LongTermMemoryCandidateStatusSummary(status, counts.pop(status))
                )
        summaries.extend(
            LongTermMemoryCandidateStatusSummary(status, count)
            for status, count in sorted(counts.items())
        )
        return tuple(summaries)

    def get_overview(self) -> MemoryMaintenanceOverview:
        """返回维护工具首页总览；保持与未来 HTTP 首页数据一致。"""
        return MemoryMaintenanceOverview(
            scopes=self.list_long_term_scopes(),
            candidate_statuses=self.summarize_long_term_candidates(),
        )

    def export_snapshot(
        self,
        *,
        include_candidates: bool = True,
        candidate_status: str | None = None,
        candidate_limit: int | None = None,
        candidate_query: str = "",
        candidate_scope_key: str = "",
    ) -> MemoryMaintenanceSnapshot:
        """导出当前长时记忆和候选池快照；只读，不修改任何记忆数据。"""
        overview = self.get_overview()
        scopes = tuple(
            self.get_long_term_scope(summary.scope_key)
            for summary in overview.scopes
        )
        candidates: tuple[LongTermMemoryCandidateView, ...] = ()
        if include_candidates:
            candidates = self.list_long_term_candidate_views(
                status=candidate_status,
                limit=candidate_limit,
                query=candidate_query,
                scope_key=candidate_scope_key,
            )
        return MemoryMaintenanceSnapshot(
            schema_version=1,
            generated_at=_now_text(),
            overview=overview,
            scopes=scopes,
            candidates=candidates,
        )

    def preview_restore_snapshot(
        self,
        payload: dict[str, Any],
        *,
        include_candidates: bool = False,
        replace_candidates: bool = False,
    ) -> MemoryMaintenanceRestorePlan:
        """预览维护快照恢复计划，不写入仓库。"""
        snapshot = _parse_snapshot_payload(payload)
        if include_candidates and self.candidate_repository is None:
            raise ValueError("未启用长时记忆候选池，无法恢复候选池")
        candidate_mode = _restore_candidate_mode(
            include_candidates=include_candidates,
            replace_candidates=replace_candidates,
        )
        candidates = snapshot["candidates"] if include_candidates else ()
        return MemoryMaintenanceRestorePlan(
            schema_version=snapshot["schema_version"],
            source_generated_at=snapshot["generated_at"],
            scope_count=len(snapshot["scopes"]),
            memory_entry_count=sum(
                len(scope.entries) for scope in snapshot["scopes"]
            ),
            candidate_count=len(candidates),
            candidate_mode=candidate_mode,
            target_scope_keys=tuple(scope.scope_key for scope in snapshot["scopes"]),
        )

    def restore_snapshot(
        self,
        payload: dict[str, Any],
        *,
        include_candidates: bool = False,
        replace_candidates: bool = False,
    ) -> MemoryMaintenanceRestoreResult:
        """按快照恢复长时记忆；候选池恢复需要调用方显式开启。"""
        snapshot = _parse_snapshot_payload(payload)
        plan = self.preview_restore_snapshot(
            payload,
            include_candidates=include_candidates,
            replace_candidates=replace_candidates,
        )

        restored_memory_entry_count = 0
        for scope in snapshot["scopes"]:
            self.long_term_repository.replace_memory_entries(
                scope.scope_key,
                scope.entries,
            )
            restored_memory_entry_count += len(scope.entries)

        restored_candidate_count = 0
        if include_candidates:
            if self.candidate_repository is None:
                raise ValueError("未启用长时记忆候选池，无法恢复候选池")
            candidates = snapshot["candidates"]
            if replace_candidates:
                restored_candidate_count = self.candidate_repository.replace_candidates(
                    candidates
                )
            else:
                restored_candidate_count = self.candidate_repository.append_candidates(
                    candidates
                )

        return MemoryMaintenanceRestoreResult(
            plan=plan,
            applied=True,
            restored_scope_count=len(snapshot["scopes"]),
            restored_memory_entry_count=restored_memory_entry_count,
            restored_candidate_count=restored_candidate_count,
        )

    def preview_long_term_compaction(
        self,
        scope_key: str,
    ) -> LongTermMemoryCompactionPreview:
        """预览单个作用域压缩结果，不执行 replace 写回。"""
        plan = self.long_term_compactor.build_plan(scope_key)
        return _compaction_preview_from_plan(plan)

    def preview_candidate_conflicts(
        self,
        *,
        status: str | None = "pending",
        limit: int | None = 50,
    ) -> tuple[LongTermMemoryCandidateConflictPreview, ...]:
        """预览候选与已有记忆的冲突，不改变候选状态。"""
        previews: list[LongTermMemoryCandidateConflictPreview] = []
        for candidate in self.list_long_term_candidates(status=status, limit=limit):
            conflicts = self.conflict_detector.find_conflicts(candidate)
            if not conflicts:
                continue
            previews.append(
                LongTermMemoryCandidateConflictPreview(
                    candidate=candidate,
                    conflicts=conflicts,
                )
            )
        return tuple(previews)

    def preview_candidate_review_decisions(
        self,
        *,
        status: str | None = "pending",
        limit: int | None = 50,
    ) -> tuple[LongTermMemoryReviewDecision, ...]:
        """预览候选审核决策，不提升候选，也不更新候选状态。"""
        if self.candidate_repository is None:
            return ()
        reviewer = LongTermMemoryCandidateReviewer(
            candidate_repository=self.candidate_repository,
            memory_repository=self.long_term_repository,
            conflict_detector=self.conflict_detector,
        )
        return tuple(
            reviewer.preview_decision(candidate)
            for candidate in self.list_long_term_candidates(
                status=status,
                limit=limit,
            )
        )

    def apply_candidate_reviews(self, *, limit: int = 20) -> LongTermMemoryReviewResult:
        """执行一批 pending 候选审核；这是本地维护工具的受控写入入口。"""
        if self.candidate_repository is None:
            return LongTermMemoryReviewResult()
        reviewer = LongTermMemoryCandidateReviewer(
            candidate_repository=self.candidate_repository,
            memory_repository=self.long_term_repository,
            conflict_detector=self.conflict_detector,
            batch_entries=max(1, limit),
        )
        return reviewer.run_once()

    def set_candidate_status_by_index(
        self,
        *,
        index: int,
        new_status: str,
        status_filter: str | None = "pending",
        limit: int | None = 50,
        query: str = "",
        scope_key: str = "",
    ) -> LongTermMemoryCandidateMutationResult:
        """按当前筛选结果中的序号修改候选状态，避免维护者手输长文本定位。"""
        candidate = self._candidate_by_selector(
            index=index,
            candidate_id="",
            status_filter=status_filter,
            limit=limit,
            query=query,
            scope_key=scope_key,
        )
        if self.candidate_repository is None:
            raise ValueError("未启用长时记忆候选池，无法修改候选状态")
        updated = self.candidate_repository.set_candidate_status(
            candidate,
            new_status,
        )
        return LongTermMemoryCandidateMutationResult(
            candidate=candidate,
            old_status=candidate.status,
            new_status=str(new_status).strip(),
            updated=updated,
        )

    def set_candidate_status_by_id(
        self,
        *,
        candidate_id: str,
        new_status: str,
        status_filter: str | None = None,
        limit: int | None = None,
        query: str = "",
        scope_key: str = "",
    ) -> LongTermMemoryCandidateMutationResult:
        """按稳定短 ID 修改候选状态，适合网页按钮和控制台复制使用。"""
        candidate = self._candidate_by_selector(
            index=None,
            candidate_id=candidate_id,
            status_filter=status_filter,
            limit=limit,
            query=query,
            scope_key=scope_key,
        )
        if self.candidate_repository is None:
            raise ValueError("未启用长时记忆候选池，无法修改候选状态")
        updated = self.candidate_repository.set_candidate_status(
            candidate,
            new_status,
        )
        return LongTermMemoryCandidateMutationResult(
            candidate=candidate,
            old_status=candidate.status,
            new_status=str(new_status).strip(),
            updated=updated,
        )

    def promote_candidate_by_index(
        self,
        *,
        index: int,
        status_filter: str | None = LONG_TERM_CANDIDATE_STATUS_NEEDS_REVIEW,
        limit: int | None = 50,
        query: str = "",
        scope_key: str = "",
    ) -> LongTermMemoryCandidateMutationResult:
        """手动把候选提升为正式长时记忆，并把候选标记为 accepted。"""
        candidate = self._candidate_by_selector(
            index=index,
            candidate_id="",
            status_filter=status_filter,
            limit=limit,
            query=query,
            scope_key=scope_key,
        )
        return self._promote_candidate(candidate)

    def promote_candidate_by_id(
        self,
        *,
        candidate_id: str,
        status_filter: str | None = None,
        limit: int | None = None,
        query: str = "",
        scope_key: str = "",
    ) -> LongTermMemoryCandidateMutationResult:
        """按稳定短 ID 手动提升候选，供未来本地网页直接调用。"""
        candidate = self._candidate_by_selector(
            index=None,
            candidate_id=candidate_id,
            status_filter=status_filter,
            limit=limit,
            query=query,
            scope_key=scope_key,
        )
        return self._promote_candidate(candidate)

    def resolve_candidate_by_id(
        self,
        *,
        candidate_id: str,
        target_entry_id: str,
        replacement_content: str = "",
    ) -> LongTermMemoryCandidateResolutionResult:
        """按精确条目 ID 执行已确认的遗忘/替代请求，并把前后内容留在候选审计字段。"""
        with self._resolution_lock:
            candidate = self._candidate_by_selector(
                index=None,
                candidate_id=candidate_id,
                status_filter=None,
                limit=None,
                query="",
                scope_key="",
            )
            return self._resolve_candidate(
                candidate,
                target_entry_id=target_entry_id,
                replacement_content=replacement_content,
            )

    def _resolve_candidate(
        self,
        candidate: LongTermMemoryCandidate,
        *,
        target_entry_id: str,
        replacement_content: str,
    ) -> LongTermMemoryCandidateResolutionResult:
        if self.candidate_repository is None:
            raise ValueError("未启用长时记忆候选池，无法处理记忆变更")
        if candidate.status not in {
            LONG_TERM_CANDIDATE_STATUS_NEEDS_REVIEW,
            LONG_TERM_CANDIDATE_STATUS_RESOLUTION_FAILED,
        }:
            raise ValueError("只有 needs_review 或 resolution_failed 候选可以执行变更")

        action = _effective_resolution_action(candidate)
        normalized_target_id = str(target_entry_id).strip()
        if not normalized_target_id:
            raise ValueError("必须提供目标长时记忆 entry_id")
        original_entries = tuple(
            self.long_term_repository.list_memory_entries(candidate.scope_key)
        )
        target_entry = next(
            (
                entry
                for entry in original_entries
                if entry.entry_id == normalized_target_id
            ),
            None,
        )
        if target_entry is None:
            raise ValueError(
                "目标长时记忆不存在于候选作用域，拒绝跨域或模糊处理："
                f"{normalized_target_id}"
            )

        normalized_replacement = str(replacement_content).strip()
        if action == MEMORY_ADMISSION_FORGET_REQUEST:
            if normalized_replacement:
                raise ValueError("遗忘请求不能包含替代内容")
            after_content = ""
            replacement_entry = None
        else:
            if not normalized_replacement:
                raise ValueError("替代请求必须提供明确的新记忆内容")
            if classify_memory_admission(normalized_replacement).action != MEMORY_ADMISSION_ADD:
                raise ValueError("替代后的正式记忆必须是可直接保存的陈述，不能包含变更指令")
            after_content = normalized_replacement
            replacement_entry = LongTermMemoryEntry(
                scope_key=candidate.scope_key,
                content=normalized_replacement,
                category=candidate.category or target_entry.category,
                tags=candidate.tags or target_entry.tags,
                visibility=(
                    "private_only"
                    if target_entry.visibility == "private_only"
                    or candidate.visibility == "private_only"
                    else "local"
                ),
                importance=candidate.importance,
                confidence=candidate.confidence,
                polarity=candidate.polarity,
                expires_at=candidate.expires_at,
                supersedes_entry_id=target_entry.entry_id,
            )

        planned = self.candidate_repository.set_candidate_resolution(
            candidate,
            status=LONG_TERM_CANDIDATE_STATUS_APPLYING,
            target_entry_id=target_entry.entry_id,
            before_content=target_entry.content,
            after_content=after_content,
        )
        if not planned:
            raise MemoryRepositoryError("未能记录记忆变更计划，正式记忆保持不变")
        applying_candidate = replace(
            candidate,
            status=LONG_TERM_CANDIDATE_STATUS_APPLYING,
            resolution_target_entry_id=target_entry.entry_id,
            resolution_before_content=target_entry.content,
            resolution_after_content=after_content,
        )

        updated_entries: list[LongTermMemoryEntry] = []
        for entry in original_entries:
            if entry.entry_id != target_entry.entry_id:
                updated_entries.append(entry)
            elif replacement_entry is not None:
                updated_entries.append(replacement_entry)

        try:
            self.long_term_repository.replace_memory_entries(
                candidate.scope_key,
                updated_entries,
            )
        except Exception:
            self.candidate_repository.set_candidate_resolution(
                applying_candidate,
                status=LONG_TERM_CANDIDATE_STATUS_RESOLUTION_FAILED,
                target_entry_id=target_entry.entry_id,
                before_content=target_entry.content,
                after_content=after_content,
            )
            raise

        resolved_at = _now_text()
        resolved = self.candidate_repository.set_candidate_resolution(
            applying_candidate,
            status=LONG_TERM_CANDIDATE_STATUS_RESOLVED,
            target_entry_id=target_entry.entry_id,
            before_content=target_entry.content,
            after_content=after_content,
            resolved_at=resolved_at,
        )
        if not resolved:
            self.long_term_repository.replace_memory_entries(
                candidate.scope_key,
                original_entries,
            )
            self.candidate_repository.set_candidate_resolution(
                applying_candidate,
                status=LONG_TERM_CANDIDATE_STATUS_RESOLUTION_FAILED,
                target_entry_id=target_entry.entry_id,
                before_content=target_entry.content,
                after_content=after_content,
            )
            raise MemoryRepositoryError("记忆变更审计收尾失败，已回滚正式记忆")

        resolved_candidate = replace(
            candidate,
            status=LONG_TERM_CANDIDATE_STATUS_RESOLVED,
            resolution_target_entry_id=target_entry.entry_id,
            resolution_before_content=target_entry.content,
            resolution_after_content=after_content,
            resolved_at=resolved_at,
        )
        return LongTermMemoryCandidateResolutionResult(
            candidate=resolved_candidate,
            action=action,
            target_entry_id=target_entry.entry_id,
            before_content=target_entry.content,
            after_content=after_content,
            applied=True,
        )

    def _promote_candidate(
        self,
        candidate: LongTermMemoryCandidate,
    ) -> LongTermMemoryCandidateMutationResult:
        if self.candidate_repository is None:
            raise ValueError("未启用长时记忆候选池，无法提升候选")
        if candidate.status != LONG_TERM_CANDIDATE_STATUS_NEEDS_REVIEW:
            raise ValueError("只有 needs_review 的 add 候选可以手动接收")

        self.long_term_repository.append_memory_entry(
            long_term_entry_from_candidate(candidate)
        )
        updated = self.candidate_repository.set_candidate_status(
            candidate,
            LONG_TERM_CANDIDATE_STATUS_ACCEPTED,
        )
        return LongTermMemoryCandidateMutationResult(
            candidate=candidate,
            old_status=candidate.status,
            new_status=LONG_TERM_CANDIDATE_STATUS_ACCEPTED,
            updated=updated,
            promoted=True,
        )

    def apply_long_term_compaction(
        self,
        scope_key: str,
    ) -> LongTermMemoryCompactionApplyResult:
        """把单个作用域的压缩计划写回仓库；无变化时不会写入。"""
        plan = self.long_term_compactor.build_plan(scope_key)
        preview = _compaction_preview_from_plan(plan)
        if not plan.changed:
            return LongTermMemoryCompactionApplyResult(preview=preview, applied=False)
        self.long_term_repository.replace_memory_entries(
            plan.scope_key,
            plan.compacted_entries,
        )
        return LongTermMemoryCompactionApplyResult(preview=preview, applied=True)

    def _candidate_by_selector(
        self,
        *,
        index: int | None,
        candidate_id: str,
        status_filter: str | None,
        limit: int | None,
        query: str,
        scope_key: str,
    ) -> LongTermMemoryCandidate:
        if self.candidate_repository is None:
            raise ValueError("未启用长时记忆候选池")
        candidate_views = self.list_long_term_candidate_views(
            status=status_filter,
            limit=limit,
            query=query,
            scope_key=scope_key,
        )
        normalized_candidate_id = candidate_id.strip()
        if normalized_candidate_id:
            for candidate_view in candidate_views:
                if candidate_view.candidate_id == normalized_candidate_id:
                    return candidate_view.candidate
            raise ValueError(f"未找到候选 ID：{normalized_candidate_id}")

        if index is None:
            raise ValueError("必须提供候选序号或候选 ID")
        if index <= 0:
            raise ValueError("候选序号必须从 1 开始")
        if index > len(candidate_views):
            raise ValueError(
                f"候选序号超出范围：当前筛选结果只有 {len(candidate_views)} 条"
            )
        return candidate_views[index - 1].candidate


def build_memory_debug_service(config: AiConfig) -> MemoryDebugService:
    """按 AI 配置创建本地调试服务，避免维护工具依赖 Bot 运行时对象。"""
    long_term_repository = build_long_term_repository(config)
    candidate_repository = build_candidate_repository(config)
    compactor = LongTermMemoryCompactor(
        memory_repository=long_term_repository,
        max_entries_per_scope=config.long_term_memory_compaction_max_entries_per_scope,
        max_chars_per_scope=config.long_term_memory_compaction_max_chars_per_scope,
        batch_scopes=config.long_term_memory_compaction_batch_scopes,
    )
    return MemoryDebugService(
        long_term_repository=long_term_repository,
        candidate_repository=candidate_repository,
        sensory_repository=build_rolling_repository(
            config,
            layer="sensory",
            file_path=config.sensory_memory_path,
        ),
        short_term_repository=build_rolling_repository(
            config,
            layer="short_term",
            file_path=config.short_term_memory_path,
        ),
        long_term_compactor=compactor,
    )


def build_rolling_repository(
    config: AiConfig,
    *,
    layer: str,
    file_path: str,
) -> RollingMemoryRepository:
    """创建感觉/短时滚动记忆仓库；维护工具只通过仓储接口读写。"""
    if config.rolling_memory_backend == "sqlite":
        return SqliteRollingMemoryRepository(
            _sqlite_connection_factory(config),
            layer=layer,
        )
    return JsonRollingMemoryRepository(file_path)


def build_long_term_repository(config: AiConfig) -> LongTermMemoryRepository:
    """创建正式长时记忆仓库；后续 HTTP 工具也应复用这个入口。"""
    if config.long_term_memory_backend == "sqlite":
        return SqliteLongTermMemoryRepository(_sqlite_connection_factory(config))
    return JsonLongTermMemoryRepository(config.long_term_memory_path)


def build_candidate_repository(
    config: AiConfig,
) -> LongTermMemoryCandidateRepository | None:
    """创建长时记忆候选仓库；未启用候选池时返回 None。"""
    if not config.long_term_memory_candidate_enabled:
        return None
    if config.long_term_memory_backend == "sqlite":
        return SqliteLongTermMemoryCandidateRepository(_sqlite_connection_factory(config))
    return JsonLongTermMemoryCandidateRepository(config.long_term_memory_candidate_path)


def _sqlite_connection_factory(config: AiConfig) -> LazySqliteMemoryConnectionFactory:
    return LazySqliteMemoryConnectionFactory(
        SqliteMemoryConnectionSettings.from_ai_config(config)
    )


def _compaction_preview_from_plan(
    plan: LongTermMemoryCompactionPlan,
) -> LongTermMemoryCompactionPreview:
    return LongTermMemoryCompactionPreview(
        scope_key=plan.scope_key,
        changed=plan.changed,
        original_count=len(plan.original_entries),
        compacted_count=len(plan.compacted_entries),
        original_chars=_entry_chars(plan.original_entries),
        compacted_chars=_entry_chars(plan.compacted_entries),
        removed_duplicate_count=plan.removed_duplicate_count,
        summarized_entry_count=plan.summarized_entry_count,
        compacted_entries=plan.compacted_entries,
    )


def _entry_chars(entries: tuple[LongTermMemoryEntry, ...]) -> int:
    return sum(len(entry.content) for entry in entries)


def _entry_categories(entries: tuple[LongTermMemoryEntry, ...]) -> tuple[str, ...]:
    categories: list[str] = []
    seen_categories: set[str] = set()
    for entry in entries:
        category = entry.category.strip()
        if not category or category in seen_categories:
            continue
        categories.append(category)
        seen_categories.add(category)
    return tuple(categories)


def _record_chars(records: list[MemoryRecord]) -> int:
    return sum(len(str(record.get("content", ""))) for record in records)


def _latest_record_timestamp(records: list[MemoryRecord]) -> str:
    latest_timestamp = ""
    for record in records:
        timestamp = str(record.get("timestamp", "")).strip()
        if timestamp and timestamp > latest_timestamp:
            latest_timestamp = timestamp
    return latest_timestamp


def _normalize_rolling_layer(layer: str) -> str:
    normalized_layer = str(layer).strip()
    if normalized_layer == "short":
        normalized_layer = "short_term"
    if normalized_layer not in ROLLING_MEMORY_LAYERS:
        options = "、".join(ROLLING_MEMORY_LAYERS)
        raise ValueError(f"滚动记忆层必须是以下值之一：{options}")
    return normalized_layer


def _normalize_required_scope_key(scope_key: str) -> str:
    normalized_scope = str(scope_key).strip()
    if not normalized_scope:
        raise ValueError("记忆作用域不能为空")
    return normalized_scope


def _candidate_id(candidate: LongTermMemoryCandidate) -> str:
    payload = "\0".join(
        [
            candidate.scope_key,
            candidate.content,
            candidate.action,
            candidate.source_type,
            candidate.source_key,
        ]
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


def _candidate_matches(
    candidate: LongTermMemoryCandidate,
    *,
    query: str,
    scope_key: str,
) -> bool:
    normalized_scope = scope_key.strip()
    if normalized_scope and candidate.scope_key != normalized_scope:
        return False

    normalized_query = query.strip().casefold()
    if not normalized_query:
        return True

    searchable_text = "\n".join(
        [
            candidate.scope_key,
            candidate.content,
            candidate.action,
            candidate.category,
            " ".join(candidate.tags),
            candidate.visibility,
            str(candidate.confidence),
            candidate.polarity,
            candidate.expires_at,
            candidate.supersedes_entry_id,
            candidate.source_type,
            candidate.source_key,
            candidate.source_scope_key,
            candidate.status,
            candidate.resolution_target_entry_id,
            candidate.resolution_before_content,
            candidate.resolution_after_content,
            candidate.resolved_at,
        ]
    ).casefold()
    return normalized_query in searchable_text


def _now_text() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _effective_resolution_action(candidate: LongTermMemoryCandidate) -> str:
    classified_action = classify_memory_admission(candidate.content).action
    actions = {candidate.action, classified_action}
    if MEMORY_ADMISSION_FORGET_REQUEST in actions:
        return MEMORY_ADMISSION_FORGET_REQUEST
    if MEMORY_ADMISSION_SUPERSEDE in actions:
        return MEMORY_ADMISSION_SUPERSEDE
    if candidate.action == MEMORY_ADMISSION_ADD:
        raise ValueError("add 候选只能接收为新记忆，不能执行遗忘或替代")
    raise ValueError(f"不支持的候选处理动作：{candidate.action}")


def _parse_snapshot_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("维护快照必须是 JSON 对象")
    snapshot = payload.get("snapshot", payload)
    if not isinstance(snapshot, dict):
        raise ValueError("维护快照 snapshot 必须是对象")

    schema_version = int(snapshot.get("schema_version", 1))
    if schema_version != 1:
        raise ValueError(f"暂不支持的维护快照版本：{schema_version}")

    raw_scopes = snapshot.get("scopes", [])
    if not isinstance(raw_scopes, list):
        raise ValueError("维护快照 scopes 必须是列表")
    scopes = tuple(_scope_snapshot_from_payload(raw_scope) for raw_scope in raw_scopes)

    raw_candidates = snapshot.get("candidates", [])
    if not isinstance(raw_candidates, list):
        raise ValueError("维护快照 candidates 必须是列表")
    candidates = tuple(
        candidate
        for raw_candidate in raw_candidates
        if (candidate := _candidate_from_snapshot_payload(raw_candidate)) is not None
    )

    return {
        "schema_version": schema_version,
        "generated_at": str(snapshot.get("generated_at", "")).strip(),
        "scopes": scopes,
        "candidates": candidates,
    }


def _scope_snapshot_from_payload(payload: Any) -> LongTermMemoryScopeSnapshot:
    if not isinstance(payload, dict):
        raise ValueError("维护快照中的 scope 必须是对象")
    scope_key = str(payload.get("scope_key", "")).strip()
    if not scope_key:
        raise ValueError("维护快照中的 scope_key 不能为空")

    raw_entries = payload.get("entries", [])
    if not isinstance(raw_entries, list):
        raise ValueError(f"维护快照作用域 entries 必须是列表：{scope_key}")
    entries = tuple(
        _entry_from_snapshot_payload(raw_entry, fallback_scope_key=scope_key)
        for raw_entry in raw_entries
    )
    return LongTermMemoryScopeSnapshot(
        scope_key=scope_key,
        entries=entries,
        char_count=_entry_chars(entries),
    )


def _entry_from_snapshot_payload(
    payload: Any,
    *,
    fallback_scope_key: str,
) -> LongTermMemoryEntry:
    if not isinstance(payload, dict):
        raise ValueError("维护快照中的长时记忆条目必须是对象")
    scope_key = str(payload.get("scope_key", fallback_scope_key)).strip()
    content = str(payload.get("content", "")).strip()
    if not scope_key or not content:
        raise ValueError("维护快照中的长时记忆条目缺少 scope_key 或 content")
    return LongTermMemoryEntry(
        scope_key=scope_key,
        content=content,
        entry_id=str(payload.get("entry_id", "")).strip(),
        content_hash=str(payload.get("content_hash", "")).strip(),
        index_status=str(payload.get("index_status", "pending")).strip() or "pending",
        category=str(payload.get("category", "")).strip(),
        tags=tuple(_text_list(payload.get("tags", []))),
        visibility=str(payload.get("visibility", "local")).strip() or "local",
        importance=_float_value(payload.get("importance", 1.0), default=1.0),
        confidence=_float_value(payload.get("confidence", 1.0), default=1.0),
        polarity=str(payload.get("polarity", "neutral")).strip() or "neutral",
        expires_at=str(payload.get("expires_at", "")).strip(),
        supersedes_entry_id=str(payload.get("supersedes_entry_id", "")).strip(),
        updated_at=str(payload.get("updated_at", "")).strip(),
    )


def _candidate_from_snapshot_payload(payload: Any) -> LongTermMemoryCandidate | None:
    if not isinstance(payload, dict):
        raise ValueError("维护快照中的候选必须是对象")
    raw_candidate = payload.get("candidate", payload)
    if not isinstance(raw_candidate, dict):
        raise ValueError("维护快照中的 candidate 必须是对象")

    scope_key = str(raw_candidate.get("scope_key", "")).strip()
    content = str(raw_candidate.get("content", "")).strip()
    if not scope_key or not content:
        return None
    return LongTermMemoryCandidate(
        scope_key=scope_key,
        content=content,
        action=str(raw_candidate.get("action", "add")).strip() or "add",
        category=str(raw_candidate.get("category", "")).strip(),
        tags=tuple(_text_list(raw_candidate.get("tags", []))),
        visibility=str(raw_candidate.get("visibility", "local")).strip() or "local",
        importance=_float_value(raw_candidate.get("importance", 1.0), default=1.0),
        confidence=_float_value(raw_candidate.get("confidence", 1.0), default=1.0),
        polarity=str(raw_candidate.get("polarity", "neutral")).strip() or "neutral",
        expires_at=str(raw_candidate.get("expires_at", "")).strip(),
        supersedes_entry_id=str(
            raw_candidate.get("supersedes_entry_id", "")
        ).strip(),
        source_type=str(raw_candidate.get("source_type", "")).strip(),
        source_key=str(raw_candidate.get("source_key", "")).strip(),
        source_scope_key=str(raw_candidate.get("source_scope_key", "")).strip(),
        status=str(raw_candidate.get("status", "pending")).strip() or "pending",
        resolution_target_entry_id=str(
            raw_candidate.get("resolution_target_entry_id", "")
        ).strip(),
        resolution_before_content=str(
            raw_candidate.get("resolution_before_content", "")
        ).strip(),
        resolution_after_content=str(
            raw_candidate.get("resolution_after_content", "")
        ).strip(),
        resolved_at=str(raw_candidate.get("resolved_at", "")).strip(),
        created_at=str(raw_candidate.get("created_at", "")).strip(),
        updated_at=str(raw_candidate.get("updated_at", "")).strip(),
    )


def _restore_candidate_mode(
    *,
    include_candidates: bool,
    replace_candidates: bool,
) -> str:
    if not include_candidates:
        return "skip"
    return "replace" if replace_candidates else "append"


def _text_list(value: Any) -> list[str]:
    if isinstance(value, str):
        values = value.replace(",", "|").split("|")
    elif isinstance(value, list | tuple | set):
        values = value
    else:
        values = []
    unique_values: list[str] = []
    seen_values: set[str] = set()
    for item in values:
        text = str(item).strip()
        if not text or text in seen_values:
            continue
        unique_values.append(text)
        seen_values.add(text)
    return unique_values


def _float_value(value: Any, *, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default
