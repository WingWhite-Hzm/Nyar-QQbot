from dataclasses import dataclass

from nyar_bot.ai.memory_repository import (
    JsonLongTermMemoryRepository,
    LONG_TERM_INDEX_STATUS_FAILED,
    LONG_TERM_INDEX_STATUS_INDEXED,
    LazySqliteMemoryConnectionFactory,
    LongTermMemoryEntry,
    LongTermMemoryRepository,
    SqliteLongTermMemoryRepository,
    SqliteMemoryConnectionSettings,
)
from nyar_bot.ai.retrieval import (
    CORPUS_TYPE_KNOWLEDGE,
    CORPUS_TYPE_MEMORY,
    HybridRetriever,
    IndexGeneration,
    RetrievalIndex,
    RetrievalQuery,
    RetrievalRecord,
    build_retrieval_lexical_text,
)
from nyar_bot.config import AiConfig


@dataclass(frozen=True, slots=True)
class LongTermMemorySyncResult:
    scanned_count: int
    indexed_count: int
    unchanged_count: int
    deleted_count: int
    failed_count: int
    error: str = ""


@dataclass(frozen=True, slots=True)
class RetrievalRebuildResult:
    generation: IndexGeneration
    knowledge_record_count: int
    memory_record_count: int


class LongTermMemoryIndexSyncService:
    """把已审核正式长时记忆同步到可重建索引，不接触候选记忆。"""

    def __init__(
        self,
        memory_repository: LongTermMemoryRepository,
        retrieval_index: RetrievalIndex,
    ):
        self.memory_repository = memory_repository
        self.retrieval_index = retrieval_index

    def sync(self) -> LongTermMemorySyncResult:
        entries = list_official_long_term_memories(self.memory_repository)
        desired = {
            record.record_id: record
            for record in (memory_entry_to_record(entry) for entry in entries)
        }
        existing = {
            record.record_id: record
            for record in self.retrieval_index.list_records()
            if record.corpus_type == CORPUS_TYPE_MEMORY
        }

        stale_ids = set(existing) - set(desired)
        scope_changed_ids = {
            record_id
            for record_id in set(existing) & set(desired)
            if existing[record_id].scope_key != desired[record_id].scope_key
        }
        deleted_count = self.retrieval_index.delete_records(
            sorted(stale_ids | scope_changed_ids)
        )

        unchanged_ids = {
            record_id
            for record_id in set(existing) & set(desired)
            if record_id not in scope_changed_ids
            and _same_memory_record(existing[record_id], desired[record_id])
        }
        changed_records = [
            desired[record_id]
            for record_id in sorted(set(desired) - unchanged_ids)
        ]
        unchanged_entries = [
            entry for entry in entries if _memory_record_id(entry.entry_id) in unchanged_ids
        ]
        _mark_entries(
            self.memory_repository,
            unchanged_entries,
            LONG_TERM_INDEX_STATUS_INDEXED,
        )

        if not changed_records:
            return LongTermMemorySyncResult(
                scanned_count=len(entries),
                indexed_count=0,
                unchanged_count=len(unchanged_ids),
                deleted_count=deleted_count,
                failed_count=0,
            )

        changed_entries = [
            entry
            for entry in entries
            if _memory_record_id(entry.entry_id)
            in {record.record_id for record in changed_records}
        ]
        try:
            indexed_count = self.retrieval_index.upsert_records(changed_records)
        except Exception as error:
            _mark_entries(
                self.memory_repository,
                changed_entries,
                LONG_TERM_INDEX_STATUS_FAILED,
            )
            return LongTermMemorySyncResult(
                scanned_count=len(entries),
                indexed_count=0,
                unchanged_count=len(unchanged_ids),
                deleted_count=deleted_count,
                failed_count=len(changed_records),
                error=str(error),
            )

        _mark_entries(
            self.memory_repository,
            changed_entries,
            LONG_TERM_INDEX_STATUS_INDEXED,
        )
        return LongTermMemorySyncResult(
            scanned_count=len(entries),
            indexed_count=indexed_count,
            unchanged_count=len(unchanged_ids),
            deleted_count=deleted_count,
            failed_count=0,
        )


def rebuild_retrieval_index(
    retrieval_index: RetrievalIndex,
    memory_repository: LongTermMemoryRepository,
) -> RetrievalRebuildResult:
    """以现有知识 chunks 和正式记忆构建新 generation，失败时旧代继续生效。"""

    existing_knowledge = [
        record
        for record in retrieval_index.list_records()
        if record.corpus_type == CORPUS_TYPE_KNOWLEDGE
    ]
    entries = list_official_long_term_memories(memory_repository)
    memory_records = [memory_entry_to_record(entry) for entry in entries]
    try:
        generation = retrieval_index.rebuild([*existing_knowledge, *memory_records])
    except Exception:
        _mark_entries(
            memory_repository,
            entries,
            LONG_TERM_INDEX_STATUS_FAILED,
        )
        raise
    _mark_entries(
        memory_repository,
        entries,
        LONG_TERM_INDEX_STATUS_INDEXED,
    )
    return RetrievalRebuildResult(
        generation=generation,
        knowledge_record_count=len(existing_knowledge),
        memory_record_count=len(memory_records),
    )


