import json
import tempfile
import unittest
from pathlib import Path

from nyar_bot.ai.maintenance import DEFAULT_MAINTENANCE_STATE_KEY
from nyar_bot.ai.memory_repository import (
    JsonLongTermMemoryCandidateRepository,
    JsonLongTermMemoryRepository,
    JsonMaintenanceStateRepository,
    JsonRollingMemoryRepository,
    LongTermMemoryCandidate,
    LongTermMemoryEntry,
)
from tools.validate_sqlite_memory_switch import validate_sqlite_switch


class SqliteSwitchValidationTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_validates_json_memory_can_switch_to_sqlite(self):
        sensory_path = self.directory / "sensory.json"
        short_term_path = self.directory / "short.json"
        long_term_path = self.directory / "long.json"
        candidates_path = self.directory / "candidates.json"
        state_path = self.directory / "state.json"
        database_path = self.directory / "memory.sqlite3"
        config_path = self._write_config(
            sensory_path=sensory_path,
            short_term_path=short_term_path,
            long_term_path=long_term_path,
            candidates_path=candidates_path,
            state_path=state_path,
            database_path=database_path,
        )

        JsonRollingMemoryRepository(sensory_path).append_many(
            [{"role": "user", "content": "感觉记忆"}],
            trim=lambda records: records,
        )
        JsonRollingMemoryRepository(short_term_path).append_many(
            [{"role": "assistant", "content": "短时记忆"}],
            trim=lambda records: records,
        )
        JsonLongTermMemoryRepository(long_term_path).append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="长期设定",
                category="group_setting",
                tags=("设定",),
            )
        )
        JsonLongTermMemoryCandidateRepository(candidates_path).append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="候选设定",
                    source_key="source-1",
                )
            ]
        )
        JsonMaintenanceStateRepository(state_path).save_state(
            DEFAULT_MAINTENANCE_STATE_KEY,
            {"processed_keys": ["key-1"], "last_processed_count": 1},
        )

        result = validate_sqlite_switch(
            config_path=config_path,
            database_path=database_path,
        )

        self.assertTrue(result.ok)
        self.assertEqual(
            [(item.name, item.source_count, item.sqlite_count) for item in result.items],
            [
                ("感觉记忆", 1, 1),
                ("短时记忆", 1, 1),
                ("长时记忆", 1, 1),
                ("长时记忆候选", 1, 1),
                ("维护进度", 1, 1),
            ],
        )

    def test_rejects_existing_validation_database_without_overwrite(self):
        database_path = self.directory / "memory.sqlite3"
        database_path.write_text("占位", encoding="utf-8")
        config_path = self._write_config(
            sensory_path=self.directory / "sensory.json",
            short_term_path=self.directory / "short.json",
            long_term_path=self.directory / "long.json",
            candidates_path=self.directory / "candidates.json",
            state_path=self.directory / "state.json",
            database_path=database_path,
        )

        with self.assertRaisesRegex(ValueError, "验证数据库已存在"):
            validate_sqlite_switch(
                config_path=config_path,
                database_path=database_path,
            )

    def test_can_validate_existing_sqlite_database_without_rebuilding(self):
        sensory_path = self.directory / "sensory.json"
        short_term_path = self.directory / "short.json"
        long_term_path = self.directory / "long.json"
        candidates_path = self.directory / "candidates.json"
        state_path = self.directory / "state.json"
        database_path = self.directory / "memory.sqlite3"
        config_path = self._write_config(
            sensory_path=sensory_path,
            short_term_path=short_term_path,
            long_term_path=long_term_path,
            candidates_path=candidates_path,
            state_path=state_path,
            database_path=database_path,
        )
        JsonRollingMemoryRepository(sensory_path).append_many(
            [{"role": "user", "content": "感觉记忆"}],
            trim=lambda records: records,
        )
        first_result = validate_sqlite_switch(
            config_path=config_path,
            database_path=database_path,
        )

        second_result = validate_sqlite_switch(
            config_path=config_path,
            database_path=database_path,
            use_existing_database=True,
        )

        self.assertTrue(first_result.ok)
        self.assertTrue(second_result.ok)
        self.assertEqual(second_result.items[0].sqlite_count, 1)

    def test_existing_database_validation_requires_database_file(self):
        config_path = self._write_config(
            sensory_path=self.directory / "sensory.json",
            short_term_path=self.directory / "short.json",
            long_term_path=self.directory / "long.json",
            candidates_path=self.directory / "candidates.json",
            state_path=self.directory / "state.json",
            database_path=self.directory / "missing.sqlite3",
        )

        with self.assertRaisesRegex(ValueError, "不存在"):
            validate_sqlite_switch(
                config_path=config_path,
                database_path=self.directory / "missing.sqlite3",
                use_existing_database=True,
            )

    def _write_config(
        self,
        *,
        sensory_path: Path,
        short_term_path: Path,
        long_term_path: Path,
        candidates_path: Path,
        state_path: Path,
        database_path: Path,
    ) -> Path:
        config_path = self.directory / "config.json"
        config_path.write_text(
            json.dumps(
                {
                    "ai": {
                        "sensory_memory_path": str(sensory_path),
                        "sensory_memory_max_entries": 10,
                        "sensory_memory_max_chars": 1000,
                        "short_term_memory_path": str(short_term_path),
                        "short_term_memory_max_entries": 10,
                        "short_term_memory_max_chars": 1000,
                        "long_term_memory_path": str(long_term_path),
                        "long_term_memory_candidate_path": str(candidates_path),
                        "memory_maintenance_state_path": str(state_path),
                        "memory_sqlite_path": str(database_path),
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return config_path


if __name__ == "__main__":
    unittest.main()
