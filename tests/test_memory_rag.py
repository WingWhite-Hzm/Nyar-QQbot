import tempfile
import unittest
import uuid
from dataclasses import replace
from pathlib import Path

from nyar_bot.ai.memory_rag import (
    LongTermMemoryIndexSyncService,
    find_hybrid_long_term_memories,
    memory_entry_to_record,
    rebuild_retrieval_index,
)
from nyar_bot.ai.memory_repository import (
    JsonLongTermMemoryCandidateRepository,
    JsonLongTermMemoryRepository,
    LONG_TERM_INDEX_STATUS_FAILED,
    LONG_TERM_INDEX_STATUS_INDEXED,
    LongTermMemoryCandidate,
    LongTermMemoryEntry,
)
from nyar_bot.ai.retrieval import (
    CORPUS_TYPE_MEMORY,
    LazySqliteRetrievalConnectionFactory,
    ReciprocalRankHybridRetriever,
    RetrievalConnectionSettings,
    RetrievalError,
    RetrievalHit,
    RetrievalRecord,
    SqliteRetrievalIndex,
)


class _FourDimensionProvider:
    dimension = 4
    model_fingerprint = "memory-fake-v1-d4"

    def embed_documents(self, texts):
        return [self._embed(text) for text in texts]

    def embed_query(self, text):
        return self._embed(text)

    @staticmethod
    def _embed(text):
        if "苹果" in str(text):
            return (1.0, 0.0, 0.0, 0.0)
        return (0.0, 1.0, 0.0, 0.0)


class _ThreeDimensionProvider:
    dimension = 3
    model_fingerprint = "memory-fake-v2-d3"

    def embed_documents(self, texts):
        return [(1.0, 0.0, 0.0) for _text in texts]

    def embed_query(self, text):
        return (1.0, 0.0, 0.0)


class _FailingIndex:
    def __init__(self, existing):
        self.existing = list(existing)
        self.deleted_ids = []

    def list_records(self):
        return list(self.existing)

    def delete_records(self, record_ids):
        self.deleted_ids.extend(record_ids)
        return len(self.deleted_ids)

    def upsert_records(self, records):
        raise TimeoutError("embedding timeout")


class _FixedHitRetriever:
    def __init__(self, hits):
        self.hits = list(hits)

    def retrieve(self, query):
        return list(self.hits)


class LongTermMemoryRagTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)
        self.repository = JsonLongTermMemoryRepository(
            self.directory / "long_term.json"
        )
        self.candidate_repository = JsonLongTermMemoryCandidateRepository(
            self.directory / "candidates.json"
        )
        self.factory = LazySqliteRetrievalConnectionFactory(
            RetrievalConnectionSettings(self.directory / "index.sqlite3")
        )
        self.provider = _FourDimensionProvider()
        self.index = SqliteRetrievalIndex(self.factory, self.provider)

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_sync_indexes_only_official_memory_and_second_run_is_unchanged(self):
        self.repository.append_memory_entry(
            LongTermMemoryEntry("private:user:u1", "用户喜欢苹果")
        )
        self.repository.append_memory_entry(
            LongTermMemoryEntry("group:g1", "本群约定使用苹果作为线索")
        )
        self.repository.append_memory_entry(
            LongTermMemoryEntry(
                "group:g1",
                "误放在群域的私密记忆",
                visibility="private_only",
            )
        )
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="private:user:u1",
                    content="尚未审核的苹果候选",
                )
            ]
        )
        service = LongTermMemoryIndexSyncService(self.repository, self.index)

        first = service.sync()
        second = service.sync()

        self.assertEqual(first.indexed_count, 2)
        self.assertEqual(first.failed_count, 0)
        self.assertEqual(second.indexed_count, 0)
        self.assertEqual(second.unchanged_count, 2)
        records = self.index.list_records()
        self.assertEqual(len(records), 2)
        self.assertFalse(any("尚未审核" in record.content for record in records))
        all_entries = [
            entry
            for scope in self.repository.list_memory_scope_keys()
            for entry in self.repository.list_memory_entries(scope)
        ]
        indexed_statuses = {
            entry.index_status
            for entry in all_entries
            if entry.visibility != "private_only"
        }
        self.assertEqual(indexed_statuses, {LONG_TERM_INDEX_STATUS_INDEXED})
        self.assertFalse(any("私密记忆" in record.content for record in records))

    def test_hybrid_read_rechecks_scope_hash_and_deleted_fact(self):
        self.repository.append_memory_entry(
            LongTermMemoryEntry("private:user:u1", "用户喜欢苹果")
        )
        self.repository.append_memory_entry(
            LongTermMemoryEntry("group:g1", "群内苹果秘密")
        )
        LongTermMemoryIndexSyncService(self.repository, self.index).sync()
        retriever = ReciprocalRankHybridRetriever(self.index, self.provider)

        private_hits = find_hybrid_long_term_memories(
            self.repository,
            retriever,
            scope_keys=("private:user:u1",),
            query="苹果",
            limit=5,
        )
        self.assertEqual([entry.content for entry in private_hits], ["用户喜欢苹果"])

        # 事实源删除后即使尚未同步，旧索引记录也不能继续进入 Prompt。
        self.repository.replace_memory_entries("private:user:u1", [])
        stale_hits = find_hybrid_long_term_memories(
            self.repository,
            retriever,
            scope_keys=("private:user:u1",),
            query="苹果",
            limit=5,
        )
        self.assertEqual(stale_hits, [])

    def test_sync_updates_metadata_and_removes_expired_memory(self):
        self.repository.append_memory_entry(
            LongTermMemoryEntry(
                "global",
                "带生命周期的苹果偏好",
                confidence=0.9,
                polarity="positive",
                expires_at="2999-01-01T00:00:00Z",
            )
        )
        service = LongTermMemoryIndexSyncService(self.repository, self.index)
        service.sync()
        entry = self.repository.list_memory_entries("global")[0]

        self.repository.replace_memory_entries(
            "global",
            [replace(entry, confidence=0.4)],
        )
        metadata_result = service.sync()
        indexed = self.index.list_records()[0]

        self.assertEqual(metadata_result.indexed_count, 1)
        self.assertEqual(indexed.metadata["confidence"], 0.4)

        refreshed = self.repository.list_memory_entries("global")[0]
        self.repository.replace_memory_entries(
            "global",
            [replace(refreshed, expires_at="2000-01-01T00:00:00Z")],
        )
        expiry_result = service.sync()

        self.assertEqual(expiry_result.deleted_count, 1)
        self.assertEqual(self.index.list_records(), [])

    def test_hybrid_results_are_reranked_by_confidence_and_importance(self):
        self.repository.append_memory_entry(
            LongTermMemoryEntry(
                "global",
                "低置信度苹果猜测",
                importance=5.0,
                confidence=0.1,
            )
        )
        self.repository.append_memory_entry(
            LongTermMemoryEntry(
                "global",
                "高置信度苹果事实",
                importance=1.0,
                confidence=1.0,
            )
        )
        entries = self.repository.list_memory_entries("global")
        low_confidence, high_confidence = entries
        retriever = _FixedHitRetriever(
            [
                RetrievalHit(memory_entry_to_record(low_confidence), score=0.02),
                RetrievalHit(memory_entry_to_record(high_confidence), score=0.019),
            ]
        )

        selected = find_hybrid_long_term_memories(
            self.repository,
            retriever,
            scope_keys=("global",),
            query="苹果",
            limit=1,
        )

        self.assertEqual([entry.content for entry in selected], ["高置信度苹果事实"])

    def test_scope_change_is_deleted_before_embedding_failure(self):
        entry_id = str(uuid.uuid4())
        self.repository.append_memory_entry(
            LongTermMemoryEntry(
                "private:user:u1",
                "迁移后的正式记忆",
                entry_id=entry_id,
            )
        )
        old_record = RetrievalRecord(
            record_id=f"memory:{entry_id}",
            corpus_type=CORPUS_TYPE_MEMORY,
            scope_key="group:g1",
            content="旧作用域内容",
            content_hash="old",
        )
        failing_index = _FailingIndex([old_record])

        result = LongTermMemoryIndexSyncService(
            self.repository,
            failing_index,
        ).sync()

        self.assertEqual(failing_index.deleted_ids, [f"memory:{entry_id}"])
        self.assertEqual(result.failed_count, 1)
        self.assertIn("timeout", result.error)
        entry = self.repository.list_memory_entries("private:user:u1")[0]
        self.assertEqual(entry.index_status, LONG_TERM_INDEX_STATUS_FAILED)

    def test_model_dimension_upgrade_rebuilds_generation_atomically(self):
        self.repository.append_memory_entry(
            LongTermMemoryEntry("global", "苹果全局资料")
        )
        LongTermMemoryIndexSyncService(self.repository, self.index).sync()
        old_generation = self.index.active_generation()
        upgraded_index = SqliteRetrievalIndex(
            self.factory,
            _ThreeDimensionProvider(),
        )

        result = rebuild_retrieval_index(upgraded_index, self.repository)

        self.assertNotEqual(result.generation.generation_id, old_generation.generation_id)
        self.assertEqual(result.generation.embedding_dimension, 3)
        self.assertEqual(result.memory_record_count, 1)
        self.assertEqual(
            self.repository.list_memory_entries("global")[0].index_status,
            LONG_TERM_INDEX_STATUS_INDEXED,
        )

    def test_rebuild_failure_keeps_previous_generation_active(self):
        class _FailingProvider(_ThreeDimensionProvider):
            model_fingerprint = "memory-failing-v3-d3"

            def embed_documents(self, texts):
                raise RetrievalError("model unavailable")

        self.repository.append_memory_entry(
            LongTermMemoryEntry("global", "旧 generation 仍需可用")
        )
        LongTermMemoryIndexSyncService(self.repository, self.index).sync()
        old_generation = self.index.active_generation()
        failing_index = SqliteRetrievalIndex(self.factory, _FailingProvider())

        with self.assertRaisesRegex(RetrievalError, "model unavailable"):
            rebuild_retrieval_index(failing_index, self.repository)

        current = self.index.active_generation()
        self.assertEqual(current.generation_id, old_generation.generation_id)
        self.assertEqual(
            self.repository.list_memory_entries("global")[0].index_status,
            LONG_TERM_INDEX_STATUS_FAILED,
        )


if __name__ == "__main__":
    unittest.main()
