import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nyar_bot.ai.knowledge_ingestion import (
    DOCUMENT_STATUS_ERROR,
    DOCUMENT_STATUS_INDEXED,
    KnowledgeIngestionError,
    KnowledgeIngestionService,
    KnowledgeIngestionSettings,
    SqliteKnowledgeDocumentRepository,
    read_safe_file_snapshot,
    resolve_knowledge_root,
    scan_knowledge_files,
    stable_document_id,
)
from nyar_bot.ai.retrieval import (
    CORPUS_TYPE_KNOWLEDGE,
    KnowledgeSource,
    LazySqliteRetrievalConnectionFactory,
    RetrievalConnectionSettings,
    RetrievalQuery,
    SqliteKnowledgeSourceRegistry,
    SqliteRetrievalIndex,
)


class _CountingEmbeddingProvider:
    dimension = 3
    model_fingerprint = "counting-passage-v1-d3"

    def __init__(self):
        self.document_texts = []

    def embed_documents(self, texts):
        batch = list(texts)
        self.document_texts.extend(batch)
        return [(1.0, 0.0, 0.0) for _text in batch]

    def embed_query(self, text):
        return (1.0, 0.0, 0.0)


class KnowledgeIngestionTest(unittest.TestCase):
    def setUp(self):
        self.temp_directory = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp_directory.name)
        self.knowledge_root = self.directory / "knowledge"
        self.knowledge_root.mkdir()
        self.factory = LazySqliteRetrievalConnectionFactory(
            RetrievalConnectionSettings(
                database_path=self.directory / "index.sqlite3"
            )
        )
        self.registry = SqliteKnowledgeSourceRegistry(self.factory)
        self.document_repository = SqliteKnowledgeDocumentRepository(self.factory)
        self.index = SqliteRetrievalIndex(self.factory)
        self.settings = KnowledgeIngestionSettings(
            max_file_bytes=1024 * 1024,
            max_document_chars=10000,
            max_pdf_pages=10,
            max_pdf_stream_bytes=1024 * 1024,
            chunk_chars=48,
            chunk_overlap_chars=12,
        )

    def tearDown(self):
        self.temp_directory.cleanup()

    def register_source(
        self,
        *,
        kb_id="kb-main",
        root=None,
        scope_key="group:g1",
    ):
        return self.registry.upsert_source(
            KnowledgeSource(
                kb_id=kb_id,
                root_path=str(root or self.knowledge_root),
                scope_key=scope_key,
            )
        )

    def build_service(self):
        return KnowledgeIngestionService(
            self.registry,
            self.document_repository,
            self.index,
            settings=self.settings,
        )

    def test_safe_scan_skips_hidden_sensitive_and_disallowed_entries(self):
        (self.knowledge_root / "visible.txt").write_text("公开资料", encoding="utf-8")
        (self.knowledge_root / "guide.md").write_text("规则说明", encoding="utf-8")
        (self.knowledge_root / ".hidden.md").write_text("隐藏", encoding="utf-8")
        (self.knowledge_root / "account.txt").write_text("敏感", encoding="utf-8")
        (self.knowledge_root / "config-notes.md").write_text("配置", encoding="utf-8")
        (self.knowledge_root / "image.png").write_bytes(b"png")
        hidden_directory = self.knowledge_root / ".git"
        hidden_directory.mkdir()
        (hidden_directory / "history.md").write_text("历史", encoding="utf-8")
        model_directory = self.knowledge_root / "models"
        model_directory.mkdir()
        (model_directory / "prompt.txt").write_text("模型", encoding="utf-8")

        result = scan_knowledge_files(
            self.knowledge_root,
            (".txt", ".md", ".pdf"),
        )

        self.assertEqual(
            [path.name for path in result.files],
            ["guide.md", "visible.txt"],
        )
        self.assertGreaterEqual(result.skipped_entries, 6)

    def test_rejects_unc_root_and_file_outside_registered_root(self):
        with self.assertRaisesRegex(KnowledgeIngestionError, "UNC"):
            resolve_knowledge_root(r"\\server\share\knowledge")

        outside = self.directory / "outside.txt"
        outside.write_text("越界内容", encoding="utf-8")
        with self.assertRaisesRegex(KnowledgeIngestionError, "越过注册根目录"):
            read_safe_file_snapshot(
                self.knowledge_root,
                outside,
                max_file_bytes=1024,
            )

    def test_scanner_never_follows_detected_reparse_point(self):
        link = self.knowledge_root / "linked.txt"
        link.write_text("模拟重解析点内容", encoding="utf-8")

        with patch(
            "nyar_bot.ai.knowledge_ingestion._is_reparse_point",
            side_effect=lambda path: path.name == "linked.txt",
        ):
            result = scan_knowledge_files(self.knowledge_root, (".txt",))

        self.assertEqual(result.files, ())
        self.assertEqual(result.skipped_entries, 1)

    def test_text_sync_creates_deterministic_chunks_and_relative_line_refs(self):
        self.register_source()
        document = self.knowledge_root / "rules.md"
        document.write_text(
            "# 调查规则\n"
            "第一条线索需要观察并记录房间内所有不自然的痕迹。\n"
            "第二条线索需要聆听走廊中反复出现的奇怪脚步声。\n"
            "第三条线索用于测试确定性切块和引用范围是否稳定。",
            encoding="utf-8-sig",
        )

        result = self.build_service().sync_source("kb-main")

        self.assertEqual(result.indexed_files, 1)
        self.assertEqual(result.failed_files, 0)
        self.assertGreaterEqual(result.written_chunks, 2)
        state = self.document_repository.get_document("kb-main", "rules.md")
        self.assertEqual(state.status, DOCUMENT_STATUS_INDEXED)
        self.assertEqual(
            state.document_id,
            stable_document_id("kb-main", "rules.md"),
        )
        records = self.index.list_records()
        self.assertEqual(len(records), result.written_chunks)
        self.assertTrue(all(record.document_id == state.document_id for record in records))
        self.assertTrue(all(record.source_ref.startswith("rules.md:L") for record in records))
        self.assertTrue(all(str(self.directory) not in record.source_ref for record in records))

    def test_second_sync_skips_unchanged_files_and_only_updates_changed_file(self):
        self.register_source()
        first = self.knowledge_root / "first.txt"
        second = self.knowledge_root / "second.md"
        first.write_text("苹果线索保持不变", encoding="utf-8")
        second.write_text("香蕉线索初始版本", encoding="utf-8")
        service = self.build_service()

        initial = service.sync_source("kb-main")
        repeated = service.sync_source("kb-main")
        second.write_text("香蕉线索修改后的版本", encoding="utf-8")
        changed = service.sync_source("kb-main")

        self.assertEqual(initial.indexed_files, 2)
        self.assertEqual(repeated.indexed_files, 0)
        self.assertEqual(repeated.unchanged_files, 2)
        self.assertEqual(repeated.written_chunks, 0)
        self.assertEqual(changed.indexed_files, 1)
        self.assertEqual(changed.unchanged_files, 1)
        self.assertEqual(changed.failed_files, 0)

    def test_vector_ingestion_batches_passages_without_reembedding_unchanged_file(self):
        self.register_source()
        (self.knowledge_root / "vector.md").write_text(
            "追逐规则要求比较移动率。\n失败的一方会逐步拉开距离。",
            encoding="utf-8",
        )
        provider = _CountingEmbeddingProvider()
        vector_index = SqliteRetrievalIndex(
            self.factory,
            provider,
            embedding_batch_size=2,
        )
        service = KnowledgeIngestionService(
            self.registry,
            self.document_repository,
            vector_index,
            settings=self.settings,
        )

        first = service.sync_source("kb-main")
        embedded_after_first = len(provider.document_texts)
        second = service.sync_source("kb-main")
        hits = vector_index.search_vector(
            RetrievalQuery(
                "追逐速度",
                ("group:g1",),
                corpus_types=(CORPUS_TYPE_KNOWLEDGE,),
                kb_ids=("kb-main",),
            ),
            provider.embed_query("追逐速度"),
        )

        self.assertEqual(first.indexed_files, 1)
        self.assertGreater(embedded_after_first, 0)
        self.assertEqual(second.indexed_files, 0)
        self.assertEqual(second.unchanged_files, 1)
        self.assertEqual(len(provider.document_texts), embedded_after_first)
        self.assertTrue(hits)
        self.assertEqual(hits[0].record.kb_id, "kb-main")

    def test_delete_and_rename_remove_every_old_chunk(self):
        self.register_source()
        old_path = self.knowledge_root / "old.txt"
        old_path.write_text("古老线索需要完整迁移", encoding="utf-8")
        service = self.build_service()
        service.sync_source("kb-main")
        old_record_ids = [record.record_id for record in self.index.list_records()]

        new_path = self.knowledge_root / "renamed.txt"
        old_path.rename(new_path)
        result = service.sync_source("kb-main")

        self.assertEqual(result.indexed_files, 1)
        self.assertEqual(result.deleted_files, 1)
        self.assertEqual(result.deleted_chunks, len(old_record_ids))
        self.assertTrue(all(self.index.get_record(record_id) is None for record_id in old_record_ids))
        self.assertIsNone(self.document_repository.get_document("kb-main", "old.txt"))
        self.assertIsNotNone(
            self.document_repository.get_document("kb-main", "renamed.txt")
        )
        self.assertTrue(
            all(
                record.source_ref.startswith("renamed.txt:")
                for record in self.index.list_records()
            )
        )

    def test_invalid_utf8_and_oversized_files_are_recorded_as_errors(self):
        self.register_source()
        invalid = self.knowledge_root / "invalid.txt"
        invalid.write_bytes(b"\xff\xfe\x00invalid")
        oversized = self.knowledge_root / "large.md"
        oversized.write_text("x" * 200, encoding="utf-8")
        settings = KnowledgeIngestionSettings(
            max_file_bytes=100,
            max_document_chars=1000,
            max_pdf_pages=10,
            max_pdf_stream_bytes=1024,
            chunk_chars=48,
            chunk_overlap_chars=12,
        )
        service = KnowledgeIngestionService(
            self.registry,
            self.document_repository,
            self.index,
            settings=settings,
        )

        result = service.sync_source("kb-main")

        self.assertEqual(result.failed_files, 2)
        self.assertEqual(result.indexed_files, 0)
        self.assertEqual(self.index.list_records(), [])
        states = self.document_repository.list_documents("kb-main")
        self.assertEqual({state.status for state in states}, {DOCUMENT_STATUS_ERROR})
        self.assertTrue(all(state.error_message for state in states))

    def test_pdf_with_text_layer_is_indexed_with_page_reference(self):
        self.register_source()
        pdf_path = self.knowledge_root / "manual.pdf"
        _write_text_pdf(pdf_path, "PDF clue on page one")

        result = self.build_service().sync_source("kb-main")

        self.assertEqual(result.failed_files, 0, result.errors)
        self.assertEqual(result.indexed_files, 1)
        records = self.index.list_records()
        self.assertTrue(any("PDF clue" in record.content for record in records))
        self.assertTrue(all(record.source_ref == "manual.pdf:p1" for record in records))

    def test_lexical_search_never_returns_other_scope_or_unlisted_kb(self):
        roots = {}
        for kb_id, scope_key in (
            ("kb-g1", "group:g1"),
            ("kb-g2", "group:g2"),
            ("kb-private", "private:user:u1"),
        ):
            root = self.directory / kb_id
            root.mkdir()
            (root / "clue.txt").write_text(
                f"共同线索只属于 {scope_key}",
                encoding="utf-8",
            )
            roots[kb_id] = root
            self.register_source(kb_id=kb_id, root=root, scope_key=scope_key)
            self.build_service().sync_source(kb_id)

        hits = self.index.search_lexical(
            RetrievalQuery(
                text="共同线索",
                allowed_scope_keys=("private:user:u1",),
                corpus_types=(CORPUS_TYPE_KNOWLEDGE,),
                kb_ids=("kb-private", "kb-g1", "kb-g2"),
                limit=20,
                candidate_limit=20,
            )
        )

        self.assertTrue(hits)
        self.assertEqual(
            {hit.record.scope_key for hit in hits},
            {"private:user:u1"},
        )
        self.assertEqual({hit.record.kb_id for hit in hits}, {"kb-private"})


def _write_text_pdf(path: Path, text: str) -> None:
    from pypdf import PdfWriter
    from pypdf.generic import (
        DecodedStreamObject,
        DictionaryObject,
        NameObject,
    )

    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_reference = writer._add_object(font)
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(
                {NameObject("/F1"): font_reference}
            )
        }
    )
    content = DecodedStreamObject()
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    content.set_data(f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(content)
    with path.open("wb") as file:
        writer.write(file)


if __name__ == "__main__":
    unittest.main()
