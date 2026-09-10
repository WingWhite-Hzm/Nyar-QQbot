import hashlib
import json
import tempfile
import unittest
import uuid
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

    def test_json_long_term_entries_receive_stable_index_metadata(self):
        repository = JsonLongTermMemoryRepository(self.directory / "long.json")
        repository.append_memory_entry(
            LongTermMemoryEntry(scope_key="global", content="长期稳定设定")
        )

        first_entry = repository.list_memory_entries("global")[0]
        second_entry = repository.list_memory_entries("global")[0]
        raw_entry = json.loads(
            (self.directory / "long.json").read_text(encoding="utf-8")
        )["global"]["entries"][0]

        self.assertEqual(first_entry.entry_id, second_entry.entry_id)
        self.assertEqual(str(uuid.UUID(first_entry.entry_id)), first_entry.entry_id)
        self.assertEqual(
            first_entry.content_hash,
            hashlib.sha256("长期稳定设定".encode("utf-8")).hexdigest(),
        )
        self.assertEqual(first_entry.index_status, "pending")
        self.assertEqual(raw_entry["entry_id"], first_entry.entry_id)
        self.assertEqual(raw_entry["content_hash"], first_entry.content_hash)

    def test_json_long_term_repository_updates_index_status_by_stable_id(self):
        repository = JsonLongTermMemoryRepository(self.directory / "long.json")
        repository.append_memory_entry(
            LongTermMemoryEntry(scope_key="global", content="待索引内容")
        )
        entry_id = repository.list_memory_entries("global")[0].entry_id

        updated = repository.set_memory_index_status(entry_id, "indexed")

        self.assertTrue(updated)
        self.assertEqual(
            repository.list_memory_entries("global")[0].index_status,
            "indexed",
        )

    def test_json_long_term_read_resets_stale_index_hash(self):
        entry_id = str(uuid.uuid4())
        memory_path = self.directory / "long.json"
        memory_path.write_text(
            json.dumps(
                {
                    "global": {
                        "entries": [
                            {
                                "entry_id": entry_id,
                                "content": "已修改正文",
                                "content_hash": hashlib.sha256(
                                    "旧正文".encode("utf-8")
                                ).hexdigest(),
                                "index_status": "indexed",
                            }
                        ]
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        entry = JsonLongTermMemoryRepository(memory_path).list_memory_entries(
            "global"
        )[0]

        self.assertEqual(entry.entry_id, entry_id)
        self.assertEqual(
            entry.content_hash,
            hashlib.sha256("已修改正文".encode("utf-8")).hexdigest(),
        )
        self.assertEqual(entry.index_status, "pending")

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

    def test_long_term_metadata_round_trips_and_affects_retrieval(self):
        repositories = (
            JsonLongTermMemoryRepository(self.directory / "metadata-long.json"),
            SqliteLongTermMemoryRepository(
                LazySqliteMemoryConnectionFactory(
                    SqliteMemoryConnectionSettings(
                        database_path=self.directory / "metadata-memory.sqlite3"
                    )
                )
            ),
        )
        for repository in repositories:
            with self.subTest(repository=type(repository).__name__):
                repository.append_memory_entry(
                    LongTermMemoryEntry(
                        scope_key="global",
                        content="已过期的高权重设定",
                        importance=5.0,
                        confidence=1.0,
                        polarity="positive",
                        expires_at="2000-01-01T00:00:00Z",
                    )
                )
                repository.append_memory_entry(
                    LongTermMemoryEntry(
                        scope_key="global",
                        content="低置信度设定",
                        importance=5.0,
                        confidence=0.1,
                        polarity="negative",
                        expires_at="2999-01-01T00:00:00Z",
                        supersedes_entry_id="legacy-entry",
                    )
                )
                repository.append_memory_entry(
                    LongTermMemoryEntry(
                        scope_key="global",
                        content="可信设定",
                        importance=1.0,
                        confidence=1.0,
                    )
                )

                entries = repository.find_memories(scope_keys=("global",))
                stored = repository.list_memory_entries("global")

                self.assertEqual(
                    [entry.content for entry in entries],
                    ["可信设定", "低置信度设定"],
                )
                low_confidence = next(
                    entry for entry in stored if entry.content == "低置信度设定"
                )
                self.assertEqual(low_confidence.confidence, 0.1)
                self.assertEqual(low_confidence.polarity, "negative")
                self.assertEqual(
                    low_confidence.expires_at,
                    "2999-01-01T00:00:00+00:00",
                )
                self.assertEqual(
                    low_confidence.supersedes_entry_id,
                    "legacy-entry",
                )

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
            action="supersede",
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
        self.assertEqual(candidates[0].action, "supersede")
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
            candidate_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(ai_long_term_memory_candidates)"
                ).fetchall()
            }
        finally:
            connection.close()

        self.assertIn("ai_rolling_memory_entries", tables)
        self.assertIn("ai_long_term_memories", tables)
        self.assertIn("ai_long_term_memory_entries", tables)
        self.assertIn("ai_long_term_memory_candidates", tables)
        self.assertIn("ai_memory_sources", tables)
        self.assertIn("ai_memory_maintenance_state", tables)
        self.assertTrue(
            {
                "action",
                "confidence",
                "polarity",
                "expires_at",
                "supersedes_entry_id",
                "resolution_target_entry_id",
                "resolution_before_content",
                "resolution_after_content",
                "resolved_at",
            }.issubset(candidate_columns)
        )
        self.assertEqual(version, SQLITE_SCHEMA_VERSION)

    def test_sqlite_schema_backfills_stable_long_term_entry_metadata(self):
        factory = self._sqlite_factory()
        connection = factory.connect()
        try:
            connection.execute(
                """
                CREATE TABLE ai_long_term_memory_entries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope_key TEXT NOT NULL,
                    content TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    visibility TEXT NOT NULL DEFAULT 'local',
                    importance REAL NOT NULL DEFAULT 1.0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(scope_key, content, category)
                )
                """
            )
            connection.execute(
                """
                INSERT INTO ai_long_term_memory_entries(scope_key, content, category)
                VALUES ('group:G-1', '旧版记忆', 'group_setting')
                """
            )
            connection.commit()

            initialize_sqlite_memory_schema(connection)
            first_row = connection.execute(
                """
                SELECT entry_id, content_hash, index_status
                FROM ai_long_term_memory_entries
                """
            ).fetchone()
            initialize_sqlite_memory_schema(connection)
            second_row = connection.execute(
                """
                SELECT entry_id, content_hash, index_status
                FROM ai_long_term_memory_entries
                """
            ).fetchone()
        finally:
            connection.close()

        self.assertEqual(first_row["entry_id"], second_row["entry_id"])
        self.assertEqual(str(uuid.UUID(first_row["entry_id"])), first_row["entry_id"])
        self.assertEqual(
            first_row["content_hash"],
            hashlib.sha256("旧版记忆".encode("utf-8")).hexdigest(),
        )
        self.assertEqual(first_row["index_status"], "pending")

    def test_sqlite_schema_resets_index_status_when_content_hash_is_stale(self):
        factory = self._sqlite_factory()
        connection = factory.connect()
        try:
            initialize_sqlite_memory_schema(connection)
            connection.execute(
                """
                INSERT INTO ai_long_term_memory_entries(
                    entry_id, scope_key, content, content_hash, index_status
                )
                VALUES (?, 'global', '修改后的正文', ?, 'indexed')
                """,
                (
                    str(uuid.uuid4()),
                    hashlib.sha256("修改前的正文".encode("utf-8")).hexdigest(),
                ),
            )
            connection.commit()

            initialize_sqlite_memory_schema(connection)
            row = connection.execute(
                """
                SELECT content_hash, index_status
                FROM ai_long_term_memory_entries
                """
            ).fetchone()
        finally:
            connection.close()

        self.assertEqual(
            row["content_hash"],
            hashlib.sha256("修改后的正文".encode("utf-8")).hexdigest(),
        )
        self.assertEqual(row["index_status"], "pending")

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

    def test_sqlite_long_term_entry_preserves_id_and_resets_stale_hash(self):
        repository = SqliteLongTermMemoryRepository(self._sqlite_factory())
        entry_id = str(uuid.uuid4())
        old_hash = hashlib.sha256("原始内容".encode("utf-8")).hexdigest()
        repository.append_memory_entry(
            LongTermMemoryEntry(
                scope_key="global",
                content="原始内容",
                entry_id=entry_id,
                content_hash=old_hash,
                index_status="indexed",
            )
        )

        repository.replace_memory_entries(
            "global",
            [
                LongTermMemoryEntry(
                    scope_key="global",
                    content="更新后的内容",
                    entry_id=entry_id,
                    content_hash=old_hash,
                    index_status="indexed",
                )
            ],
        )
        entry = repository.list_memory_entries("global")[0]

        self.assertEqual(entry.entry_id, entry_id)
        self.assertEqual(
            entry.content_hash,
            hashlib.sha256("更新后的内容".encode("utf-8")).hexdigest(),
        )
        self.assertEqual(entry.index_status, "pending")

    def test_sqlite_long_term_repository_updates_legacy_entry_index_status(self):
        repository = SqliteLongTermMemoryRepository(self._sqlite_factory())
        repository.set_memory("global", "旧版整段正式记忆")
        entry_id = repository.list_memory_entries("global")[0].entry_id

        updated = repository.set_memory_index_status(entry_id, "indexed")

        self.assertTrue(updated)
        entry = repository.list_memory_entries("global")[0]
        self.assertEqual(entry.entry_id, entry_id)
        self.assertEqual(entry.index_status, "indexed")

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
            action="forget_request",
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
        self.assertEqual(candidates[0].action, "forget_request")
        self.assertEqual(candidates[0].status, "pending")

    def test_candidate_metadata_round_trips_in_json_and_sqlite(self):
        repositories = (
            JsonLongTermMemoryCandidateRepository(
                self.directory / "metadata-candidates.json"
            ),
            SqliteLongTermMemoryCandidateRepository(
                LazySqliteMemoryConnectionFactory(
                    SqliteMemoryConnectionSettings(
                        database_path=self.directory / "metadata-candidates.sqlite3"
                    )
                )
            ),
        )
        for repository in repositories:
            with self.subTest(repository=type(repository).__name__):
                repository.append_candidates(
                    [
                        LongTermMemoryCandidate(
                            scope_key="group:group-1",
                            content="本群偏好安静的调查风格",
                            confidence=0.75,
                            polarity="positive",
                            expires_at="2999-01-01T00:00:00Z",
                            supersedes_entry_id="old-entry",
                            source_key="metadata-source",
                        )
                    ]
                )

                candidate = repository.list_candidates()[0]

                self.assertEqual(candidate.confidence, 0.75)
                self.assertEqual(candidate.polarity, "positive")
                self.assertEqual(
                    candidate.expires_at,
                    "2999-01-01T00:00:00+00:00",
                )
                self.assertEqual(candidate.supersedes_entry_id, "old-entry")

                updated = repository.set_candidate_resolution(
                    candidate,
                    status="resolved",
                    target_entry_id="target-entry",
                    before_content="旧记忆",
                    after_content="新记忆",
                    resolved_at="2026-09-10T01:02:03+00:00",
                )
                resolved = repository.list_candidates(status=None)[0]

                self.assertTrue(updated)
                self.assertEqual(resolved.status, "resolved")
                self.assertEqual(
                    resolved.resolution_target_entry_id,
                    "target-entry",
                )
                self.assertEqual(resolved.resolution_before_content, "旧记忆")
                self.assertEqual(resolved.resolution_after_content, "新记忆")
                self.assertEqual(
                    resolved.resolved_at,
                    "2026-09-10T01:02:03+00:00",
                )

    def test_candidate_resolution_rejects_stale_status_in_json_and_sqlite(self):
        repositories = (
            JsonLongTermMemoryCandidateRepository(
                self.directory / "stale-candidates.json"
            ),
            SqliteLongTermMemoryCandidateRepository(
                LazySqliteMemoryConnectionFactory(
                    SqliteMemoryConnectionSettings(
                        database_path=self.directory / "stale-candidates.sqlite3"
                    )
                )
            ),
        )
        for repository in repositories:
            with self.subTest(repository=type(repository).__name__):
                repository.append_candidates(
                    [
                        LongTermMemoryCandidate(
                            scope_key="group:group-1",
                            content="请忘记旧记忆",
                            action="forget_request",
                            source_key="stale-source",
                        )
                    ]
                )
                stale_candidate = repository.list_candidates()[0]
                repository.set_candidate_status(stale_candidate, "needs_review")

                updated = repository.set_candidate_resolution(
                    stale_candidate,
                    status="applying",
                    target_entry_id="target-entry",
                    before_content="旧记忆",
                    after_content="",
                )

                self.assertFalse(updated)
                self.assertEqual(
                    repository.list_candidates(status=None)[0].status,
                    "needs_review",
                )

    def test_sqlite_schema_adds_action_to_legacy_candidate_table(self):
        factory = self._sqlite_factory()
        connection = factory.connect()
        try:
            connection.execute(
                """
                CREATE TABLE ai_long_term_memory_candidates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope_key TEXT NOT NULL,
                    content TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    visibility TEXT NOT NULL DEFAULT 'local',
                    importance REAL NOT NULL DEFAULT 1.0,
                    source_type TEXT NOT NULL DEFAULT '',
                    source_key TEXT NOT NULL DEFAULT '',
                    source_scope_key TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(scope_key, content, source_key)
                )
                """
            )
            connection.execute(
                """
                INSERT INTO ai_long_term_memory_candidates(scope_key, content)
                VALUES ('group:group-1', '旧版候选')
                """
            )
            connection.commit()

            initialize_sqlite_memory_schema(connection)
            row = connection.execute(
                "SELECT action FROM ai_long_term_memory_candidates"
            ).fetchone()
        finally:
            connection.close()

        self.assertEqual(row["action"], "add")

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
