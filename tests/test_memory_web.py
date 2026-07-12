import json
import tempfile
import unittest
from pathlib import Path

from nyar_bot.ai.memory_debug import MemoryDebugService
from nyar_bot.ai.memory_repository import (
    JsonLongTermMemoryCandidateRepository,
    JsonLongTermMemoryRepository,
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
        self.service = MemoryDebugService(
            long_term_repository=self.memory_repository,
            candidate_repository=self.candidate_repository,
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

    def _json(self, response):
        return json.loads(response.body.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
