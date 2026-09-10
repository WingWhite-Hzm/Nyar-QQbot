import re
from dataclasses import dataclass

from nyar_bot.ai.memory_admission import (
    MEMORY_ADMISSION_ADD,
    MEMORY_ADMISSION_FORGET_REQUEST,
    MEMORY_ADMISSION_IGNORE,
    MEMORY_ADMISSION_SUPERSEDE,
    classify_memory_admission,
)
from nyar_bot.ai.memory_repository import (
    LongTermMemoryCandidate,
    LongTermMemoryCandidateRepository,
    LongTermMemoryEntry,
    LongTermMemoryRepository,
)


LONG_TERM_CANDIDATE_STATUS_ACCEPTED = "accepted"
LONG_TERM_CANDIDATE_STATUS_DUPLICATE = "duplicate"
LONG_TERM_CANDIDATE_STATUS_NEEDS_REVIEW = "needs_review"
LONG_TERM_CANDIDATE_STATUS_REJECTED = "rejected"
LONG_TERM_CANDIDATE_STATUS_APPLYING = "applying"
LONG_TERM_CANDIDATE_STATUS_RESOLVED = "resolved"
LONG_TERM_CANDIDATE_STATUS_RESOLUTION_FAILED = "resolution_failed"
LONG_TERM_REVIEW_ACTION_IGNORE = "ignore_candidate"
LONG_TERM_REVIEW_ACTION_MANUAL_REVIEW = "manual_review"
LONG_TERM_REVIEW_ACTION_PROMOTE = "promote_to_long_term"
LONG_TERM_REVIEW_ACTION_REJECT = "reject_candidate"
LONG_TERM_REVIEW_REASON_CLEAR_NEW_MEMORY = "clear_new_memory"
LONG_TERM_REVIEW_REASON_CONFLICT = "conflict_with_existing_memory"
LONG_TERM_REVIEW_REASON_DUPLICATE = "duplicate_memory"
LONG_TERM_REVIEW_REASON_TOO_SHORT = "candidate_too_short"
LONG_TERM_REVIEW_REASON_FORGET_REQUEST = "forget_request_requires_review"
LONG_TERM_REVIEW_REASON_SUPERSEDE = "supersede_request_requires_review"
LONG_TERM_REVIEW_REASON_NOT_ADMITTED = "candidate_not_admitted"
LONG_TERM_CONFLICT_WORDS = (
    "不再",
    "不是",
    "改为",
    "改成",
    "更正",
    "取消",
    "删除",
    "替换",
    "别再",
    "不要再",
    "忘记",
    "忘掉",
    "清除",
    "移除",
)
LONG_TERM_SUMMARY_CATEGORY = "long_term_summary"
LONG_TERM_COMPACTED_TAG = "compacted"
LONG_TERM_CONFLICT_REASON_UPDATE = "candidate_updates_existing_memory"


@dataclass(frozen=True, slots=True)
class LongTermMemoryCompactionScopeResult:
    """单个作用域的长时记忆压缩结果。"""

    scope_key: str
    original_count: int = 0
    compacted_count: int = 0
    removed_duplicate_count: int = 0
    summarized_entry_count: int = 0
    changed: bool = False


@dataclass(frozen=True, slots=True)
class LongTermMemoryCompactionResult:
    """一次长时记忆压缩任务的统计结果。"""

    scanned_scope_count: int = 0
    compacted_scope_count: int = 0
    removed_duplicate_count: int = 0
    summarized_entry_count: int = 0


@dataclass(frozen=True, slots=True)
class LongTermMemoryCompactionPlan:
    """压缩计划；先生成计划，再由压缩器决定是否写回仓库。"""

    scope_key: str
    original_entries: tuple[LongTermMemoryEntry, ...]
    compacted_entries: tuple[LongTermMemoryEntry, ...]
    removed_duplicate_count: int = 0
    summarized_entry_count: int = 0

    @property
    def changed(self) -> bool:
        return (
            self.removed_duplicate_count > 0
            or self.summarized_entry_count > 0
            or _entry_list_signature(self.original_entries)
            != _entry_list_signature(self.compacted_entries)
        )


