import argparse
import json
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from nyar_bot.ai.knowledge_rag import (
    HybridKnowledgeStore,
    LexicalKnowledgeStore,
    build_knowledge_retrieval_components,
)
from nyar_bot.ai.rag_evaluation import (
    benchmark_rag_performance,
    evaluate_rag_quality,
    load_rag_evaluation_dataset,
)
from nyar_bot.ai.retrieval import (
    CORPUS_TYPE_KNOWLEDGE,
    KnowledgeSource,
    RetrievalQuery,
    RetrievalRecord,
)
from nyar_bot.config import load_ai_config


DEFAULT_DATASET_PATH = "resources/evals/rag_acceptance_zh.json"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="在临时索引中执行中文 RAG 质量、隔离、引用和性能验收。"
    )
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--dataset", default=DEFAULT_DATASET_PATH)
    parser.add_argument("--mode", choices=("lexical", "hybrid"), default="hybrid")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--performance-records", type=int, default=10_000)
    parser.add_argument("--performance-queries", type=int, default=30)
    parser.add_argument("--skip-performance", action="store_true")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args()

    if args.top_k <= 0:
        parser.error("--top-k 必须大于 0")
    if args.performance_records <= 0 or args.performance_queries <= 0:
        parser.error("性能记录数和查询数必须大于 0")

    dataset = load_rag_evaluation_dataset(args.dataset)
    base_config = load_ai_config(args.config)
    with tempfile.TemporaryDirectory(prefix="nyar-rag-eval-") as directory:
        config = replace(
            base_config,
            rag_index_path=str(Path(directory) / "evaluation.sqlite3"),
            rag_retrieval_mode=args.mode,
        )
        components = build_knowledge_retrieval_components(
            config,
            retrieval_mode=args.mode,
        )
        _register_dataset_sources(components.source_registry, dataset.documents)
        components.retrieval_index.rebuild(
            _dataset_records(dataset.documents)
        )
        if args.mode == "hybrid":
            store = HybridKnowledgeStore(
                components.source_registry,
                components.hybrid_retriever,
            )
        else:
            store = LexicalKnowledgeStore(
                components.source_registry,
                components.retrieval_index,
            )
        quality = evaluate_rag_quality(store, dataset, top_k=args.top_k)

        performance = None
        if not args.skip_performance:
            performance = _run_performance_benchmark(
                config,
                records=args.performance_records,
                query_count=args.performance_queries,
                mode=args.mode,
            )

    payload = {
        "quality": quality.as_dict(),
        "performance": performance.as_dict() if performance is not None else None,
        "passed": quality.passed and (performance is None or performance.passed),
    }
    if args.format == "json":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_text_report(payload)
    return 0 if payload["passed"] else 1


def _register_dataset_sources(registry, documents) -> None:
    sources: dict[str, str] = {}
    for document in documents:
        previous_scope = sources.setdefault(document.kb_id, document.scope_key)
        if previous_scope != document.scope_key:
            raise ValueError(f"同一 kb_id 不能跨作用域：{document.kb_id}")
    for kb_id, scope_key in sources.items():
        registry.upsert_source(
            KnowledgeSource(kb_id, f"evaluation/{kb_id}", scope_key)
        )


def _dataset_records(documents) -> list[RetrievalRecord]:
    return [
        RetrievalRecord(
            record_id=document.record_id,
            corpus_type=CORPUS_TYPE_KNOWLEDGE,
            scope_key=document.scope_key,
            kb_id=document.kb_id,
            content=document.content,
            source_ref=document.source_ref,
        )
        for document in documents
    ]


def _run_performance_benchmark(config, *, records: int, query_count: int, mode: str):
    performance_path = Path(config.rag_index_path).with_name("performance.sqlite3")
    performance_config = replace(config, rag_index_path=str(performance_path))
    components = build_knowledge_retrieval_components(
        performance_config,
        retrieval_mode=mode,
    )
    kb_id = "performance-kb"
    components.source_registry.upsert_source(
        KnowledgeSource(kb_id, "evaluation/performance", "global")
    )
    components.retrieval_index.rebuild(
        [
            RetrievalRecord(
                record_id=f"perf-{index}",
                corpus_type=CORPUS_TYPE_KNOWLEDGE,
                scope_key="global",
                kb_id=kb_id,
                content=(
                    f"性能基准记录编号 {index}，检索标记 perf-token-{index}，"
                    "用于验证一万条片段下的本地索引延迟。"
                ),
                source_ref=f"performance/{index}.md:L1",
            )
            for index in range(records)
        ]
    )
    queries = [
        f"查找性能基准记录 perf-token-{(index * 997) % records}"
        for index in range(query_count)
    ]

    def build_query(text: str) -> RetrievalQuery:
        return RetrievalQuery(
            text=text,
            allowed_scope_keys=("global",),
            corpus_types=(CORPUS_TYPE_KNOWLEDGE,),
            kb_ids=(kb_id,),
            limit=5,
            candidate_limit=20,
        )

    if mode == "hybrid":
        provider = components.embedding_provider
        retriever = components.hybrid_retriever
        embeddings = {query: provider.embed_query(query) for query in queries}
        search = lambda query: components.retrieval_index.search_vector(
            build_query(query),
            embeddings[query],
        )
        full_retrieval = lambda query: retriever.retrieve(build_query(query))
    else:
        search = lambda query: components.retrieval_index.search_lexical(
            build_query(query)
        )
        full_retrieval = search

    # 首次连接和 ONNX Session 初始化不计入稳态 p95。
    search(queries[0])
    full_retrieval(queries[0])
    return benchmark_rag_performance(
        records=records,
        search=search,
        full_retrieval=full_retrieval,
        queries=queries,
    )


def _print_text_report(payload: dict) -> None:
    quality = payload["quality"]
    print("RAG 中文质量与安全验收")
    print(
        f"- answerable={quality['answerable_cases']} no_answer={quality['no_answer_cases']} "
        f"Recall@{quality['top_k']}={quality['recall_at_k']:.3f} "
        f"MRR@{quality['top_k']}={quality['mrr_at_k']:.3f}"
    )
    print(
        f"- no_answer_injection={quality['no_answer_injection_rate']:.3f} "
        f"scope_leaks={quality['scope_leak_count']} "
        f"citations={quality['citation_completeness']:.3f} "
        f"absolute_path_exposures={quality['absolute_path_exposure_count']}"
    )
    print(f"- quality_query_p95={quality['query_p95_ms']:.3f} ms")
    performance = payload["performance"]
    if performance is not None:
        print(
            f"- records={performance['records']} search_p95="
            f"{performance['search_p95_ms']:.3f} ms "
            f"full_retrieval_p95={performance['full_retrieval_p95_ms']:.3f} ms"
        )
    print("PASS" if payload["passed"] else "FAIL")


if __name__ == "__main__":
    raise SystemExit(main())
