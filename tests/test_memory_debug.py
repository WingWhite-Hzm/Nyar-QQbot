import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nyar_bot.ai.memory_debug import (
    MemoryDebugService,
    build_memory_debug_service,
)
from nyar_bot.ai.memory_repository import (
    JsonLongTermMemoryCandidateRepository,
    JsonLongTermMemoryRepository,
    JsonRollingMemoryRepository,
    LazySqliteMemoryConnectionFactory,
    LongTermMemoryCandidate,
    LongTermMemoryEntry,
    MemoryRepositoryError,
    SqliteLongTermMemoryCandidateRepository,
    SqliteLongTermMemoryRepository,
    SqliteMemoryConnectionSettings,
)
from nyar_bot.config import AiConfig


class MemoryDebugServiceTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)
        self.memory_repository = JsonLongTermMemoryRepository(
            self.directory / "long_term.json"
        )
        self.candidate_repository = JsonLongTermMemoryCandidateRepository(
            self.directory / "candidates.json"
        )
        self.sensory_repository = JsonRollingMemoryRepository(
            self.directory / "sensory.json"
        )
        self.short_term_repository = JsonRollingMemoryRepository(
            self.directory / "short_term.json"
        )
        self.service = MemoryDebugService(
            long_term_repository=self.memory_repository,
            candidate_repository=self.candidate_repository,
            sensory_repository=self.sensory_repository,
            short_term_repository=self.short_term_repository,
        )

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_lists_long_term_scope_summaries(self):
        self.memory_repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="本群长期设定",
                category="group_setting",
            )
        )
        self.memory_repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="private:user-1",
                content="私聊长期偏好",
                category="user_preference",
            )
        )

        summaries = self.service.list_long_term_scopes()

        self.assertEqual(
            [summary.scope_key for summary in summaries],
            ["group:group-1", "private:user-1"],
        )
        self.assertEqual(summaries[0].entry_count, 1)
        self.assertEqual(summaries[0].categories, ("group_setting",))

    def test_reads_single_long_term_scope_snapshot(self):
        self.memory_repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="本群长期设定",
                category="group_setting",
            )
        )

        snapshot = self.service.get_long_term_scope("group:group-1")

        self.assertEqual(snapshot.scope_key, "group:group-1")
        self.assertEqual(snapshot.entries[0].content, "本群长期设定")
        self.assertEqual(snapshot.char_count, len("本群长期设定"))

    def test_lists_rolling_memory_scopes_by_layer(self):
        self.sensory_repository.append_many(
            [
                {
                    "role": "user",
                    "content": "群里的感觉记忆",
                    "scope_key": "group:group-1",
                    "scope_keys": ["group:group-1", "group_user:group-1:user-1"],
                    "timestamp": "2026-07-12T01:00:00+00:00",
                },
                {
                    "role": "user",
                    "content": "私聊感觉记忆",
                    "scope_key": "private:user:user-2",
                    "scope_keys": ["private:user:user-2"],
                    "timestamp": "2026-07-12T02:00:00+00:00",
                },
            ],
            trim=lambda records: records,
        )

        summaries = self.service.list_rolling_memory_scopes("sensory")
        summary_by_scope = {summary.scope_key: summary for summary in summaries}

        self.assertEqual(summary_by_scope["group:group-1"].record_count, 1)
        self.assertEqual(summary_by_scope["group_user:group-1:user-1"].record_count, 1)
        self.assertEqual(summary_by_scope["private:user:user-2"].char_count, len("私聊感觉记忆"))
        self.assertEqual(
            summary_by_scope["private:user:user-2"].latest_timestamp,
            "2026-07-12T02:00:00+00:00",
        )

    def test_short_alias_lists_short_term_rolling_memory(self):
        self.short_term_repository.append_many(
            [
                {
                    "role": "assistant",
                    "content": "短时摘要",
                    "scope_key": "group:group-1",
                    "scope_keys": ["group:group-1"],
                    "timestamp": "2026-07-12T03:00:00+00:00",
                }
            ],
            trim=lambda records: records,
        )

        summaries = self.service.list_rolling_memory_scopes("short")

        self.assertEqual(summaries[0].layer, "short_term")
        self.assertEqual(summaries[0].scope_key, "group:group-1")

    def test_reads_rolling_memory_scope_with_limit(self):
        self.sensory_repository.append_many(
            [
                {
                    "role": "user",
                    "content": "较早记录",
                    "scope_key": "group:group-1",
                    "scope_keys": ["group:group-1"],
                    "timestamp": "2026-07-12T01:00:00+00:00",
                },
                {
                    "role": "event",
                    "content": "较新记录",
                    "scope_key": "group:group-1",
                    "scope_keys": ["group:group-1"],
                    "timestamp": "2026-07-12T02:00:00+00:00",
                },
            ],
            trim=lambda records: records,
        )

        snapshot = self.service.get_rolling_memory_scope(
            "sensory",
            "group:group-1",
            limit=1,
        )

        self.assertEqual(snapshot.total_count, 2)
        self.assertEqual(len(snapshot.records), 1)
        self.assertEqual(snapshot.records[0]["content"], "较新记录")

    def test_clears_rolling_memory_scope(self):
        self.sensory_repository.append_many(
            [
                {
                    "role": "user",
                    "content": "要清空的群成员记录",
                    "scope_key": "group:group-1",
                    "scope_keys": ["group:group-1", "group_user:group-1:user-1"],
                    "timestamp": "2026-07-12T01:00:00+00:00",
                },
                {
                    "role": "user",
                    "content": "保留的其它群记录",
                    "scope_key": "group:group-2",
                    "scope_keys": ["group:group-2"],
                    "timestamp": "2026-07-12T02:00:00+00:00",
                },
            ],
            trim=lambda records: records,
        )

        result = self.service.clear_rolling_memory_scope(
            "sensory",
            "group_user:group-1:user-1",
        )

        remaining_records = self.sensory_repository.list_records()
        self.assertEqual(result.removed_count, 1)
        self.assertEqual(result.kept_count, 1)
        self.assertEqual(remaining_records[0]["content"], "保留的其它群记录")

    def test_lists_candidates_by_status(self):
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="待审核候选",
                    status="pending",
                    source_key="source-1",
                ),
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="已接收候选",
                    status="accepted",
                    source_key="source-2",
                ),
            ]
        )

        pending_candidates = self.service.list_long_term_candidates(status="pending")
        all_candidates = self.service.list_long_term_candidates(status=None)

        self.assertEqual(len(pending_candidates), 1)
        self.assertEqual(pending_candidates[0].content, "待审核候选")
        self.assertEqual(len(all_candidates), 2)

    def test_lists_candidate_views_with_stable_ids_and_filters(self):
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="本群调查偏好",
                    category="group_preference",
                    tags=("偏好",),
                    source_key="source-1",
                ),
                LongTermMemoryCandidate(
                    scope_key="group:group-2",
                    content="其他群记录",
                    source_key="source-2",
                ),
            ]
        )

        first_views = self.service.list_long_term_candidate_views(query="调查")
        second_views = self.service.list_long_term_candidate_views(query="偏好")

        self.assertEqual(len(first_views), 1)
        self.assertEqual(first_views[0].index, 1)
        self.assertEqual(first_views[0].candidate.content, "本群调查偏好")
        self.assertEqual(first_views[0].candidate_id, second_views[0].candidate_id)
        self.assertRegex(first_views[0].candidate_id, r"^[0-9a-f]{16}$")

    def test_summarizes_candidate_statuses(self):
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="待审核候选",
                    status="pending",
                    source_key="source-1",
                ),
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="人工确认候选",
                    status="needs_review",
                    source_key="source-2",
                ),
            ]
        )

        summaries = self.service.summarize_long_term_candidates()

        self.assertEqual(
            [(summary.status, summary.count) for summary in summaries],
            [("pending", 1), ("needs_review", 1)],
        )

    def test_compaction_preview_does_not_write_back(self):
        self.memory_repository.replace_memory_entries(
            "group:group-1",
            [
                LongTermMemoryEntry(scope_key="group:group-1", content="重复记忆"),
                LongTermMemoryEntry(scope_key="group:group-1", content="重复记忆"),
            ],
        )

        preview = self.service.preview_long_term_compaction("group:group-1")
        entries = self.memory_repository.list_memory_entries("group:group-1")

        self.assertTrue(preview.changed)
        self.assertEqual(preview.removed_duplicate_count, 1)
        self.assertEqual(len(preview.compacted_entries), 1)
        self.assertEqual(len(entries), 2)

    def test_previews_candidate_conflicts(self):
        self.memory_repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="本群调查方向是古堡",
                category="group_setting",
            )
        )
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="本群调查方向改为海边",
                    category="group_setting",
                    source_key="source-1",
                )
            ]
        )

        previews = self.service.preview_candidate_conflicts()

        self.assertEqual(len(previews), 1)
        self.assertEqual(previews[0].candidate.content, "本群调查方向改为海边")
        self.assertEqual(
            previews[0].conflicts[0].existing_content,
            "本群调查方向是古堡",
        )

    def test_previews_candidate_review_decisions_without_writing(self):
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="本群偏好调查线索",
                    category="group_preference",
                    source_key="source-1",
                )
            ]
        )

        decisions = self.service.preview_candidate_review_decisions()
        candidates = self.candidate_repository.list_candidates(status=None)

        self.assertEqual(len(decisions), 1)
        self.assertEqual(decisions[0].status, "accepted")
        self.assertEqual(decisions[0].suggested_action, "promote_to_long_term")
        self.assertEqual(candidates[0].status, "pending")
        self.assertEqual(self.memory_repository.get_memory("group:group-1"), "")

    def test_applies_candidate_review_decisions(self):
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="本群偏好调查线索",
                    category="group_preference",
                    source_key="source-1",
                )
            ]
        )

        result = self.service.apply_candidate_reviews(limit=10)

        candidates = self.candidate_repository.list_candidates(status=None)
        self.assertEqual(result.accepted_count, 1)
        self.assertEqual(candidates[0].status, "accepted")
        self.assertIn(
            "本群偏好调查线索",
            self.memory_repository.get_memory("group:group-1"),
        )

    def test_sets_candidate_status_by_index(self):
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="待拒绝候选",
                    source_key="source-1",
                )
            ]
        )

        result = self.service.set_candidate_status_by_index(
            index=1,
            new_status="rejected",
        )

        candidate = self.candidate_repository.list_candidates(status=None)[0]
        self.assertTrue(result.updated)
        self.assertEqual(result.old_status, "pending")
        self.assertEqual(result.new_status, "rejected")
        self.assertEqual(candidate.status, "rejected")

    def test_sets_candidate_status_by_id(self):
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="按 ID 拒绝候选",
                    source_key="source-1",
                )
            ]
        )
        candidate_id = self.service.list_long_term_candidate_views()[0].candidate_id

        result = self.service.set_candidate_status_by_id(
            candidate_id=candidate_id,
            new_status="rejected",
        )

        candidate = self.candidate_repository.list_candidates(status=None)[0]
        self.assertTrue(result.updated)
        self.assertEqual(candidate.status, "rejected")

    def test_promotes_candidate_by_index(self):
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="人工接收候选",
                    status="needs_review",
                    source_key="source-1",
                )
            ]
        )

        result = self.service.promote_candidate_by_index(index=1)

        candidate = self.candidate_repository.list_candidates(status=None)[0]
        self.assertTrue(result.promoted)
        self.assertTrue(result.updated)
        self.assertEqual(candidate.status, "accepted")
        self.assertIn(
            "人工接收候选",
            self.memory_repository.get_memory("group:group-1"),
        )

    def test_promotes_candidate_by_id(self):
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="按 ID 接收候选",
                    status="needs_review",
                    source_key="source-1",
                )
            ]
        )
        candidate_id = self.service.list_long_term_candidate_views(
            status="needs_review"
        )[0].candidate_id

        result = self.service.promote_candidate_by_id(candidate_id=candidate_id)

        candidate = self.candidate_repository.list_candidates(status=None)[0]
        self.assertTrue(result.promoted)
        self.assertEqual(candidate.status, "accepted")
        self.assertIn(
            "按 ID 接收候选",
            self.memory_repository.get_memory("group:group-1"),
        )

    def test_does_not_manually_promote_forget_request(self):
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="请忘记本群偏好海边模组",
                    action="forget_request",
                    status="needs_review",
                    source_key="source-forget",
                )
            ]
        )
        candidate_id = self.service.list_long_term_candidate_views(
            status="needs_review"
        )[0].candidate_id

        with self.assertRaises(ValueError):
            self.service.promote_candidate_by_id(candidate_id=candidate_id)

        self.assertEqual(
            self.memory_repository.get_memory("group:group-1"),
            "",
        )

    def test_resolves_forget_request_with_audited_exact_target(self):
        self.memory_repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="本群偏好海边模组",
            )
        )
        target = self.memory_repository.list_memory_entries("group:group-1")[0]
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="请忘记本群偏好海边模组",
                    action="forget_request",
                    status="needs_review",
                    source_key="source-forget",
                )
            ]
        )
        candidate_id = self.service.list_long_term_candidate_views(
            status="needs_review"
        )[0].candidate_id

        result = self.service.resolve_candidate_by_id(
            candidate_id=candidate_id,
            target_entry_id=target.entry_id,
        )
        audited = self.candidate_repository.list_candidates(status=None)[0]

        self.assertTrue(result.applied)
        self.assertEqual(result.action, "forget_request")
        self.assertEqual(
            self.memory_repository.list_memory_entries("group:group-1"),
            [],
        )
        self.assertEqual(audited.status, "resolved")
        self.assertEqual(audited.resolution_target_entry_id, target.entry_id)
        self.assertEqual(audited.resolution_before_content, target.content)
        self.assertEqual(audited.resolution_after_content, "")
        self.assertTrue(audited.resolved_at)

    def test_resolves_supersede_request_and_links_replacement(self):
        self.memory_repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="本群调查地点是古堡",
                category="group_setting",
            )
        )
        target = self.memory_repository.list_memory_entries("group:group-1")[0]
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="本群调查地点改为海边",
                    action="supersede",
                    category="group_setting",
                    status="needs_review",
                    source_key="source-supersede",
                )
            ]
        )
        candidate_id = self.service.list_long_term_candidate_views(
            status="needs_review"
        )[0].candidate_id

        result = self.service.resolve_candidate_by_id(
            candidate_id=candidate_id,
            target_entry_id=target.entry_id,
            replacement_content="本群调查地点是海边",
        )
        entries = self.memory_repository.list_memory_entries("group:group-1")

        self.assertTrue(result.applied)
        self.assertEqual(result.action, "supersede")
        self.assertEqual([entry.content for entry in entries], ["本群调查地点是海边"])
        self.assertEqual(entries[0].supersedes_entry_id, target.entry_id)

    def test_resolution_rejects_target_from_another_scope(self):
        self.memory_repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-2",
                content="另一个群的正式记忆",
            )
        )
        other_target = self.memory_repository.list_memory_entries("group:group-2")[0]
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="请忘记某项记忆",
                    action="forget_request",
                    status="needs_review",
                    source_key="source-cross-scope",
                )
            ]
        )
        candidate_id = self.service.list_long_term_candidate_views(
            status="needs_review"
        )[0].candidate_id

        with self.assertRaisesRegex(ValueError, "拒绝跨域"):
            self.service.resolve_candidate_by_id(
                candidate_id=candidate_id,
                target_entry_id=other_target.entry_id,
            )

        self.assertEqual(
            self.memory_repository.get_memory("group:group-2"),
            "另一个群的正式记忆",
        )

    def test_resolution_failure_is_left_as_auditable_candidate(self):
        self.memory_repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="本群偏好海边模组",
            )
        )
        target = self.memory_repository.list_memory_entries("group:group-1")[0]
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="请忘记本群偏好海边模组",
                    action="forget_request",
                    status="needs_review",
                    source_key="source-failure",
                )
            ]
        )
        candidate_id = self.service.list_long_term_candidate_views(
            status="needs_review"
        )[0].candidate_id

        with patch.object(
            self.memory_repository,
            "replace_memory_entries",
            side_effect=MemoryRepositoryError("write failed"),
        ):
            with self.assertRaisesRegex(MemoryRepositoryError, "write failed"):
                self.service.resolve_candidate_by_id(
                    candidate_id=candidate_id,
                    target_entry_id=target.entry_id,
                )

        audited = self.candidate_repository.list_candidates(status=None)[0]
        self.assertEqual(audited.status, "resolution_failed")
        self.assertEqual(audited.resolution_target_entry_id, target.entry_id)
        self.assertEqual(audited.resolution_before_content, target.content)
        self.assertEqual(
            self.memory_repository.get_memory("group:group-1"),
            target.content,
        )

    def test_supersede_rejects_instruction_as_replacement_content(self):
        self.memory_repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="本群调查地点是古堡",
            )
        )
        target = self.memory_repository.list_memory_entries("group:group-1")[0]
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="本群调查地点改为海边",
                    action="supersede",
                    status="needs_review",
                    source_key="source-directive",
                )
            ]
        )
        candidate_id = self.service.list_long_term_candidate_views(
            status="needs_review"
        )[0].candidate_id

        with self.assertRaisesRegex(ValueError, "可直接保存的陈述"):
            self.service.resolve_candidate_by_id(
                candidate_id=candidate_id,
                target_entry_id=target.entry_id,
                replacement_content="改为海边",
            )

        self.assertEqual(
            self.memory_repository.get_memory("group:group-1"),
            target.content,
        )

    def test_sqlite_resolution_path_forgets_exact_entry(self):
        factory = LazySqliteMemoryConnectionFactory(
            SqliteMemoryConnectionSettings(
                database_path=self.directory / "resolution.sqlite3"
            )
        )
        memory_repository = SqliteLongTermMemoryRepository(factory)
        candidate_repository = SqliteLongTermMemoryCandidateRepository(factory)
        service = MemoryDebugService(
            long_term_repository=memory_repository,
            candidate_repository=candidate_repository,
        )
        memory_repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="SQLite 中的海边偏好",
            )
        )
        target = memory_repository.list_memory_entries("group:group-1")[0]
        candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="请忘记 SQLite 中的海边偏好",
                    action="forget_request",
                    status="needs_review",
                    source_key="sqlite-forget",
                )
            ]
        )
        candidate_id = service.list_long_term_candidate_views(
            status="needs_review"
        )[0].candidate_id

        result = service.resolve_candidate_by_id(
            candidate_id=candidate_id,
            target_entry_id=target.entry_id,
        )

        self.assertTrue(result.applied)
        self.assertEqual(memory_repository.list_memory_entries("group:group-1"), [])
        self.assertEqual(
            candidate_repository.list_candidates(status=None)[0].status,
            "resolved",
        )

    def test_apply_compaction_writes_back(self):
        self.memory_repository.replace_memory_entries(
            "group:group-1",
            [
                LongTermMemoryEntry(scope_key="group:group-1", content="重复记忆"),
                LongTermMemoryEntry(scope_key="group:group-1", content="重复记忆"),
            ],
        )

        result = self.service.apply_long_term_compaction("group:group-1")

        entries = self.memory_repository.list_memory_entries("group:group-1")
        self.assertTrue(result.applied)
        self.assertEqual(result.preview.removed_duplicate_count, 1)
        self.assertEqual(len(entries), 1)

    def test_exports_maintenance_snapshot_for_future_localhost(self):
        self.memory_repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="本群长期设定",
                category="group_setting",
            )
        )
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="导出候选",
                    source_key="source-1",
                )
            ]
        )

        snapshot = self.service.export_snapshot(candidate_status=None)

        self.assertEqual(snapshot.schema_version, 1)
        self.assertTrue(snapshot.generated_at)
        self.assertEqual(snapshot.overview.scopes[0].scope_key, "group:group-1")
        self.assertEqual(snapshot.scopes[0].entries[0].content, "本群长期设定")
        self.assertEqual(snapshot.candidates[0].candidate.content, "导出候选")
        self.assertRegex(snapshot.candidates[0].candidate_id, r"^[0-9a-f]{16}$")

    def test_previews_restore_snapshot_without_writing(self):
        payload = {
            "schema_version": 1,
            "generated_at": "2026-07-12T00:00:00+00:00",
            "scopes": [
                {
                    "scope_key": "group:group-1",
                    "entries": [
                        {
                            "scope_key": "group:group-1",
                            "content": "恢复用长期设定",
                            "category": "group_setting",
                        }
                    ],
                }
            ],
            "candidates": [
                {
                    "candidate": {
                        "scope_key": "group:group-1",
                        "content": "恢复用候选",
                        "source_key": "restore-source",
                    }
                }
            ],
        }

        plan = self.service.preview_restore_snapshot(
            payload,
            include_candidates=True,
        )

        self.assertEqual(plan.scope_count, 1)
        self.assertEqual(plan.memory_entry_count, 1)
        self.assertEqual(plan.candidate_count, 1)
        self.assertEqual(plan.candidate_mode, "append")
        self.assertEqual(self.memory_repository.get_memory("group:group-1"), "")
        self.assertEqual(self.candidate_repository.list_candidates(status=None), [])

    def test_restores_snapshot_scopes_and_appends_candidates(self):
        payload = {
            "snapshot": {
                "schema_version": 1,
                "generated_at": "2026-07-12T00:00:00+00:00",
                "scopes": [
                    {
                        "scope_key": "group:group-1",
                        "entries": [
                            {
                                "scope_key": "group:group-1",
                                "content": "恢复后的长期设定",
                                "category": "group_setting",
                            }
                        ],
                    }
                ],
                "candidates": [
                    {
                        "candidate": {
                            "scope_key": "group:group-1",
                            "content": "恢复后的候选",
                            "source_key": "restore-source",
                        }
                    }
                ],
            }
        }
        self.memory_repository.append_memory_entry(
            LongTermMemoryEntry(scope_key="group:group-1", content="旧设定")
        )

        result = self.service.restore_snapshot(payload, include_candidates=True)

        candidates = self.candidate_repository.list_candidates(status=None)
        self.assertTrue(result.applied)
        self.assertEqual(result.restored_scope_count, 1)
        self.assertEqual(result.restored_memory_entry_count, 1)
        self.assertEqual(result.restored_candidate_count, 1)
        self.assertIn(
            "恢复后的长期设定",
            self.memory_repository.get_memory("group:group-1"),
        )
        self.assertNotIn("旧设定", self.memory_repository.get_memory("group:group-1"))
        self.assertEqual(candidates[0].content, "恢复后的候选")

    def test_restore_snapshot_can_replace_candidates(self):
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="旧候选",
                    source_key="old-source",
                )
            ]
        )
        payload = {
            "schema_version": 1,
            "generated_at": "2026-07-12T00:00:00+00:00",
            "scopes": [],
            "candidates": [
                {
                    "candidate": {
                        "scope_key": "group:group-1",
                        "content": "新候选",
                        "source_key": "new-source",
                    }
                }
            ],
        }

        result = self.service.restore_snapshot(
            payload,
            include_candidates=True,
            replace_candidates=True,
        )

        candidates = self.candidate_repository.list_candidates(status=None)
        self.assertEqual(result.plan.candidate_mode, "replace")
        self.assertEqual(result.restored_candidate_count, 1)
        self.assertEqual([candidate.content for candidate in candidates], ["新候选"])

    def test_build_service_from_ai_config(self):
        config = AiConfig(
            long_term_memory_path=str(self.directory / "long_term.json"),
            long_term_memory_candidate_path=str(self.directory / "candidates.json"),
        )
        service = build_memory_debug_service(config)
        self.memory_repository.append_memory_entry(
            LongTermMemoryEntry(scope_key="global", content="全局设定")
        )

        summaries = service.list_long_term_scopes()

        self.assertEqual(summaries[0].scope_key, "global")

    def test_build_service_from_ai_config_can_use_sqlite_backend(self):
        config = AiConfig(
            long_term_memory_backend="sqlite",
            memory_sqlite_path=str(self.directory / "memory.sqlite3"),
            long_term_memory_path=str(self.directory / "unused_long_term.json"),
            long_term_memory_candidate_enabled=True,
            long_term_memory_candidate_path=str(self.directory / "unused_candidates.json"),
        )
        service = build_memory_debug_service(config)
        service.long_term_repository.append_memory_entry(
            LongTermMemoryEntry(scope_key="global", content="SQLite 全局记忆")
        )
        self.assertIsNotNone(service.candidate_repository)
        service.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="SQLite 候选",
                    source_key="source-1",
                )
            ]
        )

        summaries = service.list_long_term_scopes()
        candidates = service.list_long_term_candidates()

        self.assertEqual(summaries[0].scope_key, "global")
        self.assertEqual(candidates[0].content, "SQLite 候选")
        self.assertFalse((self.directory / "unused_long_term.json").exists())
        self.assertFalse((self.directory / "unused_candidates.json").exists())


if __name__ == "__main__":
    unittest.main()
