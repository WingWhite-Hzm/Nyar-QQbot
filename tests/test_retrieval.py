import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nyar_bot.ai.retrieval import (
    CORPUS_TYPE_KNOWLEDGE,
    CORPUS_TYPE_MEMORY,
    GENERATION_STATUS_ACTIVE,
    GENERATION_STATUS_SUPERSEDED,
    EmbeddingProvider,
    HybridRetriever,
    KnowledgeSource,
    KnowledgeSourceRegistry,
    LazySqliteRetrievalConnectionFactory,
    ReciprocalRankHybridRetriever,
    RetrievalConnectionSettings,
    RetrievalError,
    RetrievalIndex,
    RetrievalQuery,
    RetrievalRecord,
    SqliteKnowledgeSourceRegistry,
    SqliteRetrievalIndex,
    initialize_sqlite_retrieval_schema,
)


class DeterministicFakeEmbeddingProvider:
    """不加载真实模型，方便精确复现 P1 的索引与隔离测试。"""

    dimension = 4
    model_fingerprint = "fake-embedding-v1-d4"

    def embed_documents(self, texts):
        return [self._embed(text) for text in texts]

    def embed_query(self, text):
        return self._embed(text)

    @staticmethod
    def _embed(text):
        normalized = str(text)
        if "苹果" in normalized:
            return (1.0, 0.0, 0.0, 0.0)
        if "香蕉" in normalized:
            return (0.0, 1.0, 0.0, 0.0)
        if "共同线索" in normalized:
            return (0.0, 0.0, 1.0, 0.0)
        return (0.0, 0.0, 0.0, 1.0)


class ThreeDimensionFakeEmbeddingProvider:
    dimension = 3
    model_fingerprint = "fake-embedding-v2-d3"

    def embed_documents(self, texts):
        return [(1.0, 0.0, 0.0) for _text in texts]

    def embed_query(self, text):
        return (1.0, 0.0, 0.0)


class TimeoutQueryEmbeddingProvider(DeterministicFakeEmbeddingProvider):
    def embed_query(self, text):
        raise TimeoutError("embedding timeout")


class RetrievalTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)
        self.database_path = self.directory / "index.sqlite3"
        self.factory = LazySqliteRetrievalConnectionFactory(
            RetrievalConnectionSettings(database_path=self.database_path)
        )
        self.provider = DeterministicFakeEmbeddingProvider()
        self.registry = SqliteKnowledgeSourceRegistry(self.factory)
        self.index = SqliteRetrievalIndex(
            self.factory,
            self.provider,
            embedding_batch_size=1,
        )

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_connection_factory_closes_database_when_extension_loading_fails(self):
        opened_connections = []
        real_connect = sqlite3.connect

        def tracked_connect(*args, **kwargs):
            connection = real_connect(*args, **kwargs)
            opened_connections.append(connection)
            return connection

        with (
            patch("nyar_bot.ai.retrieval.sqlite3.connect", side_effect=tracked_connect),
            patch(
                "nyar_bot.ai.retrieval._load_sqlite_vec",
                side_effect=RuntimeError("extension load failed"),
            ),
            self.assertRaisesRegex(RetrievalError, "RAG SQLite 连接失败"),
        ):
            self.factory.connect(load_vector_extension=True)

        self.assertEqual(len(opened_connections), 1)
        with self.assertRaises(sqlite3.ProgrammingError):
            opened_connections[0].execute("SELECT 1")

    def test_lexical_only_index_does_not_load_vector_extension(self):
        with patch(
            "nyar_bot.ai.retrieval._load_sqlite_vec",
            side_effect=AssertionError("lexical-only index loaded sqlite-vec"),
        ):
            lexical_index = SqliteRetrievalIndex(self.factory)
            self.assertIsNone(lexical_index.active_generation())

    def test_protocols_accept_sqlite_implementations(self):
        index: RetrievalIndex = self.index
        registry: KnowledgeSourceRegistry = self.registry
        retriever: HybridRetriever = ReciprocalRankHybridRetriever(
            index,
            self.provider,
        )
        provider: EmbeddingProvider = self.provider

        self.assertIsNone(index.active_generation())
        self.assertEqual(registry.list_sources(), [])
        self.assertEqual(provider.dimension, 4)
        self.assertIsInstance(retriever, ReciprocalRankHybridRetriever)

    def test_schema_is_independent_and_creates_dimensioned_vector_table(self):
        self.index.rebuild([])

        connection = sqlite3.connect(self.database_path)
        try:
            table_names = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
                ).fetchall()
            }
            schema_version = connection.execute(
                "SELECT version FROM rag_schema_version WHERE id = 1"
            ).fetchone()[0]
        finally:
            connection.close()

        self.assertEqual(schema_version, 2)
        self.assertIn("rag_sources", table_names)
        self.assertIn("rag_documents", table_names)
        self.assertIn("rag_index_generations", table_names)
        self.assertIn("rag_index_records", table_names)
        self.assertIn("rag_fts", table_names)
        self.assertIn("rag_embeddings_d4", table_names)
        self.assertNotIn("ai_long_term_memory_entries", table_names)

    def test_schema_v2_migrates_existing_p1_tables_before_creating_indexes(self):
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        try:
            connection.executescript(
                """
                CREATE TABLE rag_sources (
                    kb_id TEXT PRIMARY KEY,
                    root_path TEXT NOT NULL,
                    scope_key TEXT NOT NULL,
                    allowed_extensions_json TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE rag_index_generations (
                    generation_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    embedding_model_fingerprint TEXT NOT NULL,
                    embedding_dimension INTEGER NOT NULL,
                    record_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    activated_at TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE rag_index_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    generation_id TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    corpus_type TEXT NOT NULL,
                    scope_key TEXT NOT NULL,
                    kb_id TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    lexical_text TEXT NOT NULL,
                    source_ref TEXT NOT NULL DEFAULT '',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(generation_id, record_id)
                );
                """
            )
            initialize_sqlite_retrieval_schema(connection)
            generation_columns = {
                str(row["name"])
                for row in connection.execute(
                    "PRAGMA table_info(rag_index_generations)"
                ).fetchall()
            }
            record_columns = {
                str(row["name"])
                for row in connection.execute(
                    "PRAGMA table_info(rag_index_records)"
                ).fetchall()
            }
            version = connection.execute(
                "SELECT version FROM rag_schema_version WHERE id = 1"
            ).fetchone()[0]
        finally:
            connection.close()

        self.assertIn("vector_enabled", generation_columns)
        self.assertIn("document_id", record_columns)
        self.assertEqual(version, 2)

    def test_knowledge_source_registry_crud_and_reference_guard(self):
        stored = self.registry.upsert_source(
            KnowledgeSource(
                kb_id="rules",
                root_path="knowledge/rules",
                scope_key="group:g1",
                allowed_extensions=("TXT", ".md", "txt"),
            )
        )
        self.assertEqual(stored.allowed_extensions, (".txt", ".md"))
        self.assertEqual(self.registry.get_source("rules"), stored)

        updated = self.registry.upsert_source(
            KnowledgeSource(
                kb_id="rules",
                root_path="knowledge/new-rules",
                scope_key="group:g1",
                enabled=False,
            )
        )
        self.assertEqual(updated.root_path, "knowledge/new-rules")
        self.assertFalse(updated.enabled)
        self.assertEqual(self.registry.list_sources(include_disabled=False), [])

        self.registry.upsert_source(
            KnowledgeSource(
                kb_id="rules",
                root_path="knowledge/new-rules",
                scope_key="group:g1",
            )
        )
        self.index.upsert_records(
            [
                RetrievalRecord(
                    record_id="knowledge-1",
                    corpus_type=CORPUS_TYPE_KNOWLEDGE,
                    scope_key="group:g1",
                    kb_id="rules",
                    content="苹果规则资料",
                )
            ]
        )
        with self.assertRaisesRegex(RetrievalError, "仍被索引记录引用"):
            self.registry.delete_source("rules")

        self.assertEqual(self.index.delete_records(["knowledge-1"]), 1)
        self.assertTrue(self.registry.delete_source("rules"))
        self.assertIsNone(self.registry.get_source("rules"))

    def test_index_crud_updates_fts_vector_and_content_hash(self):
        self.registry.upsert_source(
            KnowledgeSource("rules", "knowledge/rules", "group:g1")
        )
        records = [
            RetrievalRecord(
                record_id="memory-1",
                corpus_type=CORPUS_TYPE_MEMORY,
                scope_key="group:g1",
                content="苹果是本群的重要线索",
                metadata={"entry_id": "memory-1"},
            ),
            RetrievalRecord(
                record_id="knowledge-1",
                corpus_type=CORPUS_TYPE_KNOWLEDGE,
                scope_key="group:g1",
                kb_id="rules",
                content="香蕉是规则书中的道具",
                source_ref="rules.md:12",
            ),
        ]

        self.assertEqual(self.index.upsert_records(records), 2)
        generation = self.index.active_generation()
        self.assertIsNotNone(generation)
        self.assertEqual(generation.record_count, 2)
        stored = self.index.get_record("memory-1")
        self.assertEqual(stored.content, "苹果是本群的重要线索")
        self.assertEqual(
            stored.content_hash,
            hashlib.sha256("苹果是本群的重要线索".encode("utf-8")).hexdigest(),
        )

        query = RetrievalQuery(
            text="苹果线索",
            allowed_scope_keys=("group:g1",),
            corpus_types=(CORPUS_TYPE_MEMORY, CORPUS_TYPE_KNOWLEDGE),
            kb_ids=("rules",),
        )
        lexical_ids = {
            hit.record.record_id for hit in self.index.search_lexical(query)
        }
        vector_ids = {
            hit.record.record_id
            for hit in self.index.search_vector(
                query,
                self.provider.embed_query(query.text),
            )
        }
        self.assertIn("memory-1", lexical_ids)
        self.assertIn("memory-1", vector_ids)

        self.index.upsert_records(
            [
                RetrievalRecord(
                    record_id="memory-1",
                    corpus_type=CORPUS_TYPE_MEMORY,
                    scope_key="group:g1",
                    content="香蕉替换了原来的内容",
                )
            ]
        )
        self.assertEqual(len(self.index.list_records()), 2)
        self.assertNotIn(
            "memory-1",
            {
                hit.record.record_id
                for hit in self.index.search_lexical(
                    RetrievalQuery(
                        text="苹果线索",
                        allowed_scope_keys=("group:g1",),
                    )
                )
            },
        )
        self.assertEqual(self.index.delete_records(["memory-1", "missing"]), 1)
        self.assertIsNone(self.index.get_record("memory-1"))
        self.assertEqual(self.index.active_generation().record_count, 1)

    def test_rebuild_atomically_switches_generation_and_can_prune_old_one(self):
        first = self.index.rebuild(
            [
                RetrievalRecord(
                    "old",
                    CORPUS_TYPE_MEMORY,
                    "global",
                    "苹果旧记忆",
                )
            ]
        )
        second = self.index.rebuild(
            [
                RetrievalRecord(
                    "new",
                    CORPUS_TYPE_MEMORY,
                    "global",
                    "香蕉新记忆",
                )
            ]
        )

        self.assertNotEqual(first.generation_id, second.generation_id)
        self.assertEqual(second.status, GENERATION_STATUS_ACTIVE)
        self.assertEqual([record.record_id for record in self.index.list_records()], ["new"])
        generations = self.index.list_generations()
        self.assertEqual(
            {
                generation.generation_id: generation.status
                for generation in generations
            },
            {
                first.generation_id: GENERATION_STATUS_SUPERSEDED,
                second.generation_id: GENERATION_STATUS_ACTIVE,
            },
        )
        self.assertEqual(self.index.prune_superseded_generations(), 1)
        self.assertEqual(len(self.index.list_generations()), 1)

    def test_rebuild_failure_rolls_back_and_keeps_previous_generation(self):
        original = self.index.rebuild(
            [
                RetrievalRecord(
                    "safe",
                    CORPUS_TYPE_MEMORY,
                    "global",
                    "苹果安全内容",
                )
            ]
        )
        connection = self.factory.connect()
        try:
            initialize_sqlite_retrieval_schema(connection)
            connection.execute(
                """
                CREATE TRIGGER fail_rebuild_before_insert
                BEFORE INSERT ON rag_index_records
                WHEN NEW.record_id = 'explode'
                BEGIN
                    SELECT RAISE(ABORT, 'forced rebuild failure');
                END
                """
            )
            connection.commit()
        finally:
            connection.close()

        with self.assertRaisesRegex(RetrievalError, "旧 generation 保持有效"):
            self.index.rebuild(
                [
                    RetrievalRecord(
                        "partial",
                        CORPUS_TYPE_MEMORY,
                        "global",
                        "先写入但应回滚",
                    ),
                    RetrievalRecord(
                        "explode",
                        CORPUS_TYPE_MEMORY,
                        "global",
                        "触发事务失败",
                    ),
                ]
            )

        active = self.index.active_generation()
        self.assertEqual(active.generation_id, original.generation_id)
        self.assertEqual([record.record_id for record in self.index.list_records()], ["safe"])
        self.assertEqual(len(self.index.list_generations()), 1)

    def test_generation_allows_dimension_change_only_through_rebuild(self):
        self.index.rebuild(
            [RetrievalRecord("old", CORPUS_TYPE_MEMORY, "global", "旧模型内容")]
        )
        changed_index = SqliteRetrievalIndex(
            self.factory,
            ThreeDimensionFakeEmbeddingProvider(),
        )

        with self.assertRaisesRegex(RetrievalError, "请先重建索引"):
            changed_index.upsert_records(
                [RetrievalRecord("blocked", CORPUS_TYPE_MEMORY, "global", "不能增量写")]
            )

        generation = changed_index.rebuild(
            [RetrievalRecord("new", CORPUS_TYPE_MEMORY, "global", "新模型内容")]
        )
        self.assertEqual(generation.embedding_dimension, 3)
        self.assertEqual(generation.embedding_model_fingerprint, "fake-embedding-v2-d3")
        self.assertEqual([record.record_id for record in changed_index.list_records()], ["new"])

    def test_lexical_only_generation_replaces_document_without_vectors(self):
        lexical_index = SqliteRetrievalIndex(self.factory)
        self.registry.upsert_source(
            KnowledgeSource("rules", "knowledge/rules", "group:g1")
        )
        document_id = "document-1"

        lexical_index.replace_document_records(
            document_id,
            [
                RetrievalRecord(
                    "chunk-old",
                    CORPUS_TYPE_KNOWLEDGE,
                    "group:g1",
                    "苹果旧资料",
                    kb_id="rules",
                    document_id=document_id,
                )
            ],
        )
        lexical_index.replace_document_records(
            document_id,
            [
                RetrievalRecord(
                    "chunk-new",
                    CORPUS_TYPE_KNOWLEDGE,
                    "group:g1",
                    "香蕉新资料",
                    kb_id="rules",
                    document_id=document_id,
                )
            ],
        )

        generation = lexical_index.active_generation()
        self.assertFalse(generation.vector_enabled)
        self.assertEqual(generation.embedding_model_fingerprint, "lexical-only-v1")
        self.assertIsNone(lexical_index.get_record("chunk-old"))
        self.assertIsNotNone(lexical_index.get_record("chunk-new"))
        self.assertEqual(
            lexical_index.search_vector(
                RetrievalQuery(
                    "香蕉",
                    ("group:g1",),
                    corpus_types=(CORPUS_TYPE_KNOWLEDGE,),
                    kb_ids=("rules",),
                ),
                (1.0,),
            ),
            [],
        )

    def test_document_replace_failure_restores_previous_chunks(self):
        lexical_index = SqliteRetrievalIndex(self.factory)
        self.registry.upsert_source(
            KnowledgeSource("rules", "knowledge/rules", "group:g1")
        )
        document_id = "document-rollback"
        lexical_index.replace_document_records(
            document_id,
            [
                RetrievalRecord(
                    "old-chunk",
                    CORPUS_TYPE_KNOWLEDGE,
                    "group:g1",
                    "旧资料仍应保留",
                    kb_id="rules",
                    document_id=document_id,
                )
            ],
        )
        connection = self.factory.connect()
        try:
            initialize_sqlite_retrieval_schema(connection)
            connection.execute(
                """
                CREATE TRIGGER fail_document_replace
                BEFORE INSERT ON rag_index_records
                WHEN NEW.record_id = 'explode-document'
                BEGIN
                    SELECT RAISE(ABORT, 'forced document failure');
                END
                """
            )
            connection.commit()
        finally:
            connection.close()

        with self.assertRaisesRegex(RetrievalError, "旧 chunks 已保留"):
            lexical_index.replace_document_records(
                document_id,
                [
                    RetrievalRecord(
                        "partial-document",
                        CORPUS_TYPE_KNOWLEDGE,
                        "group:g1",
                        "这条写入应回滚",
                        kb_id="rules",
                        document_id=document_id,
                    ),
                    RetrievalRecord(
                        "explode-document",
                        CORPUS_TYPE_KNOWLEDGE,
                        "group:g1",
                        "触发失败",
                        kb_id="rules",
                        document_id=document_id,
                    ),
                ],
            )

        self.assertIsNotNone(lexical_index.get_record("old-chunk"))
        self.assertIsNone(lexical_index.get_record("partial-document"))
        self.assertIsNone(lexical_index.get_record("explode-document"))

    def test_invalid_corpus_partition_and_query_are_rejected(self):
        self.registry.upsert_source(
            KnowledgeSource("rules", "knowledge/rules", "group:g1")
        )
        invalid_records = [
            RetrievalRecord("m", CORPUS_TYPE_MEMORY, "group:g1", "内容", kb_id="rules"),
            RetrievalRecord("k", CORPUS_TYPE_KNOWLEDGE, "group:g1", "内容"),
            RetrievalRecord("x", "candidate", "group:g1", "内容"),
        ]
        for record in invalid_records:
            with self.subTest(record=record.record_id):
                with self.assertRaises(RetrievalError):
                    self.index.upsert_records([record])

        with self.assertRaisesRegex(RetrievalError, "未注册 kb_id"):
            self.index.upsert_records(
                [
                    RetrievalRecord(
                        "missing-kb",
                        CORPUS_TYPE_KNOWLEDGE,
                        "group:g1",
                        "内容",
                        kb_id="missing",
                    )
                ]
            )
        with self.assertRaisesRegex(RetrievalError, "作用域与注册表不一致"):
            self.index.upsert_records(
                [
                    RetrievalRecord(
                        "wrong-scope",
                        CORPUS_TYPE_KNOWLEDGE,
                        "group:g2",
                        "内容",
                        kb_id="rules",
                    )
                ]
            )
        with self.assertRaisesRegex(RetrievalError, "allowed_scope_keys"):
            self.index.search_lexical(RetrievalQuery("内容", ()))
        with self.assertRaisesRegex(RetrievalError, "kb_ids 白名单"):
            self.index.search_lexical(
                RetrievalQuery(
                    "内容",
                    ("group:g1",),
                    corpus_types=(CORPUS_TYPE_KNOWLEDGE,),
                )
            )

    def test_hybrid_retrieval_enforces_full_scope_and_kb_matrix(self):
        scopes = (
            "global",
            "group:g1",
            "group:g2",
            "group_user:g1:u1",
            "group_user:g1:u2",
            "private:user:u1",
            "private:user:u2",
        )
        records = []
        kb_by_scope = {}
        for index, scope_key in enumerate(scopes):
            kb_id = f"kb-{index}"
            kb_by_scope[scope_key] = kb_id
            self.registry.upsert_source(
                KnowledgeSource(kb_id, f"knowledge/{index}", scope_key)
            )
            records.extend(
                [
                    RetrievalRecord(
                        f"memory-{index}",
                        CORPUS_TYPE_MEMORY,
                        scope_key,
                        f"共同线索 memory {index}",
                    ),
                    RetrievalRecord(
                        f"knowledge-{index}",
                        CORPUS_TYPE_KNOWLEDGE,
                        scope_key,
                        f"共同线索 knowledge {index}",
                        kb_id=kb_id,
                    ),
                ]
            )
        self.index.rebuild(records)
        retriever = ReciprocalRankHybridRetriever(self.index, self.provider)
        cases = (
            ("group-g1-u1", ("global", "group:g1", "group_user:g1:u1")),
            ("group-g1-u2", ("global", "group:g1", "group_user:g1:u2")),
            ("group-g2", ("global", "group:g2")),
            ("private-u1", ("global", "private:user:u1")),
            ("private-u2", ("global", "private:user:u2")),
        )
        for case_name, allowed_scopes in cases:
            with self.subTest(case=case_name):
                allowed_kb_ids = tuple(kb_by_scope[scope] for scope in allowed_scopes)
                hits = retriever.retrieve(
                    RetrievalQuery(
                        text="共同线索",
                        allowed_scope_keys=allowed_scopes,
                        corpus_types=(CORPUS_TYPE_MEMORY, CORPUS_TYPE_KNOWLEDGE),
                        kb_ids=allowed_kb_ids,
                        limit=50,
                        candidate_limit=50,
                    )
                )
                self.assertEqual(len(hits), len(allowed_scopes) * 2)
                self.assertTrue(
                    all(hit.record.scope_key in allowed_scopes for hit in hits)
                )
                self.assertTrue(
                    all(
                        hit.record.corpus_type == CORPUS_TYPE_MEMORY
                        or hit.record.kb_id in allowed_kb_ids
                        for hit in hits
                    )
                )

        private_hits = retriever.retrieve(
            RetrievalQuery(
                text="共同线索",
                allowed_scope_keys=("global", "private:user:u1"),
                corpus_types=(CORPUS_TYPE_MEMORY, CORPUS_TYPE_KNOWLEDGE),
                kb_ids=(kb_by_scope["global"], kb_by_scope["private:user:u1"]),
                limit=50,
                candidate_limit=50,
            )
        )
        self.assertFalse(
            any(hit.record.scope_key.startswith("group") for hit in private_hits)
        )

        self.assertEqual(
            retriever.retrieve(
                RetrievalQuery(
                    text="共同线索",
                    allowed_scope_keys=("group:g1",),
                    corpus_types=(CORPUS_TYPE_KNOWLEDGE,),
                    kb_ids=(kb_by_scope["group:g2"],),
                )
            ),
            [],
        )

    def test_hybrid_retriever_falls_back_to_lexical_on_embedding_timeout(self):
        self.index.rebuild(
            [
                RetrievalRecord(
                    "memory-timeout",
                    CORPUS_TYPE_MEMORY,
                    "private:user:u1",
                    "苹果是重要线索",
                )
            ]
        )
        errors = []
        retriever = ReciprocalRankHybridRetriever(
            self.index,
            TimeoutQueryEmbeddingProvider(),
            on_vector_error=errors.append,
        )

        with patch(
            "nyar_bot.ai.retrieval._load_sqlite_vec",
            side_effect=AssertionError("词法降级不应加载 sqlite-vec"),
        ):
            hits = retriever.retrieve(
                RetrievalQuery("苹果", ("private:user:u1",), limit=3)
            )

        self.assertEqual([hit.record.record_id for hit in hits], ["memory-timeout"])
        self.assertIsInstance(errors[0], TimeoutError)
        self.assertEqual(hits[0].lexical_rank, 1)
        self.assertIsNone(hits[0].vector_rank)

    def test_model_or_dimension_change_falls_back_until_atomic_rebuild(self):
        self.index.rebuild(
            [
                RetrievalRecord(
                    "memory-old-generation",
                    CORPUS_TYPE_MEMORY,
                    "global",
                    "香蕉档案",
                )
            ]
        )
        changed_provider = ThreeDimensionFakeEmbeddingProvider()
        changed_index = SqliteRetrievalIndex(self.factory, changed_provider)
        retriever = ReciprocalRankHybridRetriever(changed_index, changed_provider)

        hits = retriever.retrieve(RetrievalQuery("香蕉", ("global",), limit=3))

        self.assertEqual(
            [hit.record.record_id for hit in hits],
            ["memory-old-generation"],
        )
        self.assertIsNone(hits[0].vector_rank)

    def test_missing_or_damaged_vector_extension_keeps_lexical_results(self):
        self.index.rebuild(
            [
                RetrievalRecord(
                    "memory-vector-damaged",
                    CORPUS_TYPE_MEMORY,
                    "global",
                    "苹果应急档案",
                )
            ]
        )
        retriever = ReciprocalRankHybridRetriever(self.index, self.provider)

        with patch(
            "nyar_bot.ai.retrieval._load_sqlite_vec",
            side_effect=RuntimeError("damaged extension"),
        ):
            hits = retriever.retrieve(RetrievalQuery("苹果", ("global",), limit=3))

        self.assertEqual(
            [hit.record.record_id for hit in hits],
            ["memory-vector-damaged"],
        )
        self.assertEqual(hits[0].lexical_rank, 1)
        self.assertIsNone(hits[0].vector_rank)

    def test_vector_distance_gate_filters_unrelated_nearest_neighbor(self):
        self.index.rebuild(
            [
                RetrievalRecord(
                    "memory-apple",
                    CORPUS_TYPE_MEMORY,
                    "global",
                    "苹果档案",
                )
            ]
        )

        gated = ReciprocalRankHybridRetriever(
            self.index,
            self.provider,
            max_vector_distance=0.5,
        ).retrieve(RetrievalQuery("香蕉", ("global",), limit=3))
        permissive = ReciprocalRankHybridRetriever(
            self.index,
            self.provider,
            max_vector_distance=2.0,
        ).retrieve(RetrievalQuery("香蕉", ("global",), limit=3))

        self.assertEqual(gated, [])
        self.assertEqual([hit.record.record_id for hit in permissive], ["memory-apple"])


if __name__ == "__main__":
    unittest.main()