@dataclass(frozen=True, slots=True)
class LongTermMemoryConflict:
    """候选长时记忆与已有记忆的冲突说明；只供审核和维护工具参考。"""

    scope_key: str
    candidate_content: str
    existing_content: str
    reason: str
    matched_words: tuple[str, ...] = ()


class LongTermMemoryConflictDetector:
    """长时记忆冲突检测器；只报告冲突，不直接修改正式记忆。"""

    def __init__(self, *, memory_repository: LongTermMemoryRepository):
        self.memory_repository = memory_repository

    def find_conflicts(
        self,
        candidate: LongTermMemoryCandidate,
    ) -> tuple[LongTermMemoryConflict, ...]:
        matched_words = _matched_conflict_words(candidate.content)
        if not matched_words:
            return ()

        existing_entries = self.memory_repository.list_memory_entries(
            candidate.scope_key
        )
        if not existing_entries:
            return ()

        # 当前先保守地把同作用域修正类候选交给人工确认，避免误删旧设定。
        return tuple(
            LongTermMemoryConflict(
                scope_key=candidate.scope_key,
                candidate_content=candidate.content,
                existing_content=entry.content,
                reason=LONG_TERM_CONFLICT_REASON_UPDATE,
                matched_words=matched_words,
            )
            for entry in existing_entries
        )

    def has_conflict(self, candidate: LongTermMemoryCandidate) -> bool:
        return bool(self.find_conflicts(candidate))


@dataclass(frozen=True, slots=True)
class LongTermMemoryReviewDecision:
    """长时记忆候选审核决策；后台执行和本地维护预览共用同一套结果。"""

    candidate: LongTermMemoryCandidate
    status: str
    reason: str
    suggested_action: str
    conflicts: tuple[LongTermMemoryConflict, ...] = ()


class LongTermMemoryCompactor:
    """长时记忆压缩器；当前先做确定性去重和保守摘要占位。"""

    def __init__(
        self,
        *,
        memory_repository: LongTermMemoryRepository,
        max_entries_per_scope: int = 80,
        max_chars_per_scope: int = 12000,
        batch_scopes: int = 8,
    ):
        if max_entries_per_scope <= 0:
            raise ValueError("长时记忆每作用域条目上限必须大于 0")
        if max_chars_per_scope <= 0:
            raise ValueError("长时记忆每作用域字符上限必须大于 0")
        if batch_scopes <= 0:
            raise ValueError("长时记忆压缩每轮作用域数量必须大于 0")

        self.memory_repository = memory_repository
        self.max_entries_per_scope = max_entries_per_scope
        self.max_chars_per_scope = max_chars_per_scope
        self.batch_scopes = batch_scopes

    def run_once(
        self,
        *,
        scope_keys: tuple[str, ...],
    ) -> LongTermMemoryCompactionResult:
        """压缩一批作用域；调用方负责决定哪些作用域近期需要整理。"""
        scanned_scope_count = 0
        compacted_scope_count = 0
        removed_duplicate_count = 0
        summarized_entry_count = 0
        for scope_key in _unique_texts(scope_keys)[: self.batch_scopes]:
            plan = self.build_plan(scope_key)
            scanned_scope_count += 1
            if not plan.changed:
                continue
            self.memory_repository.replace_memory_entries(
                plan.scope_key,
                plan.compacted_entries,
            )
            compacted_scope_count += 1
            removed_duplicate_count += plan.removed_duplicate_count
            summarized_entry_count += plan.summarized_entry_count

        return LongTermMemoryCompactionResult(
            scanned_scope_count=scanned_scope_count,
            compacted_scope_count=compacted_scope_count,
            removed_duplicate_count=removed_duplicate_count,
            summarized_entry_count=summarized_entry_count,
        )

    def build_plan(self, scope_key: str) -> LongTermMemoryCompactionPlan:
        """只生成压缩计划，不写回仓库，便于测试和后续维护工具复用。"""
        entries = tuple(self.memory_repository.list_memory_entries(scope_key))
        deduplicated_entries, removed_duplicate_count = _deduplicate_entries(entries)
        compacted_entries, summarized_entry_count = _summarize_entries_if_needed(
            deduplicated_entries,
            max_entries=self.max_entries_per_scope,
            max_chars=self.max_chars_per_scope,
        )
        return LongTermMemoryCompactionPlan(
            scope_key=scope_key,
            original_entries=entries,
            compacted_entries=tuple(compacted_entries),
            removed_duplicate_count=removed_duplicate_count,
            summarized_entry_count=summarized_entry_count,
        )