def find_hybrid_long_term_memories(
    memory_repository: LongTermMemoryRepository,
    hybrid_retriever: HybridRetriever,
    *,
    scope_keys: tuple[str, ...],
    query: str,
    limit: int,
) -> list[LongTermMemoryEntry]:
    """混合排序后再与事实源逐条核对，索引陈旧时不会暴露已删除或跨域内容。"""

    allowed_scope_keys = _unique_texts(scope_keys)
    if not allowed_scope_keys or limit <= 0:
        return []
    official_entries = memory_repository.find_memories(
        scope_keys=allowed_scope_keys,
        query="",
        limit=None,
    )
    official_by_id = {entry.entry_id: entry for entry in official_entries}

    try:
        hits = hybrid_retriever.retrieve(
            RetrievalQuery(
                text=query,
                allowed_scope_keys=allowed_scope_keys,
                corpus_types=(CORPUS_TYPE_MEMORY,),
                limit=limit,
                candidate_limit=max(limit, limit * 4),
            )
        )
    except Exception:
        hits = []

    ranked_hits: list[tuple[float, LongTermMemoryEntry]] = []
    ranked_ids: set[str] = set()
    for hit in hits:
        record = hit.record
        entry_id = _entry_id_from_record_id(record.record_id)
        entry = official_by_id.get(entry_id)
        if (
            entry is None
            or entry.entry_id in ranked_ids
            or not _record_matches_memory_entry(record, entry)
        ):
            continue
        ranked_hits.append((_weighted_memory_hit_score(hit.score, entry), entry))
        ranked_ids.add(entry.entry_id)

    ranked_hits.sort(
        key=lambda item: (item[0], item[1].updated_at, item[1].entry_id),
        reverse=True,
    )
    selected: list[LongTermMemoryEntry] = []
    selected_ids: set[str] = set()
    for _score, entry in ranked_hits:
        selected.append(entry)
        selected_ids.add(entry.entry_id)
        if len(selected) >= limit:
            return selected

    # 索引尚未同步或部分失败时，以事实仓储的词法结果补足，不丢失正式记忆。
    lexical_entries = memory_repository.find_memories(
        scope_keys=allowed_scope_keys,
        query=query,
        limit=limit,
    )
    for entry in lexical_entries:
        if entry.entry_id in selected_ids:
            continue
        selected.append(entry)
        selected_ids.add(entry.entry_id)
        if len(selected) >= limit:
            break
    return selected


def _weighted_memory_hit_score(score: float, entry: LongTermMemoryEntry) -> float:
    importance_weight = 1.0 + min(max(entry.importance, 0.0), 5.0) * 0.1
    confidence_weight = max(0.1, min(entry.confidence, 1.0))
    return float(score) * importance_weight * confidence_weight


def build_long_term_memory_repository(config: AiConfig) -> LongTermMemoryRepository:
    if config.long_term_memory_backend == "sqlite":
        return SqliteLongTermMemoryRepository(
            LazySqliteMemoryConnectionFactory(
                SqliteMemoryConnectionSettings.from_ai_config(config)
            )
        )
    return JsonLongTermMemoryRepository(config.long_term_memory_path)


def list_official_long_term_memories(
    repository: LongTermMemoryRepository,
) -> list[LongTermMemoryEntry]:
    scope_keys = repository.list_memory_scope_keys()
    if not scope_keys:
        return []
    return repository.find_memories(
        scope_keys=scope_keys,
        query="",
        limit=None,
    )


def memory_entry_to_record(entry: LongTermMemoryEntry) -> RetrievalRecord:
    return RetrievalRecord(
        record_id=_memory_record_id(entry.entry_id),
        corpus_type=CORPUS_TYPE_MEMORY,
        scope_key=entry.scope_key,
        content=entry.content,
        content_hash=entry.content_hash,
        lexical_text=build_retrieval_lexical_text(entry.content),
        metadata={
            "entry_id": entry.entry_id,
            "category": entry.category,
            "tags": list(entry.tags),
            "visibility": entry.visibility,
            "importance": entry.importance,
            "confidence": entry.confidence,
            "polarity": entry.polarity,
            "expires_at": entry.expires_at,
            "supersedes_entry_id": entry.supersedes_entry_id,
        },
        updated_at=entry.updated_at,
    )


def _mark_entries(
    repository: LongTermMemoryRepository,
    entries: list[LongTermMemoryEntry],
    status: str,
) -> None:
    for entry in entries:
        repository.set_memory_index_status(entry.entry_id, status)


def _same_memory_record(first: RetrievalRecord, second: RetrievalRecord) -> bool:
    return (
        first.corpus_type == CORPUS_TYPE_MEMORY
        and first.record_id == second.record_id
        and first.scope_key == second.scope_key
        and first.content_hash == second.content_hash
        and first.content == second.content
        and first.metadata == second.metadata
    )


def _record_matches_memory_entry(
    record: RetrievalRecord,
    entry: LongTermMemoryEntry,
) -> bool:
    return _same_memory_record(record, memory_entry_to_record(entry))


def _memory_record_id(entry_id: str) -> str:
    return f"memory:{str(entry_id).strip()}"


def _entry_id_from_record_id(record_id: str) -> str:
    prefix = "memory:"
    normalized = str(record_id).strip()
    return normalized[len(prefix) :] if normalized.startswith(prefix) else ""


def _unique_texts(values: tuple[str, ...]) -> tuple[str, ...]:
    normalized: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value).strip()
        if text and text not in seen:
            normalized.append(text)
            seen.add(text)
    return tuple(normalized)
