import tempfile
import unittest
from pathlib import Path

from nyar_bot.ai.long_term_memory import (
    LONG_TERM_CANDIDATE_STATUS_ACCEPTED,
    LONG_TERM_CANDIDATE_STATUS_DUPLICATE,
    LONG_TERM_CANDIDATE_STATUS_NEEDS_REVIEW,
    LONG_TERM_CANDIDATE_STATUS_REJECTED,
    LONG_TERM_REVIEW_ACTION_MANUAL_REVIEW,
    LONG_TERM_REVIEW_ACTION_PROMOTE,
    LONG_TERM_REVIEW_REASON_CLEAR_NEW_MEMORY,
    LONG_TERM_REVIEW_REASON_CONFLICT,
    LONG_TERM_REVIEW_REASON_FORGET_REQUEST,
    LONG_TERM_REVIEW_REASON_NOT_ADMITTED,
    LONG_TERM_REVIEW_REASON_SUPERSEDE,
    LongTermMemoryCandidateReviewer,
    LongTermMemoryCompactor,
    LongTermMemoryConflictDetector,
    long_term_entry_from_candidate,
)
from nyar_bot.ai.memory_repository import (
    JsonLongTermMemoryCandidateRepository,
    JsonLongTermMemoryRepository,
    LongTermMemoryCandidate,
    LongTermMemoryEntry,
)


class LongTermMemoryCandidateReviewerTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)
        self.candidate_repository = JsonLongTermMemoryCandidateRepository(
            self.directory / "candidates.json"
        )
        self.memory_repository = JsonLongTermMemoryRepository(
            self.directory / "long_term.json"
        )
        self.reviewer = LongTermMemoryCandidateReviewer(
            candidate_repository=self.candidate_repository,
            memory_repository=self.memory_repository,
        )

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_accepts_clear_candidate_and_appends_to_official_memory(self):
        candidate = LongTermMemoryCandidate(
            scope_key="group:group-1",
            content="本群偏好调查线索",
            category="group_preference",
            source_key="source-1",
        )
        self.candidate_repository.append_candidates([candidate])

        result = self.reviewer.run_once()

        self.assertEqual(result.scanned_count, 1)
        self.assertEqual(result.accepted_count, 1)
        self.assertEqual(
            self.memory_repository.get_memory("group:group-1"),
            "本群偏好调查线索",
        )
        entries = self.memory_repository.find_memories(scope_keys=("group:group-1",))
        self.assertEqual(entries[0].category, "group_preference")
        self.assertEqual(
            self.candidate_repository.list_candidates(status=None)[0].status,
            LONG_TERM_CANDIDATE_STATUS_ACCEPTED,
        )

    def test_marks_duplicate_candidate_without_appending(self):
        self.memory_repository.set_memory(
            "group:group-1",
            "本群偏好调查线索",
        )
        candidate = LongTermMemoryCandidate(
            scope_key="group:group-1",
            content="本群偏好调查线索",
            category="group_preference",
            source_key="source-1",
        )
        self.candidate_repository.append_candidates([candidate])

        result = self.reviewer.run_once()

        self.assertEqual(result.duplicate_count, 1)
        self.assertEqual(
            self.memory_repository.get_memory("group:group-1").count(
                "本群偏好调查线索"
            ),
            1,
        )
        self.assertEqual(
            self.candidate_repository.list_candidates(status=None)[0].status,
            LONG_TERM_CANDIDATE_STATUS_DUPLICATE,
        )

    def test_marks_conflict_candidate_for_review(self):
        self.memory_repository.set_memory(
            "group:group-1",
            "- [group_setting] 本群调查方向是古堡",
        )
        candidate = LongTermMemoryCandidate(
            scope_key="group:group-1",
            content="本群调查方向改为海边",
            category="group_setting",
            source_key="source-1",
        )
        self.candidate_repository.append_candidates([candidate])

        result = self.reviewer.run_once()

        self.assertEqual(result.needs_review_count, 1)
        self.assertNotIn(
            "海边",
            self.memory_repository.get_memory("group:group-1"),
        )
        self.assertEqual(
            self.candidate_repository.list_candidates(status=None)[0].status,
            LONG_TERM_CANDIDATE_STATUS_NEEDS_REVIEW,
        )

    def test_forget_request_is_audited_without_changing_official_memory(self):
        self.memory_repository.set_memory(
            "group:group-1",
            "本群偏好海边模组",
        )
        candidate = LongTermMemoryCandidate(
            scope_key="group:group-1",
            content="请忘记本群偏好海边模组",
            action="forget_request",
            source_key="source-forget",
        )
        self.candidate_repository.append_candidates([candidate])

        result = self.reviewer.run_once()
        reviewed = self.candidate_repository.list_candidates(status=None)[0]

        self.assertEqual(result.needs_review_count, 1)
        self.assertEqual(reviewed.status, LONG_TERM_CANDIDATE_STATUS_NEEDS_REVIEW)
        self.assertEqual(
            self.memory_repository.get_memory("group:group-1"),
            "本群偏好海边模组",
        )
        decision = self.reviewer.preview_decision(candidate)
        self.assertEqual(decision.reason, LONG_TERM_REVIEW_REASON_FORGET_REQUEST)

    def test_supersede_request_requires_review_even_without_existing_memory(self):
        candidate = LongTermMemoryCandidate(
            scope_key="group:group-1",
            content="本群调查方向改为海边",
            action="supersede",
            source_key="source-supersede",
        )

        decision = self.reviewer.preview_decision(candidate)

        self.assertEqual(decision.status, LONG_TERM_CANDIDATE_STATUS_NEEDS_REVIEW)
        self.assertEqual(decision.reason, LONG_TERM_REVIEW_REASON_SUPERSEDE)
        self.assertEqual(decision.suggested_action, LONG_TERM_REVIEW_ACTION_MANUAL_REVIEW)

    def test_non_add_candidate_cannot_be_converted_to_official_memory(self):
        candidate = LongTermMemoryCandidate(
            scope_key="group:group-1",
            content="请忘记本群偏好海边模组",
            action="forget_request",
        )

        with self.assertRaises(ValueError):
            long_term_entry_from_candidate(candidate)

    def test_reviewer_reclassifies_mislabeled_candidate_content(self):
        forget_candidate = LongTermMemoryCandidate(
            scope_key="group:group-1",
            content="请忘记本群偏好海边模组",
            action="add",
        )
        no_store_candidate = LongTermMemoryCandidate(
            scope_key="group:group-1",
            content="不要记住我喜欢海边模组",
            action="add",
        )

        forget_decision = self.reviewer.preview_decision(forget_candidate)
        no_store_decision = self.reviewer.preview_decision(no_store_candidate)

        self.assertEqual(
            forget_decision.status,
            LONG_TERM_CANDIDATE_STATUS_NEEDS_REVIEW,
        )
        self.assertEqual(
            forget_decision.reason,
            LONG_TERM_REVIEW_REASON_FORGET_REQUEST,
        )
        self.assertEqual(no_store_decision.status, LONG_TERM_CANDIDATE_STATUS_REJECTED)
        self.assertEqual(no_store_decision.reason, LONG_TERM_REVIEW_REASON_NOT_ADMITTED)
        with self.assertRaises(ValueError):
            long_term_entry_from_candidate(forget_candidate)

    def test_conflict_detector_reports_existing_memory(self):
        self.memory_repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="本群调查方向是古堡",
                category="group_setting",
            )
        )
        detector = LongTermMemoryConflictDetector(
            memory_repository=self.memory_repository
        )
        candidate = LongTermMemoryCandidate(
            scope_key="group:group-1",
            content="本群调查方向改为海边",
            category="group_setting",
        )

        conflicts = detector.find_conflicts(candidate)

        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0].existing_content, "本群调查方向是古堡")
        self.assertEqual(conflicts[0].matched_words, ("改为",))

    def test_preview_decision_explains_accept_candidate(self):
        candidate = LongTermMemoryCandidate(
            scope_key="group:group-1",
            content="本群偏好调查线索",
            category="group_preference",
        )

        decision = self.reviewer.preview_decision(candidate)

        self.assertEqual(decision.status, LONG_TERM_CANDIDATE_STATUS_ACCEPTED)
        self.assertEqual(decision.reason, LONG_TERM_REVIEW_REASON_CLEAR_NEW_MEMORY)
        self.assertEqual(decision.suggested_action, LONG_TERM_REVIEW_ACTION_PROMOTE)
        self.assertEqual(decision.conflicts, ())

    def test_preview_decision_explains_conflict_candidate(self):
        self.memory_repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="本群调查方向是古堡",
            )
        )
        candidate = LongTermMemoryCandidate(
            scope_key="group:group-1",
            content="本群调查方向改为海边",
        )

        decision = self.reviewer.preview_decision(candidate)

        self.assertEqual(decision.status, LONG_TERM_CANDIDATE_STATUS_NEEDS_REVIEW)
        self.assertEqual(decision.reason, LONG_TERM_REVIEW_REASON_CONFLICT)
        self.assertEqual(decision.suggested_action, LONG_TERM_REVIEW_ACTION_MANUAL_REVIEW)
        self.assertEqual(decision.conflicts[0].existing_content, "本群调查方向是古堡")

    def test_rejects_too_short_candidate(self):
        candidate = LongTermMemoryCandidate(
            scope_key="group:group-1",
            content="记住",
            source_key="source-1",
        )
        self.candidate_repository.append_candidates([candidate])

        result = self.reviewer.run_once()

        self.assertEqual(result.rejected_count, 1)
        self.assertEqual(self.memory_repository.get_memory("group:group-1"), "")
        self.assertEqual(
            self.candidate_repository.list_candidates(status=None)[0].status,
            LONG_TERM_CANDIDATE_STATUS_REJECTED,
        )


class LongTermMemoryCompactorTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)
        self.memory_repository = JsonLongTermMemoryRepository(
            self.directory / "long_term.json"
        )

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_build_plan_merges_duplicate_entries(self):
        self.memory_repository.replace_memory_entries(
            "group:group-1",
            [
                LongTermMemoryEntry(
                    scope_key="group:group-1",
                    content="本群偏好调查线索",
                    category="group_preference",
                    tags=("偏好",),
                    importance=1.0,
                ),
                LongTermMemoryEntry(
                    scope_key="group:group-1",
                    content="本群偏好调查线索",
                    category="group_preference",
                    tags=("调查",),
                    importance=1.8,
                ),
            ],
        )
        compactor = LongTermMemoryCompactor(
            memory_repository=self.memory_repository,
            max_entries_per_scope=10,
            max_chars_per_scope=1000,
        )

        plan = compactor.build_plan("group:group-1")

        self.assertTrue(plan.changed)
        self.assertEqual(plan.removed_duplicate_count, 1)
        self.assertEqual(len(plan.compacted_entries), 1)
        self.assertEqual(plan.compacted_entries[0].tags, ("偏好", "调查"))
        self.assertEqual(plan.compacted_entries[0].importance, 1.8)

    def test_run_once_summarizes_entries_over_limit(self):
        for index in range(4):
            self.memory_repository.append_memory_entry(
                LongTermMemoryEntry(
                    scope_key="group:group-1",
                    content=f"长期记录 {index}",
                    category="long_term_note",
                    importance=1.0 + index,
                )
            )
        compactor = LongTermMemoryCompactor(
            memory_repository=self.memory_repository,
            max_entries_per_scope=3,
            max_chars_per_scope=1000,
        )

        result = compactor.run_once(scope_keys=("group:group-1",))
        entries = self.memory_repository.list_memory_entries("group:group-1")

        self.assertEqual(result.scanned_scope_count, 1)
        self.assertEqual(result.compacted_scope_count, 1)
        self.assertEqual(result.summarized_entry_count, 2)
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[0].category, "long_term_summary")
        self.assertIn("压缩整理", entries[0].content)

    def test_run_once_keeps_compacted_entries_within_char_limit(self):
        self.memory_repository.replace_memory_entries(
            "group:group-1",
            [
                LongTermMemoryEntry(
                    scope_key="group:group-1",
                    content="重要内容" + "A" * 20,
                    importance=3.0,
                ),
                LongTermMemoryEntry(
                    scope_key="group:group-1",
                    content="次要内容" + "B" * 20,
                    importance=2.0,
                ),
                LongTermMemoryEntry(
                    scope_key="group:group-1",
                    content="旧内容" + "C" * 20,
                    importance=1.0,
                ),
            ],
        )
        compactor = LongTermMemoryCompactor(
            memory_repository=self.memory_repository,
            max_entries_per_scope=3,
            max_chars_per_scope=45,
        )

        result = compactor.run_once(scope_keys=("group:group-1",))
        entries = self.memory_repository.list_memory_entries("group:group-1")

        self.assertEqual(result.compacted_scope_count, 1)
        self.assertLessEqual(sum(len(entry.content) for entry in entries), 45)
        self.assertEqual(entries[0].category, "long_term_summary")

    def test_run_once_respects_batch_scope_limit(self):
        self.memory_repository.replace_memory_entries(
            "group:one",
            [
                LongTermMemoryEntry(scope_key="group:one", content="重复内容"),
                LongTermMemoryEntry(scope_key="group:one", content="重复内容"),
            ],
        )
        self.memory_repository.replace_memory_entries(
            "group:two",
            [
                LongTermMemoryEntry(scope_key="group:two", content="重复内容"),
                LongTermMemoryEntry(scope_key="group:two", content="重复内容"),
            ],
        )
        compactor = LongTermMemoryCompactor(
            memory_repository=self.memory_repository,
            batch_scopes=1,
        )

        result = compactor.run_once(scope_keys=("group:one", "group:two"))

        self.assertEqual(result.scanned_scope_count, 1)
        self.assertEqual(result.compacted_scope_count, 1)
        self.assertEqual(
            len(self.memory_repository.list_memory_entries("group:one")),
            1,
        )
        self.assertEqual(
            len(self.memory_repository.list_memory_entries("group:two")),
            2,
        )


if __name__ == "__main__":
    unittest.main()