@dataclass(frozen=True, slots=True)
class LongTermMemoryReviewResult:
    """一次长时记忆候选审核的统计结果，用于后台日志和测试。"""

    scanned_count: int = 0
    accepted_count: int = 0
    duplicate_count: int = 0
    rejected_count: int = 0
    needs_review_count: int = 0


class LongTermMemoryCandidateReviewer:
    """用程序规则审核候选，避免模型输出直接改写正式长时记忆。"""

    def __init__(
        self,
        *,
        candidate_repository: LongTermMemoryCandidateRepository,
        memory_repository: LongTermMemoryRepository,
        conflict_detector: LongTermMemoryConflictDetector | None = None,
        batch_entries: int = 20,
        min_content_chars: int = 4,
    ):
        if batch_entries <= 0:
            raise ValueError("长时记忆候选审核批量条数必须大于 0")
        if min_content_chars <= 0:
            raise ValueError("长时记忆候选最小长度必须大于 0")

        self.candidate_repository = candidate_repository
        self.memory_repository = memory_repository
        self.conflict_detector = conflict_detector or LongTermMemoryConflictDetector(
            memory_repository=memory_repository
        )
        self.batch_entries = batch_entries
        self.min_content_chars = min_content_chars

    def run_once(self) -> LongTermMemoryReviewResult:
        """审核一批 pending 候选；只有清晰的新记忆会被写入正式仓库。"""
        candidates = self.candidate_repository.list_candidates(
            status="pending",
            limit=self.batch_entries,
        )
        accepted_count = 0
        duplicate_count = 0
        rejected_count = 0
        needs_review_count = 0

        for candidate in candidates:
            decision = self.preview_decision(candidate)
            status = decision.status
            if status == LONG_TERM_CANDIDATE_STATUS_ACCEPTED:
                self._promote_candidate(candidate)
                accepted_count += 1
            elif status == LONG_TERM_CANDIDATE_STATUS_DUPLICATE:
                duplicate_count += 1
            elif status == LONG_TERM_CANDIDATE_STATUS_NEEDS_REVIEW:
                needs_review_count += 1
            else:
                rejected_count += 1

            self.candidate_repository.set_candidate_status(candidate, status)

        return LongTermMemoryReviewResult(
            scanned_count=len(candidates),
            accepted_count=accepted_count,
            duplicate_count=duplicate_count,
            rejected_count=rejected_count,
            needs_review_count=needs_review_count,
        )

    def preview_decision(
        self,
        candidate: LongTermMemoryCandidate,
    ) -> LongTermMemoryReviewDecision:
        """预览候选审核结果，不写入正式记忆，也不修改候选状态。"""
        content = candidate.content.strip()
        if len(content) < self.min_content_chars:
            return LongTermMemoryReviewDecision(
                candidate=candidate,
                status=LONG_TERM_CANDIDATE_STATUS_REJECTED,
                reason=LONG_TERM_REVIEW_REASON_TOO_SHORT,
                suggested_action=LONG_TERM_REVIEW_ACTION_REJECT,
            )

        admission_action = classify_memory_admission(content).action
        if admission_action == MEMORY_ADMISSION_IGNORE:
            return LongTermMemoryReviewDecision(
                candidate=candidate,
                status=LONG_TERM_CANDIDATE_STATUS_REJECTED,
                reason=LONG_TERM_REVIEW_REASON_NOT_ADMITTED,
                suggested_action=LONG_TERM_REVIEW_ACTION_REJECT,
            )

        audited_actions = {
            candidate.action,
            admission_action,
        } & {
            MEMORY_ADMISSION_FORGET_REQUEST,
            MEMORY_ADMISSION_SUPERSEDE,
        }
        if audited_actions:
            conflicts = self.conflict_detector.find_conflicts(candidate)
            if MEMORY_ADMISSION_FORGET_REQUEST in audited_actions:
                reason = LONG_TERM_REVIEW_REASON_FORGET_REQUEST
            elif conflicts:
                reason = LONG_TERM_REVIEW_REASON_CONFLICT
            else:
                reason = LONG_TERM_REVIEW_REASON_SUPERSEDE
            return LongTermMemoryReviewDecision(
                candidate=candidate,
                status=LONG_TERM_CANDIDATE_STATUS_NEEDS_REVIEW,
                reason=reason,
                suggested_action=LONG_TERM_REVIEW_ACTION_MANUAL_REVIEW,
                conflicts=conflicts,
            )

        current_memory = self.memory_repository.get_memory(candidate.scope_key)
        if _contains_memory_content(current_memory, content):
            return LongTermMemoryReviewDecision(
                candidate=candidate,
                status=LONG_TERM_CANDIDATE_STATUS_DUPLICATE,
                reason=LONG_TERM_REVIEW_REASON_DUPLICATE,
                suggested_action=LONG_TERM_REVIEW_ACTION_IGNORE,
            )

        # 旧记忆存在且候选像是在修正旧内容时，先交给人工或更强规则处理。
        conflicts = self.conflict_detector.find_conflicts(candidate)
        if conflicts:
            return LongTermMemoryReviewDecision(
                candidate=candidate,
                status=LONG_TERM_CANDIDATE_STATUS_NEEDS_REVIEW,
                reason=LONG_TERM_REVIEW_REASON_CONFLICT,
                suggested_action=LONG_TERM_REVIEW_ACTION_MANUAL_REVIEW,
                conflicts=conflicts,
            )

        return LongTermMemoryReviewDecision(
            candidate=candidate,
            status=LONG_TERM_CANDIDATE_STATUS_ACCEPTED,
            reason=LONG_TERM_REVIEW_REASON_CLEAR_NEW_MEMORY,
            suggested_action=LONG_TERM_REVIEW_ACTION_PROMOTE,
        )

    def _promote_candidate(self, candidate: LongTermMemoryCandidate) -> None:
        self.memory_repository.append_memory_entry(
            long_term_entry_from_candidate(candidate)
        )


