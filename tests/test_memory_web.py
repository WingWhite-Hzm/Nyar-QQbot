import json
import tempfile
import unittest
from pathlib import Path

from nyar_bot.ai.memory_debug import MemoryDebugService
from nyar_bot.ai.memory_repository import (
    JsonLongTermMemoryCandidateRepository,
    JsonLongTermMemoryRepository,
    JsonRollingMemoryRepository,
    LongTermMemoryCandidate,
    LongTermMemoryEntry,
)
from nyar_bot.ai.memory_web import MemoryWebApplication


class MemoryWebApplicationTest(unittest.TestCase):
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
        self.app = MemoryWebApplication(self.service)

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_serves_index_html(self):
        response = self.app.handle_get("/", {})

        self.assertEqual(response.status, 200)
        self.assertIn("text/html", response.content_type)
        self.assertIn("Nyar AI 记忆维护", response.body.decode("utf-8"))

    def test_overview_api_returns_scope_summary(self):
        self.memory_repository.append_memory_entry(
            LongTermMemoryEntry(scope_key="global", content="全局设定")
        )

        payload = self._json(self.app.handle_get("/api/overview", {}))

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["scopes"][0]["scope_key"], "global")
        self.assertEqual(payload["scopes"][0]["entry_count"], 1)

    def test_candidate_api_returns_stable_candidate_id(self):
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="候选设定",
                    source_key="source-1",
                )
            ]
        )

        payload = self._json(
            self.app.handle_get(
                "/api/candidates",
                {"status": ["all"], "query": ["候选"]},
            )
        )

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["candidates"][0]["candidate"]["content"], "候选设定")
        self.assertRegex(payload["candidates"][0]["candidate_id"], r"^[0-9a-f]{16}$")

    def test_rolling_scope_apis_return_records_by_scope(self):
        self.sensory_repository.append_many(
            [
                {
                    "role": "user",
                    "content": "群消息",
                    "scope_key": "group:group-1",
                    "scope_keys": ["group:group-1", "group_user:group-1:user-1"],
                    "timestamp": "2026-07-12T01:00:00+00:00",
                }
            ],
            trim=lambda records: records,
        )

        scopes_payload = self._json(
            self.app.handle_get("/api/rolling-scopes", {"layer": ["sensory"]})
        )
        scope_payload = self._json(
            self.app.handle_get(
                "/api/rolling-scope",
                {"layer": ["sensory"], "scope": ["group:group-1"], "limit": ["100"]},
            )
        )

        self.assertTrue(scopes_payload["ok"])
        self.assertEqual(scopes_payload["scopes"][0]["scope_key"], "group:group-1")
        self.assertEqual(scope_payload["scope"]["records"][0]["content"], "群消息")

    def test_rolling_clear_api_requires_confirm_and_keeps_other_scopes(self):
        self.short_term_repository.append_many(
            [
                {
                    "role": "assistant",
                    "content": "要清空的短时记录",
                    "scope_key": "group:group-1",
                    "scope_keys": ["group:group-1"],
                    "timestamp": "2026-07-12T01:00:00+00:00",
                },
                {
                    "role": "assistant",
                    "content": "保留的短时记录",
                    "scope_key": "group:group-2",
                    "scope_keys": ["group:group-2"],
                    "timestamp": "2026-07-12T02:00:00+00:00",
                },
            ],
            trim=lambda records: records,
        )

        with self.assertRaisesRegex(ValueError, "confirm=true"):
            self.app.handle_post(
                "/api/rolling-clear",
                {"layer": "short_term", "scope": "group:group-1"},
            )

        payload = self._json(
            self.app.handle_post(
                "/api/rolling-clear",
                {"layer": "short_term", "scope": "group:group-1", "confirm": True},
            )
        )

        remaining_records = self.short_term_repository.list_records()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["result"]["removed_count"], 1)
        self.assertEqual(remaining_records[0]["content"], "保留的短时记录")

    def test_write_api_requires_confirm(self):
        with self.assertRaisesRegex(ValueError, "confirm=true"):
            self.app.handle_post(
                "/api/candidate-status",
                {"candidate_id": "missing", "status": "rejected"},
            )

    def test_promote_candidate_api_writes_long_term_memory(self):
        self.candidate_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="手动接收候选",
                    status="needs_review",
                    source_key="source-1",
                )
            ]
        )
        candidate_payload = self._json(
            self.app.handle_get("/api/candidates", {"status": ["needs_review"]})
        )
        candidate_id = candidate_payload["candidates"][0]["candidate_id"]

        result_payload = self._json(
            self.app.handle_post(
                "/api/candidate-promote",
                {"candidate_id": candidate_id, "confirm": True},
            )
        )

        self.assertTrue(result_payload["ok"])
        self.assertTrue(result_payload["result"]["promoted"])
        self.assertIn(
            "手动接收候选",
            self.memory_repository.get_memory("group:group-1"),
        )

    def test_resolve_candidate_api_requires_confirm_and_forgets_exact_entry(self):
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

        with self.assertRaisesRegex(ValueError, "confirm=true"):
            self.app.handle_post(
                "/api/candidate-resolve",
                {
                    "candidate_id": candidate_id,
                    "target_entry_id": target.entry_id,
                },
            )

        payload = self._json(
            self.app.handle_post(
                "/api/candidate-resolve",
                {
                    "candidate_id": candidate_id,
                    "target_entry_id": target.entry_id,
                    "confirm": True,
                },
            )
        )

        self.assertTrue(payload["result"]["applied"])
        self.assertEqual(payload["result"]["action"], "forget_request")
        self.assertEqual(
            self.memory_repository.list_memory_entries("group:group-1"),
            [],
        )

    def _json(self, response):
        return json.loads(response.body.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
