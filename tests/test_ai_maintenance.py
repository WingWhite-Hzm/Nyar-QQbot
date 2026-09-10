import tempfile
import unittest
from pathlib import Path

from nyar_bot.ai.maintenance import (
    MemoryMaintenanceService,
    MemoryMaintenanceStateStore,
)
from nyar_bot.ai.long_term_memory import LongTermMemoryCandidateReviewer
from nyar_bot.ai.long_term_memory import LongTermMemoryCompactionResult
from nyar_bot.ai.memory_extraction import ModelMemoryExtractionResult
from nyar_bot.ai.memory_rag import LongTermMemorySyncResult
from nyar_bot.ai.memory import (
    SensoryMemoryStore,
    ShortTermMemoryStore,
    build_sensory_memory_store,
    build_short_term_memory_store,
)
from nyar_bot.ai.memory_repository import (
    JsonLongTermMemoryCandidateRepository,
    JsonLongTermMemoryRepository,
    LazySqliteMemoryConnectionFactory,
    LongTermMemoryCandidate,
    SqliteLongTermMemoryCandidateRepository,
    SqliteLongTermMemoryRepository,
    SqliteMaintenanceStateRepository,
    SqliteMemoryConnectionSettings,
)
from nyar_bot.config import AiConfig
from nyar_bot.core.context import MessageContext


def make_context(content: str, message_id: str) -> MessageContext:
    return MessageContext(
        chat_type="group",
        event_type="test",
        chat_id="group-1",
        group_id="group-1",
        user_id="user-1",
        content=content,
        clean_content=content,
        message_id=message_id,
        timestamp=f"2026-07-10T12:00:0{message_id[-1]}",
    )


def make_private_context(content: str, message_id: str) -> MessageContext:
    return MessageContext(
        chat_type="private",
        event_type="test",
        chat_id="user-1",
        private_id="user-1",
        user_id="user-1",
        content=content,
        clean_content=content,
        message_id=message_id,
        timestamp=f"2026-07-10T12:00:0{message_id[-1]}",
    )


class FakeMemoryExtractor:
    def __init__(self, result: ModelMemoryExtractionResult):
        self.result = result
        self.calls = []

    def extract(self, records):
        self.calls.append(records)
        return self.result


class FakeLongTermCompactor:
    def __init__(self, result: LongTermMemoryCompactionResult):
        self.result = result
        self.scope_keys = []

    def run_once(self, *, scope_keys):
        self.scope_keys.append(scope_keys)
        return self.result


class FakeLongTermIndexSyncer:
    def __init__(self, result: LongTermMemorySyncResult):
        self.result = result
        self.calls = 0

    def sync(self):
        self.calls += 1
        return self.result


class MemoryMaintenanceServiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)
        self.sensory_store = SensoryMemoryStore(
            self.directory / "sensory.json",
            max_entries=20,
            max_chars=4000,
        )
        self.short_term_store = ShortTermMemoryStore(
            self.directory / "short.json",
            max_entries=20,
            max_chars=4000,
        )
        self.state_store = MemoryMaintenanceStateStore(
            self.directory / "maintenance_state.json",
        )
        self.candidate_repository = JsonLongTermMemoryCandidateRepository(
            self.directory / "long_term_candidates.json",
        )
        self.long_term_memory_repository = JsonLongTermMemoryRepository(
            self.directory / "long_term_memory.json",
        )

    def tearDown(self):
        self.temp_directory.cleanup()

    def make_service(self, **overrides) -> MemoryMaintenanceService:
        values = {
            "sensory_store": self.sensory_store,
            "short_term_store": self.short_term_store,
            "state_store": self.state_store,
            "interval_seconds": 1,
            "idle_seconds": 0,
            "batch_entries": 10,
            "min_entries": 2,
            "summary_max_chars": 600,
        }
        values.update(overrides)
        return MemoryMaintenanceService(**values)

    def test_state_store_can_use_sqlite_repository(self):
        factory = LazySqliteMemoryConnectionFactory(
            SqliteMemoryConnectionSettings(
                database_path=self.directory / "memory.sqlite3"
            )
        )
        state_store = MemoryMaintenanceStateStore(
            self.directory / "unused_state.json",
            repository=SqliteMaintenanceStateRepository(factory),
        )

        state_store.save_processed_keys({"key-1", "key-2"}, processed_count=2)

        self.assertEqual(state_store.load_processed_keys(), {"key-1", "key-2"})
        self.assertFalse((self.directory / "unused_state.json").exists())

    def test_run_once_can_use_sqlite_memory_stack(self):
        config = AiConfig(
            rolling_memory_backend="sqlite",
            long_term_memory_backend="sqlite",
            memory_sqlite_path=str(self.directory / "memory.sqlite3"),
            sensory_memory_path=str(self.directory / "unused_sensory.json"),
            short_term_memory_path=str(self.directory / "unused_short.json"),
            long_term_memory_path=str(self.directory / "unused_long.json"),
            long_term_memory_candidate_path=str(self.directory / "unused_candidates.json"),
            memory_maintenance_state_path=str(self.directory / "unused_state.json"),
        )
        factory = LazySqliteMemoryConnectionFactory(
            SqliteMemoryConnectionSettings.from_ai_config(config)
        )
        sensory_store = build_sensory_memory_store(config)
        short_term_store = build_short_term_memory_store(config)
        candidate_repository = SqliteLongTermMemoryCandidateRepository(factory)
        long_term_repository = SqliteLongTermMemoryRepository(factory)
        reviewer = LongTermMemoryCandidateReviewer(
            candidate_repository=candidate_repository,
            memory_repository=long_term_repository,
        )
        state_store = MemoryMaintenanceStateStore(
            config.memory_maintenance_state_path,
            repository=SqliteMaintenanceStateRepository(factory),
        )
        sensory_store.append_context(make_context("请记住本群偏好调查线索", "m1"))
        sensory_store.append_context(make_context("second sensory", "m2"))
        service = self.make_service(
            sensory_store=sensory_store,
            short_term_store=short_term_store,
            state_store=state_store,
            candidate_repository=candidate_repository,
            candidate_reviewer=reviewer,
        )

        result = service.run_once()

        self.assertTrue(result.summary_written)
        self.assertEqual(result.accepted_candidate_count, 1)
        self.assertIn("后台整理的感觉记忆摘要", short_term_store.recent()[0]["content"])
        self.assertIn(
            "请记住本群偏好调查线索",
            long_term_repository.get_memory("group:group-1"),
        )
        processed_keys = state_store.load_processed_keys()
        self.assertEqual(len(processed_keys), 2)
        self.assertTrue(any("|m1|" in key for key in processed_keys))
        self.assertTrue(any("|m2|" in key for key in processed_keys))
        self.assertFalse((self.directory / "unused_sensory.json").exists())
        self.assertFalse((self.directory / "unused_short.json").exists())
        self.assertFalse((self.directory / "unused_candidates.json").exists())
        self.assertFalse((self.directory / "unused_state.json").exists())

    def test_run_once_summarizes_new_sensory_memory(self):
        self.sensory_store.append_context(make_context("first sensory", "m1"))
        self.sensory_store.append_context(make_context("second sensory", "m2"))
        service = self.make_service()

        result = service.run_once()

        self.assertTrue(result.summary_written)
        self.assertEqual(result.processed_count, 2)
        entries = self.short_term_store.recent()
        self.assertEqual(entries[0]["role"], "summary")
        self.assertIn("后台整理的感觉记忆摘要", entries[0]["content"])
        self.assertIn("first sensory", entries[0]["content"])
        self.assertIn("second sensory", entries[0]["content"])

    def test_run_once_writes_structured_long_term_candidates(self):
        self.sensory_store.append_context(
            make_context("请记住本群偏好调查线索", "m1")
        )
        self.sensory_store.append_context(make_context("second sensory", "m2"))
        service = self.make_service(candidate_repository=self.candidate_repository)

        result = service.run_once()

        candidates = self.candidate_repository.list_candidates()
        self.assertEqual(result.candidate_count, 1)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].scope_key, "group:group-1")
        self.assertEqual(candidates[0].content, "请记住本群偏好调查线索")
        self.assertEqual(candidates[0].category, "group_preference")
        self.assertIn("偏好", candidates[0].tags)
        self.assertEqual(candidates[0].visibility, "local")
        self.assertEqual(candidates[0].source_type, "sensory_memory")

    def test_run_once_can_review_long_term_candidates(self):
        self.sensory_store.append_context(
            make_context("请记住本群偏好调查线索", "m1")
        )
        self.sensory_store.append_context(make_context("second sensory", "m2"))
        reviewer = LongTermMemoryCandidateReviewer(
            candidate_repository=self.candidate_repository,
            memory_repository=self.long_term_memory_repository,
        )
        service = self.make_service(
            candidate_repository=self.candidate_repository,
            candidate_reviewer=reviewer,
        )

        result = service.run_once()

        self.assertEqual(result.candidate_count, 1)
        self.assertEqual(result.reviewed_candidate_count, 1)
        self.assertEqual(result.accepted_candidate_count, 1)
        self.assertIn(
            "请记住本群偏好调查线索",
            self.long_term_memory_repository.get_memory("group:group-1"),
        )
        self.assertEqual(
            self.candidate_repository.list_candidates(status=None)[0].status,
            "accepted",
        )

    def test_run_once_audits_forget_request_without_deleting_memory(self):
        self.long_term_memory_repository.set_memory(
            "group:group-1",
            "本群偏好海边模组",
        )
        self.sensory_store.append_context(
            make_context("请忘记之前记住的海边模组偏好", "m1")
        )
        self.sensory_store.append_context(make_context("second sensory", "m2"))
        reviewer = LongTermMemoryCandidateReviewer(
            candidate_repository=self.candidate_repository,
            memory_repository=self.long_term_memory_repository,
        )
        service = self.make_service(
            candidate_repository=self.candidate_repository,
            candidate_reviewer=reviewer,
        )

        result = service.run_once()
        candidate = self.candidate_repository.list_candidates(status=None)[0]

        self.assertEqual(result.candidate_count, 1)
        self.assertEqual(result.needs_review_candidate_count, 1)
        self.assertEqual(candidate.action, "forget_request")
        self.assertEqual(candidate.status, "needs_review")
        self.assertEqual(
            self.long_term_memory_repository.get_memory("group:group-1"),
            "本群偏好海边模组",
        )

    def test_run_once_can_use_model_extraction_result(self):
        self.sensory_store.append_context(
            make_context("请记住本群偏好调查线索", "m1")
        )
        self.sensory_store.append_context(make_context("second sensory", "m2"))
        extractor = FakeMemoryExtractor(
            ModelMemoryExtractionResult(
                summary="模型摘要：本群提到了调查偏好。",
                candidates=(
                    LongTermMemoryCandidate(
                        scope_key="group:group-1",
                        content="请记住本群偏好调查线索",
                        category="group_preference",
                        source_type="model_memory_extraction",
                        source_key="model-source-1",
                    ),
                ),
            )
        )
        service = self.make_service(
            candidate_repository=self.candidate_repository,
            memory_extractor=extractor,
        )

        result = service.run_once()

        candidates = self.candidate_repository.list_candidates()
        entries = self.short_term_store.recent()
        self.assertTrue(result.model_extraction_used)
        self.assertEqual(result.model_candidate_count, 1)
        self.assertEqual(result.candidate_count, 1)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].source_type, "model_memory_extraction")
        self.assertIn("模型辅助整理的感觉记忆摘要", entries[0]["content"])
        self.assertIn("模型摘要：本群提到了调查偏好。", entries[0]["content"])
        self.assertEqual(len(extractor.calls), 1)

    def test_run_once_can_compact_long_term_memory_scopes(self):
        self.sensory_store.append_context(
            make_context("请记住本群偏好调查线索", "m1")
        )
        self.sensory_store.append_context(make_context("second sensory", "m2"))
        compactor = FakeLongTermCompactor(
            LongTermMemoryCompactionResult(
                scanned_scope_count=1,
                compacted_scope_count=1,
                removed_duplicate_count=2,
                summarized_entry_count=3,
            )
        )
        service = self.make_service(
            candidate_repository=self.candidate_repository,
            long_term_compactor=compactor,
        )

        result = service.run_once()

        self.assertEqual(result.compacted_scope_count, 1)
        self.assertEqual(result.removed_duplicate_memory_count, 2)
        self.assertEqual(result.summarized_memory_count, 3)
        self.assertEqual(compactor.scope_keys[0], ("group:group-1",))

    def test_run_once_does_not_write_low_signal_long_term_candidates(self):
        self.sensory_store.append_context(make_context("普通闲聊一", "m1"))
        self.sensory_store.append_context(make_context("普通闲聊二", "m2"))
        service = self.make_service(candidate_repository=self.candidate_repository)

        result = service.run_once()

        self.assertTrue(result.summary_written)
        self.assertEqual(result.candidate_count, 0)
        self.assertEqual(self.candidate_repository.list_candidates(), [])

    def test_run_once_rejects_no_store_but_audits_forget_request(self):
        for index, content in enumerate(
            (
                "不要记住我喜欢海边模组",
                "请忘记之前记住的海边模组偏好",
            ),
            start=1,
        ):
            self.sensory_store.append_context(make_context(content, f"m{index}"))
        service = self.make_service(candidate_repository=self.candidate_repository)

        result = service.run_once()

        self.assertTrue(result.summary_written)
        self.assertEqual(result.candidate_count, 1)
        candidates = self.candidate_repository.list_candidates()
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].action, "forget_request")

    def test_run_once_keeps_negative_preference_candidate(self):
        self.sensory_store.append_context(
            make_context("我不喜欢恐怖图片，请长期记住", "m1")
        )
        self.sensory_store.append_context(make_context("普通聊天", "m2"))
        service = self.make_service(candidate_repository=self.candidate_repository)

        result = service.run_once()

        candidates = self.candidate_repository.list_candidates()
        self.assertEqual(result.candidate_count, 1)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].category, "user_preference")
        self.assertEqual(candidates[0].polarity, "negative")
        self.assertTrue(candidates[0].scope_key.startswith("group_user:"))
        self.assertIn("不喜欢恐怖图片", candidates[0].content)

    def test_run_once_uses_checkpoint_to_avoid_duplicate_summary(self):
        self.sensory_store.append_context(make_context("first sensory", "m1"))
        self.sensory_store.append_context(make_context("second sensory", "m2"))
        service = self.make_service()

        first_result = service.run_once()
        second_result = service.run_once()

        self.assertTrue(first_result.summary_written)
        self.assertFalse(second_result.summary_written)
        self.assertEqual(len(self.short_term_store.recent()), 1)

    def test_idle_cycle_syncs_formal_memory_even_without_new_sensory_records(self):
        syncer = FakeLongTermIndexSyncer(
            LongTermMemorySyncResult(2, 2, 0, 0, 0)
        )
        service = self.make_service(long_term_index_syncer=syncer)

        result = service.run_once()

        self.assertFalse(result.summary_written)
        self.assertEqual(result.indexed_long_term_memory_count, 2)
        self.assertEqual(result.failed_long_term_memory_count, 0)
        self.assertEqual(syncer.calls, 1)

    def test_run_once_does_not_mix_scopes_into_one_summary(self):
        self.sensory_store.append_context(make_context("group sensory", "m1"))
        self.sensory_store.append_context(make_private_context("private sensory", "m2"))
        service = self.make_service()

        result = service.run_once()

        self.assertFalse(result.summary_written)
        self.assertEqual(self.short_term_store.recent(), [])

    async def test_run_once_if_idle_skips_when_recently_active(self):
        self.sensory_store.append_context(make_context("first sensory", "m1"))
        self.sensory_store.append_context(make_context("second sensory", "m2"))
        service = self.make_service(idle_seconds=3600)
        service.mark_activity()

        result = await service.run_once_if_idle()

        self.assertFalse(result.summary_written)
        self.assertEqual(self.short_term_store.recent(), [])


if __name__ == "__main__":
    unittest.main()