def long_term_entry_from_candidate(
    candidate: LongTermMemoryCandidate,
) -> LongTermMemoryEntry:
    """把审核通过的候选转为正式长时记忆条目，保留结构化元数据。"""
    admission_action = classify_memory_admission(candidate.content).action
    if (
        candidate.action != MEMORY_ADMISSION_ADD
        or admission_action != MEMORY_ADMISSION_ADD
    ):
        raise ValueError(
            "只有通过程序准入的 add 候选可以晋升为正式长时记忆："
            f"declared={candidate.action}, classified={admission_action}"
        )
    return LongTermMemoryEntry(
        scope_key=candidate.scope_key,
        content=candidate.content,
        category=candidate.category,
        tags=candidate.tags,
        visibility=candidate.visibility,
        importance=candidate.importance,
        confidence=candidate.confidence,
        polarity=candidate.polarity,
        expires_at=candidate.expires_at,
        supersedes_entry_id=candidate.supersedes_entry_id,
        updated_at=candidate.updated_at,
    )


def merge_long_term_memory_text(
    current_memory: str,
    candidate: LongTermMemoryCandidate,
) -> str:
    """把候选追加为一条可读的长时记忆行，保留原有文本格式。"""
    memory_line = format_long_term_memory_candidate(candidate)
    existing_lines = [
        line.rstrip()
        for line in current_memory.splitlines()
        if line.strip()
    ]
    if not existing_lines:
        return memory_line
    return "\n".join([*existing_lines, memory_line])


