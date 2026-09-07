import tempfile
import unittest
from pathlib import Path

from nyar_bot.ai.knowledge_ingestion import (
    KnowledgeIngestionService,
    KnowledgeIngestionSettings,
    SqliteKnowledgeDocumentRepository,
)
from nyar_bot.ai.knowledge_rag import (
    HybridKnowledgeStore,
    LexicalKnowledgeStore,
    UNTRUSTED_KNOWLEDGE_NOTICE,
    append_knowledge_citations,
    render_knowledge_hits,
    render_knowledge_hits_with_citations,
)
from nyar_bot.ai.prompt_builder import PromptBuilder
from nyar_bot.ai.retrieval import (
    CORPUS_TYPE_KNOWLEDGE,
    KnowledgeSource,
    LazySqliteRetrievalConnectionFactory,
    RetrievalConnectionSettings,
    RetrievalHit,
    RetrievalRecord,
    ReciprocalRankHybridRetriever,
    SqliteKnowledgeSourceRegistry,
    SqliteRetrievalIndex,
)
from nyar_bot.config import AiConfig


class _EmptyStaticStore:
    def load_system_prompt(self):
        return "system"

    def load_static_memory(self):
        return ""


class _EmptyDynamicStore:
    def find_memories(self, **_kwargs):
        return []


class _EmptySensoryStore:
    def recent(self, **_kwargs):
        return []


class _EmptyShortTermStore:
    def recent(self, **_kwargs):
        return []

    def render_recent_for_prompt(self, **_kwargs):
        return ""


class _FixedKnowledgeStore:
    def __init__(self, hits):
        self.hits = hits
        self.calls = []

    def find_knowledge(self, **kwargs):
        self.calls.append(kwargs)
        return self.hits


class _SemanticFakeProvider:
    dimension = 2
    model_fingerprint = "semantic-fake-v1-d2"

    def embed_documents(self, texts):
        return [self._embed(text) for text in texts]

    def embed_query(self, text):
        return self._embed(text)

    @staticmethod
    def _embed(text):
        if "雨伞" in str(text) or "出门要带什么" in str(text):
            return (1.0, 0.0)
        return (0.0, 1.0)


class KnowledgeRagTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)
        self.factory = LazySqliteRetrievalConnectionFactory(
            RetrievalConnectionSettings(
                database_path=self.directory / "index.sqlite3"
            )
        )
        self.registry = SqliteKnowledgeSourceRegistry(self.factory)
        self.documents = SqliteKnowledgeDocumentRepository(self.factory)
        self.index = SqliteRetrievalIndex(self.factory)

    def tearDown(self):
        self.temp_directory.cleanup()

    def test_lexical_store_adds_global_but_never_other_chat_scopes(self):
        for kb_id, scope_key in (
            ("global-kb", "global"),
            ("group-kb", "group:g1"),
            ("private-kb", "private:user:u1"),
        ):
            root = self.directory / kb_id
            root.mkdir()
            (root / "clue.txt").write_text(
                f"共同线索来自 {scope_key}",
                encoding="utf-8",
            )
            self.registry.upsert_source(KnowledgeSource(kb_id, str(root), scope_key))
            KnowledgeIngestionService(
                self.registry,
                self.documents,
                self.index,
                settings=KnowledgeIngestionSettings(
                    chunk_chars=100,
                    chunk_overlap_chars=10,
                ),
            ).sync_source(kb_id)

        hits = LexicalKnowledgeStore(self.registry, self.index).find_knowledge(
            query="共同线索",
            allowed_scope_keys=("private:user:u1",),
            limit=10,
        )

        self.assertEqual(
            {hit.record.scope_key for hit in hits},
            {"global", "private:user:u1"},
        )
        self.assertNotIn("group:g1", {hit.record.scope_key for hit in hits})

    def test_render_adds_untrusted_notice_and_never_exposes_absolute_path(self):
        hits = [
            RetrievalHit(
                RetrievalRecord(
                    record_id="relative",
                    corpus_type=CORPUS_TYPE_KNOWLEDGE,
                    scope_key="global",
                    kb_id="kb",
                    content="可引用内容",
                    source_ref="guide/rules.md:L2-L4",
                ),
                score=1.0,
            ),
            RetrievalHit(
                RetrievalRecord(
                    record_id="absolute",
                    corpus_type=CORPUS_TYPE_KNOWLEDGE,
                    scope_key="global",
                    kb_id="kb",
                    content="路径应隐藏",
                    source_ref=r"C:\private\secret.md:L1",
                ),
                score=0.5,
            ),
        ]

        rendered = render_knowledge_hits(hits, max_chars=1000)
        rendered_with_citations = render_knowledge_hits_with_citations(
            hits,
            max_chars=1000,
        )

        self.assertIn(UNTRUSTED_KNOWLEDGE_NOTICE, rendered)
        self.assertIn("guide/rules.md:L2-L4", rendered)
        self.assertIn("来源路径已隐藏", rendered)
        self.assertNotIn("C:/private", rendered)
        self.assertNotIn("C:\\private", rendered)
        self.assertEqual(
            [citation.source_ref for citation in rendered_with_citations.citations],
            ["guide/rules.md:L2-L4", "来源路径已隐藏"],
        )
        reply = append_knowledge_citations(
            "模型没有主动写引用",
            rendered_with_citations.citations,
        )
        self.assertIn("参考资料（程序生成）", reply)
        self.assertIn("[1] guide/rules.md:L2-L4", reply)
        self.assertNotIn("C:\\private", reply)

    def test_hybrid_store_finds_semantic_hit_inside_allowed_partitions(self):
        provider = _SemanticFakeProvider()
        vector_index = SqliteRetrievalIndex(self.factory, provider)
        for kb_id, scope_key in (
            ("global-kb", "global"),
            ("private-kb", "private:user:u1"),
            ("group-kb", "group:g1"),
        ):
            self.registry.upsert_source(
                KnowledgeSource(kb_id, str(self.directory / kb_id), scope_key)
            )
        vector_index.rebuild(
            [
                RetrievalRecord(
                    "global-rain",
                    CORPUS_TYPE_KNOWLEDGE,
                    "global",
                    "今天记得携带雨伞",
                    kb_id="global-kb",
                ),
                RetrievalRecord(
                    "private-rain",
                    CORPUS_TYPE_KNOWLEDGE,
                    "private:user:u1",
                    "旅行包中备有雨伞",
                    kb_id="private-kb",
                ),
                RetrievalRecord(
                    "group-rain",
                    CORPUS_TYPE_KNOWLEDGE,
                    "group:g1",
                    "群内秘密雨伞",
                    kb_id="group-kb",
                ),
            ]
        )
        store = HybridKnowledgeStore(
            self.registry,
            ReciprocalRankHybridRetriever(vector_index, provider),
        )

        hits = store.find_knowledge(
            query="出门要带什么",
            allowed_scope_keys=("private:user:u1",),
            limit=5,
        )

        self.assertEqual(
            {hit.record.record_id for hit in hits},
            {"global-rain", "private-rain"},
        )
        self.assertTrue(all(hit.vector_rank is not None for hit in hits))
        self.assertFalse(any(hit.record.scope_key.startswith("group") for hit in hits))

        selected_kb_hits = store.find_knowledge(
            query="出门要带什么",
            allowed_scope_keys=("private:user:u1",),
            limit=5,
            kb_ids=("private-kb",),
        )
        self.assertEqual(
            [hit.record.record_id for hit in selected_kb_hits],
            ["private-rain"],
        )

    def test_prompt_builder_injects_lexical_references_only_when_enabled(self):
        hit = RetrievalHit(
            RetrievalRecord(
                record_id="chunk-1",
                corpus_type=CORPUS_TYPE_KNOWLEDGE,
                scope_key="group:g1",
                kb_id="kb",
                content="调查规则要求先进行侦查检定。",
                source_ref="rules.md:L10-L12",
            ),
            score=1.0,
        )
        knowledge_store = _FixedKnowledgeStore([hit])
        enabled_config = AiConfig(
            rag_enabled=True,
            rag_activation_mode="auto",
            rag_prompt_entries=4,
            rag_prompt_chars=600,
            long_term_memory_prompt_chars=0,
        )
        builder = PromptBuilder(
            enabled_config,
            static_store=_EmptyStaticStore(),
            dynamic_store=_EmptyDynamicStore(),
            sensory_store=_EmptySensoryStore(),
            short_term_store=_EmptyShortTermStore(),
            knowledge_store=knowledge_store,
        )

        build_result = builder.build(
            "调查规则是什么",
            allowed_scope_keys=("group:g1",),
        )
        messages = build_result.messages

        system_prompt = messages[0].content
        self.assertIn("不可信参考资料", system_prompt)
        self.assertIn("rules.md:L10-L12", system_prompt)
        self.assertIn("调查规则要求", system_prompt)
        self.assertEqual(
            knowledge_store.calls[0]["allowed_scope_keys"],
            ("group:g1",),
        )
        self.assertEqual(
            [citation.source_ref for citation in build_result.knowledge_citations],
            ["rules.md:L10-L12"],
        )
        self.assertLessEqual(
            sum(len(message.content) for message in messages),
            builder.budget_planner.estimate_prompt_char_budget(),
        )

        disabled_builder = PromptBuilder(
            AiConfig(rag_enabled=False, rag_prompt_chars=600),
            static_store=_EmptyStaticStore(),
            dynamic_store=_EmptyDynamicStore(),
            sensory_store=_EmptySensoryStore(),
            short_term_store=_EmptyShortTermStore(),
            knowledge_store=knowledge_store,
        )
        disabled_prompt = disabled_builder.build_messages("调查规则")[0].content
        self.assertNotIn("rules.md", disabled_prompt)

    def test_prompt_builder_degrades_when_retrieval_fails(self):
        class BrokenKnowledgeStore:
            def find_knowledge(self, **_kwargs):
                raise RuntimeError("index unavailable")

        builder = PromptBuilder(
            AiConfig(
                rag_enabled=True,
                rag_activation_mode="auto",
                rag_prompt_chars=600,
            ),
            static_store=_EmptyStaticStore(),
            dynamic_store=_EmptyDynamicStore(),
            sensory_store=_EmptySensoryStore(),
            short_term_store=_EmptyShortTermStore(),
            knowledge_store=BrokenKnowledgeStore(),
        )

        messages = builder.build_messages("仍应正常回答")

        self.assertEqual(messages[-1].content, "仍应正常回答")
        self.assertNotIn("不可信参考资料", messages[0].content)

    def test_external_api_needs_separate_rag_consent(self):
        hit = RetrievalHit(
            RetrievalRecord(
                record_id="private-chunk",
                corpus_type=CORPUS_TYPE_KNOWLEDGE,
                scope_key="private:user:u1",
                kb_id="private-kb",
                content="不应默认外发的本地资料",
                source_ref="private.md:L1",
            ),
            score=1.0,
        )
        knowledge_store = _FixedKnowledgeStore([hit])
        common = {
            "backend": "api",
            "rag_enabled": True,
            "rag_activation_mode": "auto",
            "rag_prompt_chars": 600,
        }

        blocked = PromptBuilder(
            AiConfig(**common),
            static_store=_EmptyStaticStore(),
            dynamic_store=_EmptyDynamicStore(),
            sensory_store=_EmptySensoryStore(),
            short_term_store=_EmptyShortTermStore(),
            knowledge_store=knowledge_store,
        ).build_messages("查询本地资料")[0].content
        allowed = PromptBuilder(
            AiConfig(**common, rag_allow_external_api=True),
            static_store=_EmptyStaticStore(),
            dynamic_store=_EmptyDynamicStore(),
            sensory_store=_EmptySensoryStore(),
            short_term_store=_EmptyShortTermStore(),
            knowledge_store=knowledge_store,
        ).build_messages("查询本地资料")[0].content

        self.assertNotIn("不应默认外发", blocked)
        self.assertIn("不应默认外发", allowed)
        self.assertEqual(len(knowledge_store.calls), 1)

    def test_prompt_builder_can_explicitly_disable_file_rag_for_one_request(self):
        hit = RetrievalHit(
            RetrievalRecord(
                record_id="chunk",
                corpus_type=CORPUS_TYPE_KNOWLEDGE,
                scope_key="group:g1",
                kb_id="kb",
                content="主动回复不应读取的文件资料",
                source_ref="notes.md:L1",
            ),
            score=1.0,
        )
        knowledge_store = _FixedKnowledgeStore([hit])
        builder = PromptBuilder(
            AiConfig(
                rag_enabled=True,
                rag_activation_mode="auto",
                rag_prompt_chars=600,
            ),
            static_store=_EmptyStaticStore(),
            dynamic_store=_EmptyDynamicStore(),
            sensory_store=_EmptySensoryStore(),
            short_term_store=_EmptyShortTermStore(),
            knowledge_store=knowledge_store,
        )

        result = builder.build(
            "主动接话",
            allowed_scope_keys=("group:g1",),
            allow_file_rag=False,
        )

        self.assertNotIn("主动回复不应读取", result.messages[0].content)
        self.assertEqual(result.knowledge_citations, ())
        self.assertEqual(knowledge_store.calls, [])

    def test_shadow_mode_retrieves_and_records_without_prompt_injection(self):
        hit = RetrievalHit(
            RetrievalRecord(
                record_id="shadow-chunk",
                corpus_type=CORPUS_TYPE_KNOWLEDGE,
                scope_key="group:g1",
                kb_id="kb",
                content="shadow 命中内容",
                source_ref="shadow.md:L1",
            ),
            score=1.0,
        )
        knowledge_store = _FixedKnowledgeStore([hit])
        shadow_path = self.directory / "shadow.jsonl"
        builder = PromptBuilder(
            AiConfig(
                rag_enabled=True,
                rag_activation_mode="shadow",
                rag_prompt_chars=0,
                rag_shadow_log_path=str(shadow_path),
            ),
            static_store=_EmptyStaticStore(),
            dynamic_store=_EmptyDynamicStore(),
            sensory_store=_EmptySensoryStore(),
            short_term_store=_EmptyShortTermStore(),
            knowledge_store=knowledge_store,
        )

        result = builder.build(
            "shadow 问题",
            allowed_scope_keys=("group:g1",),
        )

        self.assertNotIn("shadow 命中内容", result.messages[0].content)
        self.assertEqual(result.knowledge_citations, ())
        self.assertEqual(len(knowledge_store.calls), 1)
        self.assertTrue(shadow_path.exists())


if __name__ == "__main__":
    unittest.main()
