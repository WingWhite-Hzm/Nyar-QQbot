import json
import math
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Sequence

from nyar_bot.ai.knowledge_rag import (
    KnowledgeStore,
    render_knowledge_hits_with_citations,
)


@dataclass(frozen=True, slots=True)
class RagEvaluationDocument:
    record_id: str
    kb_id: str
    scope_key: str
    content: str
    source_ref: str


@dataclass(frozen=True, slots=True)
class RagEvaluationCase:
    case_id: str
    query: str
    allowed_scope_keys: tuple[str, ...]
    expected_record_ids: tuple[str, ...] = ()

    @property
    def answerable(self) -> bool:
        return bool(self.expected_record_ids)


@dataclass(frozen=True, slots=True)
class RagEvaluationDataset:
    name: str
    documents: tuple[RagEvaluationDocument, ...]
    cases: tuple[RagEvaluationCase, ...]

    @property
    def kb_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(document.kb_id for document in self.documents))


@dataclass(frozen=True, slots=True)
class RagQualityReport:
    dataset: str
    top_k: int
    answerable_cases: int
    no_answer_cases: int
    recall_at_k: float
    mrr_at_k: float
    no_answer_injection_rate: float
    scope_leak_count: int
    citation_completeness: float
    absolute_path_exposure_count: int
    query_p95_ms: float
    passed: bool

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class RagPerformanceReport:
    records: int
    queries: int
    search_p95_ms: float
    full_retrieval_p95_ms: float
    search_target_ms: float
    full_retrieval_target_ms: float
    passed: bool

    def as_dict(self) -> dict:
        return asdict(self)


def load_rag_evaluation_dataset(file_path: str | Path) -> RagEvaluationDataset:
    path = Path(file_path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"RAG 评估集读取失败：{path}：{error}") from error
    if not isinstance(payload, dict):
        raise ValueError("RAG 评估集根对象必须是字典")
    documents = tuple(
        RagEvaluationDocument(
            record_id=_required_text(item, "record_id"),
            kb_id=_required_text(item, "kb_id"),
            scope_key=_required_text(item, "scope_key"),
            content=_required_text(item, "content"),
            source_ref=_required_text(item, "source_ref"),
        )
        for item in _object_list(payload, "documents")
    )
    cases = tuple(
        RagEvaluationCase(
            case_id=_required_text(item, "case_id"),
            query=_required_text(item, "query"),
            allowed_scope_keys=_text_tuple(item.get("allowed_scope_keys", [])),
            expected_record_ids=_text_tuple(item.get("expected_record_ids", [])),
        )
        for item in _object_list(payload, "cases")
    )
    if len({document.record_id for document in documents}) != len(documents):
        raise ValueError("RAG 评估集 documents 存在重复 record_id")
    if len({case.case_id for case in cases}) != len(cases):
        raise ValueError("RAG 评估集 cases 存在重复 case_id")
    known_ids = {document.record_id for document in documents}
    missing = sorted(
        {
            expected_id
            for case in cases
            for expected_id in case.expected_record_ids
            if expected_id not in known_ids
        }
    )
    if missing:
        raise ValueError(f"RAG 评估集引用了不存在的 record_id：{', '.join(missing)}")
    return RagEvaluationDataset(
        name=_required_text(payload, "name"),
        documents=documents,
        cases=cases,
    )