def format_long_term_memory_candidate(candidate: LongTermMemoryCandidate) -> str:
    content = candidate.content.strip()
    category = candidate.category.strip()
    if category:
        return f"- [{category}] {content}"
    return f"- {content}"


def _contains_memory_content(current_memory: str, content: str) -> bool:
    normalized_content = _normalize_for_compare(content)
    if not normalized_content:
        return False

    for line in current_memory.splitlines():
        normalized_line = _normalize_for_compare(_strip_memory_line_label(line))
        if normalized_line == normalized_content:
            return True

    # 兼容旧版整段文本长时记忆：如果没有分行条目，也能识别明显重复。
    return "\n" not in current_memory and normalized_content in _normalize_for_compare(
        current_memory
    )


def _strip_memory_line_label(line: str) -> str:
    stripped_line = line.strip()
    if stripped_line.startswith("- "):
        stripped_line = stripped_line[2:].strip()
    if stripped_line.startswith("[") and "]" in stripped_line:
        stripped_line = stripped_line.split("]", 1)[1].strip()
    return stripped_line


def _looks_like_conflict(content: str) -> bool:
    return bool(_matched_conflict_words(content))


def _matched_conflict_words(content: str) -> tuple[str, ...]:
    return tuple(word for word in LONG_TERM_CONFLICT_WORDS if word in content)


def _deduplicate_entries(
    entries: tuple[LongTermMemoryEntry, ...],
) -> tuple[list[LongTermMemoryEntry], int]:
    grouped_entries: dict[tuple[str, str, str], LongTermMemoryEntry] = {}
    removed_duplicate_count = 0
    for entry in entries:
        key = (
            entry.scope_key,
            _normalize_for_compare(entry.content),
            entry.category.strip(),
        )
        if key not in grouped_entries:
            grouped_entries[key] = entry
            continue
        grouped_entries[key] = _merge_duplicate_entry_metadata(
            grouped_entries[key],
            entry,
        )
        removed_duplicate_count += 1
    return list(grouped_entries.values()), removed_duplicate_count


def _merge_duplicate_entry_metadata(
    first_entry: LongTermMemoryEntry,
    second_entry: LongTermMemoryEntry,
) -> LongTermMemoryEntry:
    return LongTermMemoryEntry(
        scope_key=first_entry.scope_key,
        content=_longer_text(first_entry.content, second_entry.content),
        entry_id=first_entry.entry_id,
        # 合并后正文可能变化，交给仓储重新计算哈希并标记待索引。
        index_status="pending",
        category=first_entry.category or second_entry.category,
        tags=tuple(_unique_texts([*first_entry.tags, *second_entry.tags])),
        visibility=(
            "private_only"
            if first_entry.visibility == "private_only"
            or second_entry.visibility == "private_only"
            else "local"
        ),
        importance=max(first_entry.importance, second_entry.importance),
        confidence=max(first_entry.confidence, second_entry.confidence),
        polarity=(
            first_entry.polarity
            if first_entry.polarity != "neutral"
            else second_entry.polarity
        ),
        expires_at=max(first_entry.expires_at, second_entry.expires_at),
        supersedes_entry_id=(
            first_entry.supersedes_entry_id or second_entry.supersedes_entry_id
        ),
        updated_at=max(first_entry.updated_at, second_entry.updated_at),
    )


