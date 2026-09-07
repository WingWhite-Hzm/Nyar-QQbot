import json
import tempfile
import unittest
from pathlib import Path

from nyar_bot.ai.rag_evaluation import (
    RagEvaluationCase,
    RagEvaluationDataset,
    RagEvaluationDocument,
    benchmark_rag_performance,
    evaluate_rag_quality,
    load_rag_evaluation_dataset,
    percentile,
)
from nyar_bot.ai.retrieval import RetrievalHit, RetrievalRecord


class _EvaluationStore:
    def find_knowledge(self, *, query, allowed_scope_keys, limit, kb_ids=()):
        if query.startswith("无答案"):
            return []
        index = int(query.split("-")[-1])
        record = RetrievalRecord(
            record_id=f"doc-{index}",
            corpus_type="knowledge",
            scope_key="global",
            kb_id="kb",
            content=f"标准答案 {index}",
            source_ref=f"rules/{index}.md:L1",
        )
        return [RetrievalHit(record, score=1.0)][:limit]


class RagEvaluationTest(unittest.TestCase):
    def test_quality_gate_accepts_fifty_answerable_cases(self):
        documents = tuple(
            RagEvaluationDocument(
                f"doc-{index}",
                "kb",
                "global",
                f"标准答案 {index}",
                f"rules/{index}.md:L1",
            )
            for index in range(50)
        )
        cases = tuple(
            RagEvaluationCase(
                f"case-{index}",
                f"问题-{index}",
                (),
                (f"doc-{index}",),
            )
            for index in range(50)
        ) + tuple(
            RagEvaluationCase(f"none-{index}", f"无答案-{index}", ())
            for index in range(10)
        )

        report = evaluate_rag_quality(
            _EvaluationStore(),
            RagEvaluationDataset("unit", documents, cases),
        )

        self.assertTrue(report.passed)
        self.assertEqual(report.answerable_cases, 50)
        self.assertEqual(report.recall_at_k, 1.0)
        self.assertEqual(report.mrr_at_k, 1.0)
        self.assertEqual(report.no_answer_injection_rate, 0.0)
        self.assertEqual(report.scope_leak_count, 0)
        self.assertEqual(report.citation_completeness, 1.0)

    def test_dataset_loader_validates_expected_record_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "eval.json"
            path.write_text(
                json.dumps(
                    {
                        "name": "sample",
                        "documents": [
                            {
                                "record_id": "doc",
                                "kb_id": "kb",
                                "scope_key": "global",
                                "content": "正文",
                                "source_ref": "doc.md:L1",
                            }
                        ],
                        "cases": [
                            {
                                "case_id": "case",
                                "query": "问题",
                                "allowed_scope_keys": [],
                                "expected_record_ids": ["missing"],
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "不存在的 record_id"):
                load_rag_evaluation_dataset(path)

    def test_performance_gate_uses_p95_and_minimum_corpus_size(self):
        report = benchmark_rag_performance(
            records=10_000,
            search=lambda _query: None,
            full_retrieval=lambda _query: None,
            queries=["q"] * 20,
        )

        self.assertTrue(report.passed)
        self.assertEqual(percentile([1, 2, 3, 100], 0.75), 3)


if __name__ == "__main__":
    unittest.main()
