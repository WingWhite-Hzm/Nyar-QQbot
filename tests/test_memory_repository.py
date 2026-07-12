import tempfile
import unittest
import json
from pathlib import Path

from nyar_bot.ai.memory_repository import (
    JsonLongTermMemoryCandidateRepository,
    JsonLongTermMemoryRepository,
    JsonMaintenanceStateRepository,
    JsonRollingMemoryRepository,
    LazySqliteMemoryConnectionFactory,
    LongTermMemoryCandidate,
    LongTermMemoryEntry,
    SQLITE_SCHEMA_VERSION,
    SqliteLongTermMemoryCandidateRepository,
    SqliteLongTermMemoryRepository,
    SqliteMaintenanceStateRepository,
    SqliteMemoryConnectionSettings,
    SqliteRollingMemoryRepository,
    initialize_sqlite_memory_schema,
    migrate_json_long_term_candidates_to_sqlite,
    migrate_json_long_term_memory_to_sqlite,
    migrate_json_maintenance_state_to_sqlite,
    migrate_json_rolling_memory_to_sqlite,
)
from nyar_bot.config import AiConfig


class MemoryRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_json_rolling_repository_appends_and_lists_records(self):
        repository = JsonRollingMemoryRepository(self.directory / "memory.json")

        repository.append_many(
            [{"role": "user", "content": "first"}, {"role": "user", "content": "second"}],
            trim=lambda records: records[-1:],
        )

        self.assertEqual(repository.list_records(), [{"role": "user", "content": "second"}])

    def test_json_long_term_repository_reads_and_writes_scope_content(self):
        repository = JsonLongTermMemoryRepository(self.directory / "long.json")

        repository.set_memory("global", "长期设定")

        self.assertEqual(repository.get_memory("global"), "长期设定")
        self.assertEqual(repository.get_memory("missing"), "")

    def test_json_long_term_repository_finds_allowed_scope_memories_by_relevance(self):
        memory_path = self.directory / "long.json"
        memory_path.write_text(
            json.dumps(
                {
                    "global": {"content": "骰娘基础设定", "importance": 1},
                    "group:group-1": {
                        "content": "本群调查员偏好线索整理",
                        "tags": ["调查员"],
                        "importance": 1,
                    },
                    "private:user-1": {"content": "私聊秘密"},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        repository = JsonLongTermMemoryRepository(memory_path)

        entries = repository.find_memories(
            scope_keys=("global", "group:group-1"),
            query="调查员有什么偏好",
            limit=1,
        )

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].scope_key, "group:group-1")
        self.assertNotIn("私聊秘密", "\n".join(entry.content for entry in entries))

    def test_json_long_term_repository_appends_structured_entries(self):
        repository = JsonLongTermMemoryRepository(self.directory / "long.json")
        repository.set_memory("group:group-1", "旧群聊设定")

        repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="本群偏好调查线索",
                category="group_preference",
                tags=("偏好", "调查"),
                importance=1.4,
            )
        )
        repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="本群偏好调查线索",
                category="group_preference",
                tags=("偏好", "调查"),
                importance=1.4,
            )
        )
        entries = repository.find_memories(
            scope_keys=("group:group-1",),
            query="调查偏好",
        )

        self.assertEqual(repository.get_memory("group:group-1"), "旧群聊设定\n本群偏好调查线索")
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0].content, "本群偏好调查线索")
        self.assertEqual(entries[0].category, "group_preference")
        self.assertIn("偏好", entries[0].tags)

    def test_json_long_term_repository_ranks_metadata_and_current_scope(self):
        repository = JsonLongTermMemoryRepository(self.directory / "long.json")
        repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="global",
                content="通用偏好资料",
                category="long_term_note",
            )
        )
        repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="本群调查线索整理",
                category="group_preference",
                tags=("偏好", "调查"),
            )
        )

        entries = repository.find_memories(
            scope_keys=("global", "group:group-1"),
            query="调查员有什么偏好",
            limit=1,
        )

        self.assertEqual(entries[0].scope_key, "group:group-1")
        self.assertEqual(entries[0].content, "本群调查线索整理")

    def test_json_long_term_repository_filters_private_only_visibility(self):
        repository = JsonLongTermMemoryRepository(self.directory / "long.json")
        repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="群聊不应读取的私密内容",
                visibility="private_only",
            )
        )
        repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="private:user:user-1",
                content="私聊可读取的私密内容",
                visibility="private_only",
            )
        )

        group_entries = repository.find_memories(
            scope_keys=("group:group-1",),
            query="私密内容",
        )
        private_entries = repository.find_memories(
            scope_keys=("private:user:user-1",),
            query="私密内容",
        )

        self.assertEqual(group_entries, [])
        self.assertEqual(len(private_entries), 1)
        self.assertEqual(private_entries[0].content, "私聊可读取的私密内容")

    def test_json_long_term_repository_set_memory_overwrites_entries(self):
        repository = JsonLongTermMemoryRepository(self.directory / "long.json")
        repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="global",
                content="结构化设定",
                category="bot_setting",
            )
        )

        repository.set_memory("global", "人工覆盖设定")
        entries = repository.find_memories(scope_keys=("global",))

        self.assertEqual(repository.get_memory("global"), "人工覆盖设定")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].content, "人工覆盖设定")
        self.assertEqual(entries[0].category, "")

    def test_json_long_term_repository_lists_and_replaces_entries(self):
        repository = JsonLongTermMemoryRepository(self.directory / "long.json")
        repository.set_memory("group:group-1", "旧群聊设定")

        old_entries = repository.list_memory_entries("group:group-1")
        repository.replace_memory_entries(
            "group:group-1",
            [
                LongTermMemoryEntry(
                    scope_key="other",
                    content="替换后的群聊设定",
                    category="group_setting",
                    tags=("设定",),
                )
            ],
        )
        new_entries = repository.list_memory_entries("group:group-1")

        self.assertEqual(old_entries[0].content, "旧群聊设定")
        self.assertEqual(repository.get_memory("group:group-1"), "替换后的群聊设定")
        self.assertEqual(len(new_entries), 1)
        self.assertEqual(new_entries[0].scope_key, "group:group-1")
        self.assertEqual(new_entries[0].category, "group_setting")

    def test_json_long_term_repository_lists_scope_keys(self):
        repository = JsonLongTermMemoryRepository(self.directory / "long.json")
        repository.append_memory_entry(
            LongTermMemoryEntry(scope_key="global", content="全局设定")
        )
        repository.append_memory_entry(
            LongTermMemoryEntry(scope_key="group:group-1", content="群聊设定")
        )

        scope_keys = repository.list_memory_scope_keys()

        self.assertEqual(scope_keys, ("global", "group:group-1"))

    def test_json_long_term_candidate_repository_appends_and_deduplicates(self):
        repository = JsonLongTermMemoryCandidateRepository(
            self.directory / "candidates.json"
        )
        candidate = LongTermMemoryCandidate(
            scope_key="group:group-1",
            content="记住本群偏好调查线索",
            category="group_preference",
            tags=("偏好", "调查"),
            source_key="source-1",
        )

        first_count = repository.append_candidates([candidate])
        second_count = repository.append_candidates([candidate])
        candidates = repository.list_candidates()

        self.assertEqual(first_count, 1)
        self.assertEqual(second_count, 0)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].content, "记住本群偏好调查线索")
        self.assertEqual(candidates[0].status, "pending")

    def test_json_long_term_candidate_repository_updates_status(self):
        repository = JsonLongTermMemoryCandidateRepository(
            self.directory / "candidates.json"
        )
        candidate = LongTermMemoryCandidate(
            scope_key="group:group-1",
            content="记住本群偏好调查线索",
            source_key="source-1",
        )
        repository.append_candidates([candidate])

        updated = repository.set_candidate_status(candidate, "accepted")
        pending_candidates = repository.list_candidates()
        all_candidates = repository.list_candidates(status=None)

        self.assertTrue(updated)
        self.assertEqual(pending_candidates, [])
        self.assertEqual(all_candidates[0].status, "accepted")
        self.assertTrue(all_candidates[0].updated_at)

    def test_sqlite_connection_factory_is_lazy(self):
        database_path = self.directory / "memory.sqlite3"

        LazySqliteMemoryConnectionFactory(
            SqliteMemoryConnectionSettings(database_path=database_path)
        )

        self.assertFalse(database_path.exists())

    def test_sqlite_settings_can_be_created_from_ai_config(self):
        settings = SqliteMemoryConnectionSettings.from_ai_config(
            AiConfig(
                memory_sqlite_path=str(self.directory / "custom.sqlite3"),
                memory_sqlite_timeout_seconds=7,
            )
        )

        self.assertEqual(settings.database_path, str(self.directory / "custom.sqlite3"))
        self.assertEqual(settings.timeout_seconds, 7)

    def test_initialize_sqlite_schema_creates_expected_tables(self):
        connection = self._sqlite_factory().connect()
        try:
            initialize_sqlite_memory_schema(connection)
            tables = {
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            version = connection.execute(
                "SELECT version FROM ai_memory_schema_version WHERE id = 1"
            ).fetchone()["version"]
        finally:
            connection.close()

        self.assertIn("ai_rolling_memory_entries", tables)
        self.assertIn("ai_long_term_memories", tables)
        self.assertIn("ai_long_term_memory_entries", tables)
        self.assertIn("ai_long_term_memory_candidates", tables)
        self.assertIn("ai_memory_sources", tables)
        self.assertIn("ai_memory_maintenance_state", tables)
        self.assertEqual(version, SQLITE_SCHEMA_VERSION)

    def test_sqlite_rolling_repository_appends_trims_and_lists_records(self):
        repository = SqliteRollingMemoryRepository(
            self._sqlite_factory(),
            layer="sensory",
        )

        repository.append_many(
            [
                {
                    "role": "user",
                    "content": "first",
                    "scope_key": "group:G-1",
                    "scope_keys": ["group:G-1"],
                },
                {
                    "role": "event",
                    "content": "second",
                    "scope_key": "group:G-1",
                    "scope_keys": ["group:G-1", "group_user:G-1:U-2"],
                    "message_id": "msg-2",
                },
            ],
            trim=lambda records: records[-1:],
        )

        self.assertEqual(
            repository.list_records(),
            [
                {
                    "role": "event",
                    "content": "second",
                    "chat_type": "",
                    "chat_id": "",
                    "user_id": "",
                    "user_ref": "",
                    "display_name": "",
                    "display_name_source": "",
                    "chat_ref": "",
                    "chat_label": "",
                    "scope_key": "group:G-1",
                    "scope_keys": ["group:G-1", "group_user:G-1:U-2"],
                    "message_id": "msg-2",
                    "timestamp": "",
                }
            ],
        )

    def test_sqlite_rolling_repository_keeps_layers_isolated(self):
        factory = self._sqlite_factory()
        sensory_repository = SqliteRollingMemoryRepository(factory, layer="sensory")
        short_term_repository = SqliteRollingMemoryRepository(factory, layer="short_term")

        sensory_repository.append_many(
            [{"role": "user", "content": "感觉记忆"}],
            trim=lambda records: records,
        )
        short_term_repository.append_many(
            [{"role": "summary", "content": "短时摘要"}],
            trim=lambda records: records,
        )

        self.assertEqual(sensory_repository.list_records()[0]["content"], "感觉记忆")
        self.assertEqual(short_term_repository.list_records()[0]["content"], "短时摘要")

    def test_sqlite_rolling_repository_replaces_records(self):
        repository = SqliteRollingMemoryRepository(
            self._sqlite_factory(),
            layer="sensory",
        )
        repository.append_many(
            [{"role": "user", "content": "旧记忆"}],
            trim=lambda records: records,
        )

        repository.replace_records(
            [{"role": "event", "content": "新记忆"}],
            trim=lambda records: records,
        )

        records = repository.list_records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["role"], "event")
        self.assertEqual(records[0]["content"], "新记忆")

    def test_sqlite_long_term_repository_reads_and_writes_scope_content(self):
        repository = SqliteLongTermMemoryRepository(self._sqlite_factory())

        repository.set_memory("global", "SQLite 长期设定")
        repository.set_memory("global", "更新后的长期设定")

        self.assertEqual(repository.get_memory("global"), "更新后的长期设定")
        self.assertEqual(repository.get_memory("missing"), "")

    def test_sqlite_long_term_repository_finds_allowed_scope_memories(self):
        repository = SqliteLongTermMemoryRepository(self._sqlite_factory())
        repository.set_memory("global", "骰娘基础设定")
        repository.set_memory("group:group-1", "本群调查员偏好线索整理")
        repository.set_memory("private:user-1", "私聊秘密")

        entries = repository.find_memories(
            scope_keys=("global", "group:group-1"),
            query="调查员有什么偏好",
            limit=1,
        )

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].scope_key, "group:group-1")
        self.assertNotIn("私聊秘密", "\n".join(entry.content for entry in entries))

    def test_sqlite_long_term_repository_appends_structured_entries(self):
        repository = SqliteLongTermMemoryRepository(self._sqlite_factory())
        repository.set_memory("group:group-1", "旧群聊设定")

        repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="本群偏好调查线索",
                category="group_preference",
                tags=("偏好", "调查"),
                importance=1.4,
            )
        )
        repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="本群偏好调查线索",
                category="group_preference",
                tags=("偏好", "调查"),
                importance=1.4,
            )
        )
        entries = repository.find_memories(
            scope_keys=("group:group-1",),
            query="调查偏好",
        )

        self.assertEqual(repository.get_memory("group:group-1"), "旧群聊设定\n本群偏好调查线索")
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0].content, "本群偏好调查线索")
        self.assertEqual(entries[0].category, "group_preference")
        self.assertIn("偏好", entries[0].tags)

    def test_sqlite_long_term_repository_ranks_metadata_and_current_scope(self):
        repository = SqliteLongTermMemoryRepository(self._sqlite_factory())
        repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="global",
                content="通用偏好资料",
                category="long_term_note",
            )
        )
        repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="本群调查线索整理",
                category="group_preference",
                tags=("偏好", "调查"),
            )
        )

        entries = repository.find_memories(
            scope_keys=("global", "group:group-1"),
            query="调查员有什么偏好",
            limit=1,
        )

        self.assertEqual(entries[0].scope_key, "group:group-1")
        self.assertEqual(entries[0].content, "本群调查线索整理")

    def test_sqlite_long_term_repository_filters_private_only_visibility(self):
        repository = SqliteLongTermMemoryRepository(self._sqlite_factory())
        repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="group:group-1",
                content="群聊不应读取的私密内容",
                visibility="private_only",
            )
        )
        repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="private:user:user-1",
                content="私聊可读取的私密内容",
                visibility="private_only",
            )
        )

        group_entries = repository.find_memories(
            scope_keys=("group:group-1",),
            query="私密内容",
        )
        private_entries = repository.find_memories(
            scope_keys=("private:user:user-1",),
            query="私密内容",
        )

        self.assertEqual(group_entries, [])
        self.assertEqual(len(private_entries), 1)
        self.assertEqual(private_entries[0].content, "私聊可读取的私密内容")

    def test_sqlite_long_term_repository_set_memory_overwrites_entries(self):
        repository = SqliteLongTermMemoryRepository(self._sqlite_factory())
        repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="global",
                content="结构化设定",
                category="bot_setting",
            )
        )

        repository.set_memory("global", "人工覆盖设定")
        entries = repository.find_memories(scope_keys=("global",))

        self.assertEqual(repository.get_memory("global"), "人工覆盖设定")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].content, "人工覆盖设定")
        self.assertEqual(entries[0].category, "")

    def test_sqlite_long_term_repository_lists_and_replaces_entries(self):
        repository = SqliteLongTermMemoryRepository(self._sqlite_factory())
        repository.set_memory("group:group-1", "旧群聊设定")

        old_entries = repository.list_memory_entries("group:group-1")
        repository.replace_memory_entries(
            "group:group-1",
            [
                LongTermMemoryEntry(
                    scope_key="other",
                    content="替换后的群聊设定",
                    category="group_setting",
                    tags=("设定",),
                )
            ],
        )
        new_entries = repository.list_memory_entries("group:group-1")

        self.assertEqual(old_entries[0].content, "旧群聊设定")
        self.assertEqual(repository.get_memory("group:group-1"), "替换后的群聊设定")
        self.assertEqual(len(new_entries), 1)
        self.assertEqual(new_entries[0].scope_key, "group:group-1")
        self.assertEqual(new_entries[0].category, "group_setting")

    def test_sqlite_long_term_repository_lists_scope_keys(self):
        repository = SqliteLongTermMemoryRepository(self._sqlite_factory())
        repository.append_memory_entry(
            LongTermMemoryEntry(scope_key="global", content="全局设定")
        )
        repository.append_memory_entry(
            LongTermMemoryEntry(scope_key="group:group-1", content="群聊设定")
        )

        scope_keys = repository.list_memory_scope_keys()

        self.assertEqual(scope_keys, ("global", "group:group-1"))

    def test_sqlite_long_term_candidate_repository_appends_and_deduplicates(self):
        repository = SqliteLongTermMemoryCandidateRepository(self._sqlite_factory())
        candidate = LongTermMemoryCandidate(
            scope_key="group:group-1",
            content="记住本群偏好调查线索",
            category="group_preference",
            tags=("偏好", "调查"),
            source_key="source-1",
        )

        first_count = repository.append_candidates([candidate])
        second_count = repository.append_candidates([candidate])
        candidates = repository.list_candidates()

        self.assertEqual(first_count, 1)
        self.assertEqual(second_count, 0)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].content, "记住本群偏好调查线索")
        self.assertEqual(candidates[0].status, "pending")

    def test_sqlite_long_term_candidate_repository_updates_status(self):
        repository = SqliteLongTermMemoryCandidateRepository(self._sqlite_factory())
        candidate = LongTermMemoryCandidate(
            scope_key="group:group-1",
            content="记住本群偏好调查线索",
            source_key="source-1",
        )
        repository.append_candidates([candidate])

        updated = repository.set_candidate_status(candidate, "accepted")
        pending_candidates = repository.list_candidates()
        all_candidates = repository.list_candidates(status=None)

        self.assertTrue(updated)
        self.assertEqual(pending_candidates, [])
        self.assertEqual(all_candidates[0].status, "accepted")

    def test_sqlite_long_term_candidate_repository_replaces_candidates(self):
        repository = SqliteLongTermMemoryCandidateRepository(self._sqlite_factory())
        repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="旧候选",
                    source_key="old",
                )
            ]
        )

        replaced_count = repository.replace_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="新候选",
                    status="accepted",
                    source_key="new",
                )
            ]
        )
        candidates = repository.list_candidates(status=None)

        self.assertEqual(replaced_count, 1)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].content, "新候选")
        self.assertEqual(candidates[0].status, "accepted")

    def test_maintenance_state_repositories_read_and_write_state(self):
        json_repository = JsonMaintenanceStateRepository(self.directory / "state.json")
        sqlite_repository = SqliteMaintenanceStateRepository(self._sqlite_factory())

        json_repository.save_state("memory_maintenance", {"processed_keys": ["a"]})
        sqlite_repository.save_state("memory_maintenance", {"processed_keys": ["b"]})

        self.assertEqual(
            json_repository.load_state("memory_maintenance")["processed_keys"],
            ["a"],
        )
        self.assertEqual(
            sqlite_repository.load_state("memory_maintenance")["processed_keys"],
            ["b"],
        )

    def test_migrate_json_long_term_memory_to_sqlite(self):
        source_path = self.directory / "long_term.json"
        source_path.write_text(
            json.dumps(
                {
                    "global": {"content": "全局长期设定"},
                    "legacy": "旧格式文本",
                    "empty": {"content": ""},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        factory = self._sqlite_factory()

        result = migrate_json_long_term_memory_to_sqlite(source_path, factory)

        repository = SqliteLongTermMemoryRepository(factory)
        self.assertEqual(result.scanned_count, 3)
        self.assertEqual(result.migrated_count, 2)
        self.assertEqual(result.skipped_count, 1)
        self.assertEqual(repository.get_memory("global"), "全局长期设定")
        self.assertEqual(repository.get_memory("legacy"), "旧格式文本")

    def test_migrate_json_long_term_memory_preserves_structured_entries(self):
        source_path = self.directory / "long_term.json"
        source_path.write_text(
            json.dumps(
                {
                    "group:group-1": {
                        "entries": [
                            {
                                "content": "本群偏好调查线索",
                                "category": "group_preference",
                                "tags": ["偏好", "调查"],
                                "importance": 1.4,
                            }
                        ]
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        factory = self._sqlite_factory()

        result = migrate_json_long_term_memory_to_sqlite(source_path, factory)

        repository = SqliteLongTermMemoryRepository(factory)
        entries = repository.find_memories(
            scope_keys=("group:group-1",),
            query="调查偏好",
        )
        self.assertEqual(result.migrated_count, 1)
        self.assertEqual(repository.get_memory("group:group-1"), "本群偏好调查线索")
        self.assertEqual(entries[0].category, "group_preference")
        self.assertIn("偏好", entries[0].tags)
        self.assertEqual(entries[0].importance, 1.4)

    def test_migrate_json_long_term_memory_keeps_existing_by_default(self):
        source_path = self.directory / "long_term.json"
        source_path.write_text(
            json.dumps({"global": {"content": "JSON 内容"}}, ensure_ascii=False),
            encoding="utf-8",
        )
        factory = self._sqlite_factory()
        repository = SqliteLongTermMemoryRepository(factory)
        repository.set_memory("global", "已有 SQLite 内容")

        skipped_result = migrate_json_long_term_memory_to_sqlite(source_path, factory)
        overwritten_result = migrate_json_long_term_memory_to_sqlite(
            source_path,
            factory,
            overwrite=True,
        )

        self.assertEqual(skipped_result.migrated_count, 0)
        self.assertEqual(skipped_result.skipped_count, 1)
        self.assertEqual(overwritten_result.migrated_count, 1)
        self.assertEqual(repository.get_memory("global"), "JSON 内容")

    def test_migrate_json_rolling_memory_to_sqlite(self):
        source_repository = JsonRollingMemoryRepository(self.directory / "sensory.json")
        source_repository.append_many(
            [
                {"role": "user", "content": "第一条"},
                {"role": "user", "content": "第二条"},
            ],
            trim=lambda records: records,
        )
        factory = self._sqlite_factory()

        result = migrate_json_rolling_memory_to_sqlite(
            self.directory / "sensory.json",
            factory,
            layer="sensory",
            max_entries=10,
            max_chars=1000,
        )

        repository = SqliteRollingMemoryRepository(factory, layer="sensory")
        self.assertEqual(result.scanned_count, 2)
        self.assertEqual(result.migrated_count, 2)
        self.assertEqual(
            [record["content"] for record in repository.list_records()],
            ["第一条", "第二条"],
        )

    def test_migrate_json_rolling_memory_reports_trimmed_records(self):
        source_repository = JsonRollingMemoryRepository(self.directory / "sensory.json")
        source_repository.append_many(
            [
                {"role": "user", "content": "第一条"},
                {"role": "user", "content": "第二条"},
                {"role": "user", "content": "第三条"},
            ],
            trim=lambda records: records,
        )
        factory = self._sqlite_factory()

        result = migrate_json_rolling_memory_to_sqlite(
            self.directory / "sensory.json",
            factory,
            layer="sensory",
            max_entries=2,
            max_chars=1000,
        )

        repository = SqliteRollingMemoryRepository(factory, layer="sensory")
        self.assertEqual(result.scanned_count, 3)
        self.assertEqual(result.migrated_count, 2)
        self.assertEqual(result.skipped_count, 1)
        self.assertEqual(
            [record["content"] for record in repository.list_records()],
            ["第二条", "第三条"],
        )

    def test_migrate_json_rolling_memory_keeps_existing_by_default(self):
        source_repository = JsonRollingMemoryRepository(self.directory / "sensory.json")
        source_repository.append_many(
            [{"role": "user", "content": "JSON 记忆"}],
            trim=lambda records: records,
        )
        factory = self._sqlite_factory()
        sqlite_repository = SqliteRollingMemoryRepository(factory, layer="sensory")
        sqlite_repository.append_many(
            [{"role": "user", "content": "SQLite 记忆"}],
            trim=lambda records: records,
        )

        skipped_result = migrate_json_rolling_memory_to_sqlite(
            self.directory / "sensory.json",
            factory,
            layer="sensory",
            max_entries=10,
            max_chars=1000,
        )
        overwritten_result = migrate_json_rolling_memory_to_sqlite(
            self.directory / "sensory.json",
            factory,
            layer="sensory",
            max_entries=10,
            max_chars=1000,
            overwrite=True,
        )

        self.assertEqual(skipped_result.skipped_count, 1)
        self.assertEqual(overwritten_result.migrated_count, 1)
        self.assertEqual(sqlite_repository.list_records()[0]["content"], "JSON 记忆")

    def test_migrate_json_long_term_candidates_to_sqlite(self):
        source_repository = JsonLongTermMemoryCandidateRepository(
            self.directory / "candidates.json"
        )
        source_repository.append_candidates(
            [
                LongTermMemoryCandidate(
                    scope_key="group:group-1",
                    content="候选记忆",
                    status="needs_review",
                    source_key="source-1",
                )
            ]
        )
        factory = self._sqlite_factory()

        result = migrate_json_long_term_candidates_to_sqlite(
            self.directory / "candidates.json",
            factory,
        )

        repository = SqliteLongTermMemoryCandidateRepository(factory)
        candidates = repository.list_candidates(status=None)
        self.assertEqual(result.scanned_count, 1)
        self.assertEqual(result.migrated_count, 1)
        self.assertEqual(candidates[0].content, "候选记忆")
        self.assertEqual(candidates[0].status, "needs_review")

    def test_migrate_json_maintenance_state_to_sqlite(self):
        source_repository = JsonMaintenanceStateRepository(self.directory / "state.json")
        source_repository.save_state(
            "memory_maintenance",
            {"processed_keys": ["key-1"], "last_processed_count": 1},
        )
        factory = self._sqlite_factory()

        result = migrate_json_maintenance_state_to_sqlite(
            self.directory / "state.json",
            factory,
            state_key="memory_maintenance",
        )

        repository = SqliteMaintenanceStateRepository(factory)
        state = repository.load_state("memory_maintenance")
        self.assertEqual(result.migrated_count, 1)
        self.assertEqual(state["processed_keys"], ["key-1"])
        self.assertEqual(state["last_processed_count"], 1)

    def _sqlite_factory(self):
        return LazySqliteMemoryConnectionFactory(
            SqliteMemoryConnectionSettings(database_path=self.directory / "memory.sqlite3")
        )


if __name__ == "__main__":
    unittest.main()