def _summarize_entries_if_needed(
    entries: list[LongTermMemoryEntry],
    *,
    max_entries: int,
    max_chars: int,
) -> tuple[list[LongTermMemoryEntry], int]:
    if not entries:
        return [], 0
    if len(entries) <= max_entries and _entry_chars(entries) <= max_chars:
        return entries, 0

    sorted_entries = sorted(
        entries,
        key=lambda entry: (entry.importance, entry.updated_at, len(entry.content)),
        reverse=True,
    )
    keep_count = max(0, max_entries - 1)
    kept_entries = sorted_entries[:keep_count]
    summarized_entries = sorted_entries[keep_count:]
    while kept_entries and _entry_chars(kept_entries) >= max_chars:
        summarized_entries.insert(0, kept_entries.pop())

    if not summarized_entries:
        return kept_entries, 0

    # 摘要条目本身也会占用上下文预算，因此先给已保留条目让位，再裁剪摘要。
    summary_char_limit = max_chars - _entry_chars(kept_entries)
    while kept_entries and summary_char_limit <= 0:
        summarized_entries.insert(0, kept_entries.pop())
        summary_char_limit = max_chars - _entry_chars(kept_entries)

    summary_entry = _build_compacted_summary_entry(
        entries[0].scope_key,
        summarized_entries,
        max_chars=max(1, summary_char_limit),
    )
    compacted_entries = [summary_entry, *kept_entries]
    return compacted_entries, len(summarized_entries)


def _build_compacted_summary_entry(
    scope_key: str,
    entries: list[LongTermMemoryEntry],
    *,
    max_chars: int,
) -> LongTermMemoryEntry:
    snippets = []
    for entry in entries:
        snippets.append(_clip_text(entry.content, 80))
    content = _clip_text("压缩整理：" + "；".join(snippets), max_chars)
    tags = _unique_texts(
        [
            LONG_TERM_COMPACTED_TAG,
            *(tag for entry in entries for tag in entry.tags),
        ]
    )[:8]
    visibility = (
        "private_only"
        if any(entry.visibility == "private_only" for entry in entries)
        else "local"
    )
    importance = max((entry.importance for entry in entries), default=1.0)
    confidence = min((entry.confidence for entry in entries), default=1.0)
    updated_at = max((entry.updated_at for entry in entries), default="")
    return LongTermMemoryEntry(
        scope_key=scope_key,
        content=content,
        category=LONG_TERM_SUMMARY_CATEGORY,
        tags=tuple(tags),
        visibility=visibility,
        importance=importance,
        confidence=confidence,
        updated_at=updated_at,
    )


def _entry_chars(entries: list[LongTermMemoryEntry]) -> int:
    return sum(len(entry.content) for entry in entries)


def _entry_list_signature(entries: tuple[LongTermMemoryEntry, ...]) -> tuple[tuple, ...]:
    return tuple(
        (
            entry.scope_key,
            entry.content,
            entry.category,
            entry.tags,
            entry.visibility,
            entry.importance,
            entry.confidence,
            entry.polarity,
            entry.expires_at,
            entry.supersedes_entry_id,
        )
        for entry in entries
    )


def _clip_text(text: str, max_chars: int) -> str:
    content = text.strip()
    if len(content) <= max_chars:
        return content
    return content[:max_chars].rstrip()


def _longer_text(first_text: str, second_text: str) -> str:
    return first_text if len(first_text) >= len(second_text) else second_text


def _unique_texts(values) -> list[str]:
    unique_values: list[str] = []
    seen_values: set[str] = set()
    for value in values:
        normalized_value = str(value).strip()
        if not normalized_value or normalized_value in seen_values:
            continue
        unique_values.append(normalized_value)
        seen_values.add(normalized_value)
    return unique_values


def _normalize_for_compare(content: str) -> str:
    return re.sub(r"\s+", "", content).casefold()
