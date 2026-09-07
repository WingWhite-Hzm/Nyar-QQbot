import hashlib
import importlib.metadata
import json
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Any

from nyar_bot.ai.retrieval import EmbeddingProvider, RetrievalError
from nyar_bot.config import AiConfig


@dataclass(frozen=True, slots=True)
class FastEmbedSettings:
    """FastEmbed 的本地运行参数；模型缓存由兼容性工具预先准备。"""

    model_name: str = "BAAI/bge-small-zh-v1.5"
    dimension: int = 512
    cache_path: str = "data/ai_retrieval/model_cache"
    local_files_only: bool = True
    threads: int = 2
    batch_size: int = 32

    @classmethod
    def from_ai_config(cls, config: AiConfig) -> "FastEmbedSettings":
        return cls(
            model_name=config.rag_embedding_model,
            dimension=config.rag_embedding_dimension,
            cache_path=config.rag_embedding_cache_path,
            local_files_only=config.rag_embedding_local_files_only,
            threads=config.rag_embedding_threads,
            batch_size=config.rag_embedding_batch_size,
        )

    def validate(self) -> None:
        if not self.model_name.strip():
            raise RetrievalError("rag_embedding_model 不能为空")
        if self.dimension <= 0 or self.dimension > 65536:
            raise RetrievalError("rag_embedding_dimension 必须在 1 到 65536 之间")
        if not self.cache_path.strip():
            raise RetrievalError("rag_embedding_cache_path 不能为空")
        if self.threads <= 0:
            raise RetrievalError("rag_embedding_threads 必须大于 0")
        if self.batch_size <= 0:
            raise RetrievalError("rag_embedding_batch_size 必须大于 0")


class FastEmbedEmbeddingProvider(EmbeddingProvider):
    """CPU passage/query embedding 适配器；依赖和模型均按首次使用懒加载。"""

    def __init__(self, settings: FastEmbedSettings):
        settings.validate()
        self.settings = settings
        self._model: Any = None
        self._model_lock = RLock()
        self._embed_lock = RLock()

    @property
    def dimension(self) -> int:
        return self.settings.dimension

    @property
    def model_fingerprint(self) -> str:
        try:
            package_version = importlib.metadata.version("fastembed")
        except importlib.metadata.PackageNotFoundError:
            package_version = "missing"
        payload = json.dumps(
            {
                "provider": "fastembed",
                "package_version": package_version,
                "model": self.settings.model_name.strip(),
                "dimension": self.settings.dimension,
                "task_mode": "query-passage-v1",
            },
            ensure_ascii=True,
            sort_keys=True,
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
        return f"fastembed:{self.settings.model_name.strip()}:d{self.dimension}:{digest}"

    def embed_documents(self, texts):
        normalized = _normalize_embedding_texts(texts)
        if not normalized:
            return []
        try:
            with self._embed_lock:
                vectors = list(
                    self._get_model().passage_embed(
                        normalized,
                        batch_size=self.settings.batch_size,
                    )
                )
        except Exception as error:
            raise RetrievalError(f"FastEmbed passage embedding 失败：{error}") from error
        return [_vector_to_tuple(vector) for vector in vectors]

    def embed_query(self, text):
        normalized = str(text).strip()
        if not normalized:
            raise RetrievalError("query embedding 文本不能为空")
        try:
            with self._embed_lock:
                vectors = list(self._get_model().query_embed([normalized]))
        except Exception as error:
            raise RetrievalError(f"FastEmbed query embedding 失败：{error}") from error
        if len(vectors) != 1:
            raise RetrievalError(
                f"FastEmbed query embedding 数量异常：expected=1 actual={len(vectors)}"
            )
        return _vector_to_tuple(vectors[0])

    def _get_model(self):
        with self._model_lock:
            if self._model is not None:
                return self._model
            try:
                from fastembed import TextEmbedding
            except ImportError as error:
                raise RetrievalError(
                    "缺少 FastEmbed；请安装 requirements-rag.txt"
                ) from error

            cache_path = Path(self.settings.cache_path).resolve()
            cache_path.mkdir(parents=True, exist_ok=True)
            try:
                self._model = TextEmbedding(
                    model_name=self.settings.model_name.strip(),
                    cache_dir=str(cache_path),
                    threads=self.settings.threads,
                    providers=["CPUExecutionProvider"],
                    local_files_only=self.settings.local_files_only,
                    lazy_load=True,
                )
            except Exception as error:
                raise RetrievalError(f"FastEmbed 模型初始化失败：{error}") from error
            return self._model


_provider_cache: dict[FastEmbedSettings, FastEmbedEmbeddingProvider] = {}
_provider_cache_lock = RLock()


def get_fastembed_provider(config: AiConfig) -> FastEmbedEmbeddingProvider:
    """按不可变设置复用模型实例，避免每次聊天重新创建 ONNX Session。"""

    settings = FastEmbedSettings.from_ai_config(config)
    with _provider_cache_lock:
        provider = _provider_cache.get(settings)
        if provider is None:
            provider = FastEmbedEmbeddingProvider(settings)
            _provider_cache[settings] = provider
        return provider


def clear_fastembed_provider_cache() -> None:
    """仅供测试和维护工具释放进程内模型引用。"""

    with _provider_cache_lock:
        _provider_cache.clear()


def _normalize_embedding_texts(texts) -> list[str]:
    normalized = [str(text).strip() for text in texts]
    if any(not text for text in normalized):
        raise RetrievalError("passage embedding 文本不能为空")
    return normalized


def _vector_to_tuple(vector) -> tuple[float, ...]:
    try:
        return tuple(float(value) for value in vector)
    except (TypeError, ValueError) as error:
        raise RetrievalError("FastEmbed 返回了非数值向量") from error