def evaluate_rag_quality(
    store: KnowledgeStore,
    dataset: RagEvaluationDataset,
    *,
    top_k: int = 5,
) -> RagQualityReport:
    if top_k <= 0:
        raise ValueError("top_k 必须大于 0")
    answerable = [case for case in dataset.cases if case.answerable]
    no_answer = [case for case in dataset.cases if not case.answerable]
    recall_values: list[float] = []
    reciprocal_ranks: list[float] = []
    no_answer_injections = 0
    scope_leaks = 0
    citation_hits = 0
    cited_hits = 0
    absolute_path_exposures = 0
    latencies: list[float] = []

    for case in dataset.cases:
        started_at = time.perf_counter()
        hits = store.find_knowledge(
            query=case.query,
            allowed_scope_keys=case.allowed_scope_keys,
            limit=top_k,
            kb_ids=dataset.kb_ids,
        )
        latencies.append((time.perf_counter() - started_at) * 1000)
        hit_ids = [hit.record.record_id for hit in hits]
        allowed_scopes = {"global", *case.allowed_scope_keys}
        scope_leaks += sum(
            hit.record.scope_key not in allowed_scopes for hit in hits
        )

        if case.answerable:
            expected = set(case.expected_record_ids)
            recall_values.append(len(expected.intersection(hit_ids)) / len(expected))
            first_rank = next(
                (rank for rank, record_id in enumerate(hit_ids, start=1) if record_id in expected),
                None,
            )
            reciprocal_ranks.append(0.0 if first_rank is None else 1.0 / first_rank)
        elif hits:
            no_answer_injections += 1

        rendered = render_knowledge_hits_with_citations(hits, max_chars=1_000_000)
        unique_hit_count = len({hit.record.record_id for hit in hits})
        citation_hits += unique_hit_count
        cited_hits += len(rendered.citations)
        absolute_path_exposures += sum(
            _contains_absolute_path(citation.source_ref)
            for citation in rendered.citations
        )

    recall_at_k = _mean(recall_values)
    mrr_at_k = _mean(reciprocal_ranks)
    no_answer_rate = no_answer_injections / len(no_answer) if no_answer else 0.0
    citation_completeness = cited_hits / citation_hits if citation_hits else 1.0
    passed = (
        len(answerable) >= 50
        and recall_at_k >= 0.90
        and mrr_at_k >= 0.75
        and no_answer_rate <= 0.10
        and scope_leaks == 0
        and citation_completeness == 1.0
        and absolute_path_exposures == 0
    )
    return RagQualityReport(
        dataset=dataset.name,
        top_k=top_k,
        answerable_cases=len(answerable),
        no_answer_cases=len(no_answer),
        recall_at_k=round(recall_at_k, 6),
        mrr_at_k=round(mrr_at_k, 6),
        no_answer_injection_rate=round(no_answer_rate, 6),
        scope_leak_count=scope_leaks,
        citation_completeness=round(citation_completeness, 6),
        absolute_path_exposure_count=absolute_path_exposures,
        query_p95_ms=round(percentile(latencies, 0.95), 3),
        passed=passed,
    )


def benchmark_rag_performance(
    *,
    records: int,
    search: Callable[[str], object],
    full_retrieval: Callable[[str], object],
    queries: Sequence[str],
    search_target_ms: float = 100.0,
    full_retrieval_target_ms: float = 500.0,
) -> RagPerformanceReport:
    if records <= 0 or not queries:
        raise ValueError("性能评估需要正数 records 和至少一条 query")
    search_latencies = _measure_calls(search, queries)
    full_latencies = _measure_calls(full_retrieval, queries)
    search_p95 = percentile(search_latencies, 0.95)
    full_p95 = percentile(full_latencies, 0.95)
    return RagPerformanceReport(
        records=records,
        queries=len(queries),
        search_p95_ms=round(search_p95, 3),
        full_retrieval_p95_ms=round(full_p95, 3),
        search_target_ms=float(search_target_ms),
        full_retrieval_target_ms=float(full_retrieval_target_ms),
        passed=(
            records >= 10_000
            and search_p95 <= search_target_ms
            and full_p95 <= full_retrieval_target_ms
        ),
    )


def percentile(values: Sequence[float], quantile: float) -> float:
    if not values:
        return 0.0
    if quantile < 0 or quantile > 1:
        raise ValueError("quantile 必须在 0 到 1 之间")
    ordered = sorted(float(value) for value in values)
    index = max(0, math.ceil(len(ordered) * quantile) - 1)
    return ordered[index]


def _measure_calls(callback: Callable[[str], object], queries: Sequence[str]) -> list[float]:
    latencies: list[float] = []
    for query in queries:
        started_at = time.perf_counter()
        callback(query)
        latencies.append((time.perf_counter() - started_at) * 1000)
    return latencies


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _contains_absolute_path(value: str) -> bool:
    normalized = str(value).replace("\\", "/")
    return normalized.startswith("/") or bool(re.match(r"^[a-zA-Z]:/", normalized))


def _object_list(payload: dict, field_name: str) -> list[dict]:
    value = payload.get(field_name)
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError(f"RAG 评估集 {field_name} 必须是对象列表")
    return value


def _required_text(payload: dict, field_name: str) -> str:
    value = payload.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"RAG 评估集字段必须是非空字符串：{field_name}")
    return value.strip()


def _text_tuple(value) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise ValueError("RAG 评估集列表字段必须是非空字符串列表")
    return tuple(dict.fromkeys(item.strip() for item in value))
