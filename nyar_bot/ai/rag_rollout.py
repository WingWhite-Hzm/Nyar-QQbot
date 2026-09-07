import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Sequence

from nyar_bot.ai.retrieval import RetrievalHit
from nyar_bot.config import AiConfig


RAG_REQUEST_AUTOMATIC = "automatic"
RAG_REQUEST_EXPLICIT = "explicit"
RAG_REQUEST_PROACTIVE = "proactive"
RAG_REQUEST_KINDS = {
    RAG_REQUEST_AUTOMATIC,
    RAG_REQUEST_EXPLICIT,
    RAG_REQUEST_PROACTIVE,
}


@dataclass(frozen=True, slots=True)
class RagActivationDecision:
    """一次文件检索请求在当前发布阶段可以执行到哪一步。"""

    retrieve: bool = False
    inject: bool = False
    reason: str = "disabled"


def decide_rag_activation(
    config: AiConfig,
    *,
    request_kind: str,
    allow_file_rag: bool = True,
) -> RagActivationDecision:
    """集中执行 off -> shadow -> explicit -> auto 的单向发布门禁。"""
    normalized_kind = str(request_kind).strip().lower()
    if normalized_kind not in RAG_REQUEST_KINDS:
        raise ValueError(f"不支持的 RAG 请求类型：{request_kind}")
    if not config.rag_enabled or not allow_file_rag:
        return RagActivationDecision(reason="master_disabled")

    mode = config.rag_activation_mode
    if mode == "off":
        return RagActivationDecision(reason="activation_off")
    if normalized_kind == RAG_REQUEST_PROACTIVE and not config.rag_proactive_enabled:
        return RagActivationDecision(reason="proactive_disabled")
    if mode == "shadow":
        return RagActivationDecision(retrieve=True, reason="shadow")
    if mode == "explicit" and normalized_kind != RAG_REQUEST_EXPLICIT:
        return RagActivationDecision(reason="explicit_required")
    if config.rag_prompt_chars <= 0:
        return RagActivationDecision(reason="prompt_budget_disabled")
    if config.backend != "llama_cpp" and not config.rag_allow_external_api:
        return RagActivationDecision(reason="external_api_blocked")
    return RagActivationDecision(retrieve=True, inject=True, reason=mode)


class RagShadowLog:
    """记录不含原问题、原文和真实作用域 ID 的 shadow 检索指标。"""

    def __init__(self, file_path: str | Path):
        self.file_path = Path(file_path)
        self._lock = RLock()

    def append(
        self,
        *,
        query: str,
        allowed_scope_keys: Sequence[str],
        request_kind: str,
        retrieval_mode: str,
        hits: Sequence[RetrievalHit] = (),
        latency_ms: float,
        error: Exception | None = None,
    ) -> None:
        payload = {
            "timestamp": int(time.time()),
            "request_kind": request_kind,
            "retrieval_mode": retrieval_mode,
            "query_hash": _digest(query),
            "scope_kinds": sorted({_scope_kind(value) for value in allowed_scope_keys}),
            "hit_count": len(hits),
            "hit_hashes": [_digest(hit.record.record_id) for hit in hits],
            "latency_ms": round(max(0.0, float(latency_ms)), 3),
            "status": "failed" if error is not None else "ok",
            "error_type": type(error).__name__ if error is not None else "",
        }
        serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self._lock:
            self.file_path.parent.mkdir(parents=True, exist_ok=True)
            with self.file_path.open("a", encoding="utf-8", newline="\n") as file:
                file.write(serialized + "\n")


def _digest(value: str) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:16]


def _scope_kind(scope_key: str) -> str:
    normalized = str(scope_key).strip()
    if normalized == "global":
        return "global"
    if normalized.startswith("group_user:"):
        return "group_user"
    if normalized.startswith("group:"):
        return "group"
    if normalized.startswith("private:user:"):
        return "private_user"
    if normalized.startswith("card:"):
        return "card"
    return "other"
