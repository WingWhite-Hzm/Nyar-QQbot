import hashlib
import json
import math
import re
import sqlite3
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol


RETRIEVAL_SCHEMA_VERSION = 2
CORPUS_TYPE_MEMORY = "memory"
CORPUS_TYPE_KNOWLEDGE = "knowledge"
CORPUS_TYPES = frozenset({CORPUS_TYPE_MEMORY, CORPUS_TYPE_KNOWLEDGE})
GENERATION_STATUS_BUILDING = "building"
GENERATION_STATUS_ACTIVE = "active"
GENERATION_STATUS_SUPERSEDED = "superseded"
RAG_SOURCE_TABLE = "rag_sources"
RAG_DOCUMENT_TABLE = "rag_documents"
RAG_GENERATION_TABLE = "rag_index_generations"
RAG_RECORD_TABLE = "rag_index_records"
RAG_FTS_TABLE = "rag_fts"
_SQLITE_JOURNAL_MODES = {
    "DELETE",
    "TRUNCATE",
    "PERSIST",
    "MEMORY",
    "WAL",
    "OFF",
}
_DEFAULT_ALLOWED_EXTENSIONS = (".txt", ".md", ".pdf")
_LEXICAL_ONLY_FINGERPRINT = "lexical-only-v1"


class RetrievalError(Exception):
    """检索层异常；调用方应按“索引可删除、事实源不受影响”处理。"""


class EmbeddingProvider(Protocol):
    """文本向量提供者；生产模型和测试 fake 都遵守同一接口。"""

    @property
    def dimension(self) -> int:
        """返回固定向量维度。"""

    @property
    def model_fingerprint(self) -> str:
        """返回可区分模型及其关键配置的稳定指纹。"""

    def embed_documents(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        """批量生成正文向量。"""

    def embed_query(self, text: str) -> Sequence[float]:
        """生成查询向量。"""


class RetrievalIndex(Protocol):
    """派生检索索引接口，不负责修改长时记忆或原始文件。"""

    def active_generation(self) -> "IndexGeneration | None":
        """返回当前对查询生效的 generation。"""

    def upsert_records(self, records: Iterable["RetrievalRecord"]) -> int:
        """在当前 generation 增量新增或更新索引记录。"""

    def delete_records(self, record_ids: Iterable[str]) -> int:
        """从当前 generation 删除记录。"""

    def replace_document_records(
        self,
        document_id: str,
        records: Iterable["RetrievalRecord"],
    ) -> int:
        """原子替换一个知识文档对应的全部索引记录。"""

    def delete_document_records(self, kb_id: str, document_id: str) -> int:
        """删除一个知识文档对应的全部索引记录。"""

    def get_record(self, record_id: str) -> "RetrievalRecord | None":
        """从当前 generation 读取一条记录。"""

    def list_records(self) -> list["RetrievalRecord"]:
        """读取当前 generation 的全部派生记录，用于可回滚重建。"""

    def rebuild(self, records: Iterable["RetrievalRecord"]) -> "IndexGeneration":
        """在事务中构建并原子切换新的 generation。"""

    def search_lexical(self, query: "RetrievalQuery") -> list["RetrievalHit"]:
        """在 SQL 内先做作用域与语料过滤，再执行词法召回。"""

    def search_vector(
        self,
        query: "RetrievalQuery",
        query_embedding: Sequence[float],
    ) -> list["RetrievalHit"]:
        """在向量表内部按 generation、语料、作用域和知识库过滤。"""


class KnowledgeSourceRegistry(Protocol):
    """知识目录注册表接口；路径安全检查和文件扫描留给 P2。"""

    def upsert_source(self, source: "KnowledgeSource") -> "KnowledgeSource":
        """新增或更新知识目录声明。"""

    def get_source(self, kb_id: str) -> "KnowledgeSource | None":
        """按稳定 kb_id 读取知识目录。"""

    def list_sources(self, *, include_disabled: bool = True) -> list["KnowledgeSource"]:
        """列出知识目录。"""

    def delete_source(self, kb_id: str) -> bool:
        """删除未被索引记录引用的知识目录。"""


class HybridRetriever(Protocol):
    """混合检索接口；调用方只接收已经通过范围校验的命中。"""

    def retrieve(self, query: "RetrievalQuery") -> list["RetrievalHit"]:
        """执行词法、向量召回并融合。"""


@dataclass(frozen=True, slots=True)
class KnowledgeSource:
    """管理员声明的知识目录；一个 kb_id 只能绑定一个作用域。"""

    kb_id: str
    root_path: str
    scope_key: str
    allowed_extensions: tuple[str, ...] = _DEFAULT_ALLOWED_EXTENSIONS
    enabled: bool = True
    created_at: str = ""
    updated_at: str = ""


@dataclass(frozen=True, slots=True)
class RetrievalRecord:
    """可进入派生索引的原子记录。"""

    record_id: str
    corpus_type: str
    scope_key: str
    content: str
    kb_id: str = ""
    document_id: str = ""
    content_hash: str = ""
    lexical_text: str = ""
    source_ref: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)
    updated_at: str = ""


@dataclass(frozen=True, slots=True)
class RetrievalQuery:
    """显式白名单查询；空作用域或隐式全知识库查询会被拒绝。"""

    text: str
    allowed_scope_keys: tuple[str, ...]
    corpus_types: tuple[str, ...] = (CORPUS_TYPE_MEMORY,)
    kb_ids: tuple[str, ...] = ()
    limit: int = 5
    candidate_limit: int = 20


@dataclass(frozen=True, slots=True)
class RetrievalHit:
    """检索命中；rank 字段保留各召回通道的可审计排序。"""

    record: RetrievalRecord
    score: float
    lexical_rank: int | None = None
    vector_rank: int | None = None
    vector_distance: float | None = None


@dataclass(frozen=True, slots=True)
class IndexGeneration:
    """一次完整索引构建；只有 active generation 会参与查询。"""

    generation_id: str
    status: str
    embedding_model_fingerprint: str
    embedding_dimension: int
    record_count: int
    created_at: str
    activated_at: str = ""
    vector_enabled: bool = True


@dataclass(frozen=True, slots=True)
class RetrievalConnectionSettings:
    """独立 RAG SQLite 连接参数。"""

    database_path: str | Path = "data/ai_retrieval/index.sqlite3"
    timeout_seconds: float = 5.0
    journal_mode: str = "WAL"
    foreign_keys: bool = True


class LazySqliteRetrievalConnectionFactory:
    """RAG 数据库懒连接工厂，不复用事实记忆数据库。"""

    def __init__(self, settings: RetrievalConnectionSettings):
        self.settings = settings

    def connect(self, *, load_vector_extension: bool = False) -> sqlite3.Connection:
        database_path = Path(self.settings.database_path)
        database_path.parent.mkdir(parents=True, exist_ok=True)
        connection: sqlite3.Connection | None = None
        try:
            connection = sqlite3.connect(
                database_path,
                timeout=self.settings.timeout_seconds,
            )
            connection.row_factory = sqlite3.Row
            if self.settings.foreign_keys:
                connection.execute("PRAGMA foreign_keys = ON")
            if self.settings.journal_mode:
                journal_mode = _normalize_journal_mode(self.settings.journal_mode)
                connection.execute(f"PRAGMA journal_mode = {journal_mode}")
            if load_vector_extension:
                _load_sqlite_vec(connection)
            return connection
        except RetrievalError:
            if connection is not None:
                connection.close()
            raise
        except Exception as error:
            if connection is not None:
                connection.close()
            raise RetrievalError(f"RAG SQLite 连接失败：{database_path}") from error


def initialize_sqlite_retrieval_schema(connection: sqlite3.Connection) -> None:
    """初始化独立检索库的稳定表；向量表按维度延迟创建。"""
    connection.executescript(
        f"""
        CREATE TABLE IF NOT EXISTS rag_schema_version (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            version INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS {RAG_SOURCE_TABLE} (
            kb_id TEXT PRIMARY KEY,
            root_path TEXT NOT NULL,
            scope_key TEXT NOT NULL,
            allowed_extensions_json TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_rag_sources_scope
            ON {RAG_SOURCE_TABLE}(scope_key, enabled);

        CREATE TABLE IF NOT EXISTS {RAG_DOCUMENT_TABLE} (
            document_id TEXT PRIMARY KEY,
            kb_id TEXT NOT NULL,
            scope_key TEXT NOT NULL,
            relative_path TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
            modified_ns INTEGER NOT NULL CHECK (modified_ns >= 0),
            parser_version TEXT NOT NULL,
            chunker_version TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('indexed', 'error')),
            error_message TEXT NOT NULL DEFAULT '',
            chunk_count INTEGER NOT NULL DEFAULT 0 CHECK (chunk_count >= 0),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(kb_id, relative_path),
            FOREIGN KEY(kb_id)
                REFERENCES {RAG_SOURCE_TABLE}(kb_id)
                ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_rag_documents_source
            ON {RAG_DOCUMENT_TABLE}(kb_id, status, relative_path);

        CREATE TABLE IF NOT EXISTS {RAG_GENERATION_TABLE} (
            generation_id TEXT PRIMARY KEY,
            status TEXT NOT NULL CHECK (
                status IN ('{GENERATION_STATUS_BUILDING}',
                           '{GENERATION_STATUS_ACTIVE}',
                           '{GENERATION_STATUS_SUPERSEDED}')
            ),
            embedding_model_fingerprint TEXT NOT NULL,
            embedding_dimension INTEGER NOT NULL CHECK (embedding_dimension > 0),
            vector_enabled INTEGER NOT NULL DEFAULT 1
                CHECK (vector_enabled IN (0, 1)),
            record_count INTEGER NOT NULL DEFAULT 0 CHECK (record_count >= 0),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            activated_at TEXT NOT NULL DEFAULT ''
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_rag_one_active_generation
            ON {RAG_GENERATION_TABLE}(status)
            WHERE status = '{GENERATION_STATUS_ACTIVE}';

        CREATE TABLE IF NOT EXISTS {RAG_RECORD_TABLE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            generation_id TEXT NOT NULL,
            record_id TEXT NOT NULL,
            corpus_type TEXT NOT NULL CHECK (
                corpus_type IN ('{CORPUS_TYPE_MEMORY}', '{CORPUS_TYPE_KNOWLEDGE}')
            ),
            scope_key TEXT NOT NULL,
            kb_id TEXT NOT NULL DEFAULT '',
            document_id TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            lexical_text TEXT NOT NULL,
            source_ref TEXT NOT NULL DEFAULT '',
            metadata_json TEXT NOT NULL DEFAULT '{{}}',
            updated_at TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(generation_id, record_id),
            FOREIGN KEY(generation_id)
                REFERENCES {RAG_GENERATION_TABLE}(generation_id)
                ON DELETE CASCADE,
            CHECK (
                (corpus_type = '{CORPUS_TYPE_MEMORY}' AND kb_id = '')
                OR
                (corpus_type = '{CORPUS_TYPE_KNOWLEDGE}' AND kb_id != '')
            )
        );
        CREATE INDEX IF NOT EXISTS idx_rag_records_partition
            ON {RAG_RECORD_TABLE}(
                generation_id, corpus_type, scope_key, kb_id
            );
        CREATE INDEX IF NOT EXISTS idx_rag_records_external_id
            ON {RAG_RECORD_TABLE}(generation_id, record_id);
        CREATE VIRTUAL TABLE IF NOT EXISTS {RAG_FTS_TABLE} USING fts5(
            content UNINDEXED,
            lexical_text,
            tokenize = 'unicode61'
        );
        """
    )
    _ensure_retrieval_column(
        connection,
        RAG_GENERATION_TABLE,
        "vector_enabled",
        "INTEGER NOT NULL DEFAULT 1 CHECK (vector_enabled IN (0, 1))",
    )
    _ensure_retrieval_column(
        connection,
        RAG_RECORD_TABLE,
        "document_id",
        "TEXT NOT NULL DEFAULT ''",
    )
    connection.execute(
        f"""
        CREATE INDEX IF NOT EXISTS idx_rag_records_document
        ON {RAG_RECORD_TABLE}(generation_id, kb_id, document_id)
        """
    )
    connection.execute(
        """
        INSERT INTO rag_schema_version (id, version)
        VALUES (1, ?)
        ON CONFLICT(id) DO UPDATE SET version = excluded.version
        """,
        (RETRIEVAL_SCHEMA_VERSION,),
    )
    connection.commit()


class SqliteKnowledgeSourceRegistry:
    """基于独立 RAG SQLite 的知识目录注册表。"""

    def __init__(self, connection_factory: LazySqliteRetrievalConnectionFactory):
        self.connection_factory = connection_factory

    def upsert_source(self, source: KnowledgeSource) -> KnowledgeSource:
        normalized = _normalize_knowledge_source(source)
        connection = self._connect()
        try:
            with connection:
                connection.execute(
                    f"""
                    INSERT INTO {RAG_SOURCE_TABLE} (
                        kb_id, root_path, scope_key, allowed_extensions_json,
                        enabled, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON CONFLICT(kb_id) DO UPDATE SET
                        root_path = excluded.root_path,
                        scope_key = excluded.scope_key,
                        allowed_extensions_json = excluded.allowed_extensions_json,
                        enabled = excluded.enabled,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        normalized.kb_id,
                        normalized.root_path,
                        normalized.scope_key,
                        json.dumps(normalized.allowed_extensions, ensure_ascii=False),
                        int(normalized.enabled),
                    ),
                )
            stored = self._get_source(connection, normalized.kb_id)
            if stored is None:
                raise RetrievalError(f"知识目录写入后读取失败：{normalized.kb_id}")
            return stored
        except sqlite3.Error as error:
            raise RetrievalError(f"知识目录写入失败：{normalized.kb_id}") from error
        finally:
            connection.close()

    def get_source(self, kb_id: str) -> KnowledgeSource | None:
        normalized_kb_id = _normalize_required_text(kb_id, "kb_id")
        connection = self._connect()
        try:
            return self._get_source(connection, normalized_kb_id)
        except sqlite3.Error as error:
            raise RetrievalError(f"知识目录读取失败：{normalized_kb_id}") from error
        finally:
            connection.close()

    def list_sources(self, *, include_disabled: bool = True) -> list[KnowledgeSource]:
        connection = self._connect()
        try:
            where_clause = "" if include_disabled else "WHERE enabled = 1"
            rows = connection.execute(
                f"""
                SELECT kb_id, root_path, scope_key, allowed_extensions_json,
                       enabled, created_at, updated_at
                FROM {RAG_SOURCE_TABLE}
                {where_clause}
                ORDER BY kb_id ASC
                """
            ).fetchall()
            return [_row_to_knowledge_source(row) for row in rows]
        except sqlite3.Error as error:
            raise RetrievalError("知识目录列表读取失败") from error
        finally:
            connection.close()

    def delete_source(self, kb_id: str) -> bool:
        normalized_kb_id = _normalize_required_text(kb_id, "kb_id")
        connection = self._connect()
        try:
            with connection:
                reference = connection.execute(
                    f"""
                    SELECT 1
                    FROM {RAG_RECORD_TABLE}
                    WHERE corpus_type = ? AND kb_id = ?
                    LIMIT 1
                    """,
                    (CORPUS_TYPE_KNOWLEDGE, normalized_kb_id),
                ).fetchone()
                if reference is not None:
                    raise RetrievalError(
                        f"知识目录仍被索引记录引用，不能删除：{normalized_kb_id}"
                    )
                cursor = connection.execute(
                    f"DELETE FROM {RAG_SOURCE_TABLE} WHERE kb_id = ?",
                    (normalized_kb_id,),
                )
                return cursor.rowcount > 0
        except sqlite3.Error as error:
            raise RetrievalError(f"知识目录删除失败：{normalized_kb_id}") from error
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        connection = self.connection_factory.connect()
        initialize_sqlite_retrieval_schema(connection)
        return connection

    @staticmethod
    def _get_source(
        connection: sqlite3.Connection,
        kb_id: str,
    ) -> KnowledgeSource | None:
        row = connection.execute(
            f"""
            SELECT kb_id, root_path, scope_key, allowed_extensions_json,
                   enabled, created_at, updated_at
            FROM {RAG_SOURCE_TABLE}
            WHERE kb_id = ?
            """,
            (kb_id,),
        ).fetchone()
        return _row_to_knowledge_source(row) if row is not None else None


class SqliteRetrievalIndex:
    """FTS5/可选 sqlite-vec 派生索引；查询只读取 active generation。"""

    def __init__(
        self,
        connection_factory: LazySqliteRetrievalConnectionFactory,
        embedding_provider: EmbeddingProvider | None = None,
        *,
        embedding_batch_size: int = 64,
    ):
        self.connection_factory = connection_factory
        self.embedding_provider = embedding_provider
        self.vector_enabled = embedding_provider is not None
        if embedding_provider is None:
            # SQLite schema 保持正维度约束；lexical-only generation 不创建或写入向量表。
            self.embedding_dimension = 1
            self.embedding_model_fingerprint = _LEXICAL_ONLY_FINGERPRINT
        else:
            self.embedding_dimension = _normalize_dimension(embedding_provider.dimension)
            self.embedding_model_fingerprint = _normalize_required_text(
                embedding_provider.model_fingerprint,
                "embedding model_fingerprint",
            )
        if embedding_batch_size <= 0:
            raise RetrievalError("embedding_batch_size 必须大于 0")
        self.embedding_batch_size = int(embedding_batch_size)

    def active_generation(self) -> IndexGeneration | None:
        connection = self._connect(require_vector=False)
        try:
            row = connection.execute(
                f"""
                SELECT generation_id, status, embedding_model_fingerprint,
                       embedding_dimension, vector_enabled, record_count,
                       created_at, activated_at
                FROM {RAG_GENERATION_TABLE}
                WHERE status = ?
                """,
                (GENERATION_STATUS_ACTIVE,),
            ).fetchone()
            return _row_to_generation(row) if row is not None else None
        except sqlite3.Error as error:
            raise RetrievalError("active generation 读取失败") from error
        finally:
            connection.close()

    def list_generations(self) -> list[IndexGeneration]:
        connection = self._connect(require_vector=False)
        try:
            rows = connection.execute(
                f"""
                SELECT generation_id, status, embedding_model_fingerprint,
                       embedding_dimension, vector_enabled, record_count,
                       created_at, activated_at
                FROM {RAG_GENERATION_TABLE}
                ORDER BY created_at ASC, generation_id ASC
                """
            ).fetchall()
            return [_row_to_generation(row) for row in rows]
        except sqlite3.Error as error:
            raise RetrievalError("generation 列表读取失败") from error
        finally:
            connection.close()

    def upsert_records(self, records: Iterable[RetrievalRecord]) -> int:
        normalized_records = _normalize_record_batch(records)
        if not normalized_records:
            return 0

        connection = self._connect()
        try:
            with connection:
                generation = self._active_generation_in(connection)
                if generation is None:
                    generation = self._create_active_generation(connection)
                self._require_provider_matches_generation(generation)
                self._validate_knowledge_partitions(connection, normalized_records)
                self._embed_and_store_records(
                    connection,
                    generation.generation_id,
                    normalized_records,
                )
                self._refresh_generation_count(connection, generation.generation_id)
            return len(normalized_records)
        except RetrievalError:
            raise
        except Exception as error:
            raise RetrievalError("索引记录增量写入失败，事务已回滚") from error
        finally:
            connection.close()

    def delete_records(self, record_ids: Iterable[str]) -> int:
        normalized_ids = _unique_non_empty_texts(record_ids)
        if not normalized_ids:
            return 0
        connection = self._connect()
        try:
            with connection:
                generation = self._active_generation_in(connection)
                if generation is None:
                    return 0
                placeholders = ", ".join("?" for _ in normalized_ids)
                rows = connection.execute(
                    f"""
                    SELECT id
                    FROM {RAG_RECORD_TABLE}
                    WHERE generation_id = ?
                      AND record_id IN ({placeholders})
                    """,
                    (generation.generation_id, *normalized_ids),
                ).fetchall()
                row_ids = [int(row["id"]) for row in rows]
                self._delete_row_ids(
                    connection,
                    row_ids,
                    embedding_dimension=generation.embedding_dimension,
                    vector_enabled=generation.vector_enabled,
                )
                self._refresh_generation_count(connection, generation.generation_id)
                return len(row_ids)
        except sqlite3.Error as error:
            raise RetrievalError("索引记录删除失败，事务已回滚") from error
        finally:
            connection.close()

    def get_record(self, record_id: str) -> RetrievalRecord | None:
        normalized_id = _normalize_required_text(record_id, "record_id")
        connection = self._connect(require_vector=False)
        try:
            row = connection.execute(
                f"""
                SELECT r.record_id, r.corpus_type, r.scope_key, r.content,
                       r.kb_id, r.document_id, r.content_hash, r.lexical_text,
                       r.source_ref, r.metadata_json, r.updated_at
                FROM {RAG_RECORD_TABLE} AS r
                JOIN {RAG_GENERATION_TABLE} AS g
                  ON g.generation_id = r.generation_id
                WHERE g.status = ? AND r.record_id = ?
                """,
                (GENERATION_STATUS_ACTIVE, normalized_id),
            ).fetchone()
            return _row_to_retrieval_record(row) if row is not None else None
        except sqlite3.Error as error:
            raise RetrievalError(f"索引记录读取失败：{normalized_id}") from error
        finally:
            connection.close()

    def replace_document_records(
        self,
        document_id: str,
        records: Iterable[RetrievalRecord],
    ) -> int:
        """原子替换单个文档的 chunks，解析或写入失败时保留旧版本。"""
        normalized_document_id = _normalize_required_text(
            document_id,
            "document_id",
        )
        normalized_records = _normalize_record_batch(records)
        if any(
            record.corpus_type != CORPUS_TYPE_KNOWLEDGE
            or record.document_id != normalized_document_id
            for record in normalized_records
        ):
            raise RetrievalError(
                "文档替换只接受 document_id 一致的 knowledge 索引记录"
            )
        connection = self._connect()
        try:
            with connection:
                generation = self._active_generation_in(connection)
                if generation is None:
                    generation = self._create_active_generation(connection)
                self._require_provider_matches_generation(generation)
                self._validate_knowledge_partitions(connection, normalized_records)
                rows = connection.execute(
                    f"""
                    SELECT id
                    FROM {RAG_RECORD_TABLE}
                    WHERE generation_id = ? AND document_id = ?
                    """,
                    (generation.generation_id, normalized_document_id),
                ).fetchall()
                self._delete_row_ids(
                    connection,
                    [int(row["id"]) for row in rows],
                    embedding_dimension=generation.embedding_dimension,
                    vector_enabled=generation.vector_enabled,
                )
                self._embed_and_store_records(
                    connection,
                    generation.generation_id,
                    normalized_records,
                )
                self._refresh_generation_count(connection, generation.generation_id)
            return len(normalized_records)
        except RetrievalError:
            raise
        except Exception as error:
            raise RetrievalError("文档索引替换失败，旧 chunks 已保留") from error
        finally:
            connection.close()

    def delete_document_records(self, kb_id: str, document_id: str) -> int:
        normalized_kb_id = _normalize_required_text(kb_id, "kb_id")
        normalized_document_id = _normalize_required_text(
            document_id,
            "document_id",
        )
        connection = self._connect()
        try:
            with connection:
                generation = self._active_generation_in(connection)
                if generation is None:
                    return 0
                rows = connection.execute(
                    f"""
                    SELECT id
                    FROM {RAG_RECORD_TABLE}
                    WHERE generation_id = ?
                      AND corpus_type = ?
                      AND kb_id = ?
                      AND document_id = ?
                    """,
                    (
                        generation.generation_id,
                        CORPUS_TYPE_KNOWLEDGE,
                        normalized_kb_id,
                        normalized_document_id,
                    ),
                ).fetchall()
                self._delete_row_ids(
                    connection,
                    [int(row["id"]) for row in rows],
                    embedding_dimension=generation.embedding_dimension,
                    vector_enabled=generation.vector_enabled,
                )
                self._refresh_generation_count(connection, generation.generation_id)
                return len(rows)
        except sqlite3.Error as error:
            raise RetrievalError("文档索引删除失败，事务已回滚") from error
        finally:
            connection.close()

    def list_records(self) -> list[RetrievalRecord]:
        connection = self._connect(require_vector=False)
        try:
            rows = connection.execute(
                f"""
                SELECT r.record_id, r.corpus_type, r.scope_key, r.content,
                       r.kb_id, r.document_id, r.content_hash, r.lexical_text,
                       r.source_ref, r.metadata_json, r.updated_at
                FROM {RAG_RECORD_TABLE} AS r
                JOIN {RAG_GENERATION_TABLE} AS g
                  ON g.generation_id = r.generation_id
                WHERE g.status = ?
                ORDER BY r.id ASC
                """,
                (GENERATION_STATUS_ACTIVE,),
            ).fetchall()
            return [_row_to_retrieval_record(row) for row in rows]
        except sqlite3.Error as error:
            raise RetrievalError("索引记录列表读取失败") from error
        finally:
            connection.close()

    def rebuild(self, records: Iterable[RetrievalRecord]) -> IndexGeneration:
        normalized_records = _normalize_record_batch(records)
        generation_id = str(uuid.uuid4())
        connection = self._connect()
        try:
            with connection:
                self._validate_knowledge_partitions(connection, normalized_records)
                connection.execute(
                    f"""
                    INSERT INTO {RAG_GENERATION_TABLE} (
                        generation_id, status, embedding_model_fingerprint,
                        embedding_dimension, vector_enabled, record_count
                    )
                    VALUES (?, ?, ?, ?, ?, 0)
                    """,
                    (
                        generation_id,
                        GENERATION_STATUS_BUILDING,
                        self.embedding_model_fingerprint,
                        self.embedding_dimension,
                        int(self.vector_enabled),
                    ),
                )
                self._embed_and_store_records(
                    connection,
                    generation_id,
                    normalized_records,
                )
                connection.execute(
                    f"""
                    UPDATE {RAG_GENERATION_TABLE}
                    SET status = ?
                    WHERE status = ?
                    """,
                    (GENERATION_STATUS_SUPERSEDED, GENERATION_STATUS_ACTIVE),
                )
                connection.execute(
                    f"""
                    UPDATE {RAG_GENERATION_TABLE}
                    SET status = ?, record_count = ?,
                        activated_at = CURRENT_TIMESTAMP
                    WHERE generation_id = ?
                    """,
                    (
                        GENERATION_STATUS_ACTIVE,
                        len(normalized_records),
                        generation_id,
                    ),
                )
            generation = self.active_generation()
            if generation is None or generation.generation_id != generation_id:
                raise RetrievalError("新 generation 构建后未成功激活")
            return generation
        except RetrievalError:
            raise
        except Exception as error:
            raise RetrievalError("索引重建失败，旧 generation 保持有效") from error
        finally:
            connection.close()

    def prune_superseded_generations(self) -> int:
        """删除不再生效的派生 generation，active generation 永远保留。"""
        connection = self._connect()
        try:
            with connection:
                rows = connection.execute(
                    f"""
                    SELECT generation_id, embedding_dimension, vector_enabled
                    FROM {RAG_GENERATION_TABLE}
                    WHERE status = ?
                    """,
                    (GENERATION_STATUS_SUPERSEDED,),
                ).fetchall()
                for row in rows:
                    record_rows = connection.execute(
                        f"SELECT id FROM {RAG_RECORD_TABLE} WHERE generation_id = ?",
                        (str(row["generation_id"]),),
                    ).fetchall()
                    self._delete_row_ids(
                        connection,
                        [int(record["id"]) for record in record_rows],
                        embedding_dimension=int(row["embedding_dimension"]),
                        vector_enabled=bool(row["vector_enabled"]),
                    )
                    connection.execute(
                        f"DELETE FROM {RAG_GENERATION_TABLE} WHERE generation_id = ?",
                        (str(row["generation_id"]),),
                    )
                return len(rows)
        except sqlite3.Error as error:
            raise RetrievalError("旧 generation 清理失败，事务已回滚") from error
        finally:
            connection.close()

    def search_lexical(self, query: RetrievalQuery) -> list[RetrievalHit]:
        normalized_query = _normalize_retrieval_query(query)
        match_query = _build_fts_match_query(normalized_query.text)
        if not match_query:
            return []
        connection = self._connect(require_vector=False)
        try:
            generation = self._active_generation_in(connection)
            if generation is None:
                return []
            partitions = self._resolve_query_partitions(connection, normalized_query)
            ranked_rows: list[tuple[float, sqlite3.Row]] = []
            for corpus_type, scope_key, kb_id in partitions:
                rows = connection.execute(
                    f"""
                    SELECT r.record_id, r.corpus_type, r.scope_key, r.content,
                           r.kb_id, r.document_id, r.content_hash, r.lexical_text,
                           r.source_ref, r.metadata_json, r.updated_at,
                           bm25({RAG_FTS_TABLE}) AS lexical_score
                    FROM {RAG_FTS_TABLE}
                    JOIN {RAG_RECORD_TABLE} AS r
                      ON r.id = {RAG_FTS_TABLE}.rowid
                    WHERE {RAG_FTS_TABLE} MATCH ?
                      AND r.generation_id = ?
                      AND r.corpus_type = ?
                      AND r.scope_key = ?
                      AND r.kb_id = ?
                    ORDER BY lexical_score ASC
                    LIMIT ?
                    """,
                    (
                        match_query,
                        generation.generation_id,
                        corpus_type,
                        scope_key,
                        kb_id,
                        normalized_query.candidate_limit,
                    ),
                ).fetchall()
                ranked_rows.extend((float(row["lexical_score"]), row) for row in rows)
            ranked_rows.sort(key=lambda item: (item[0], str(item[1]["record_id"])))
            hits = [
                RetrievalHit(
                    record=_row_to_retrieval_record(row),
                    score=-score,
                    lexical_rank=rank,
                )
                for rank, (score, row) in enumerate(ranked_rows, start=1)
                if _row_matches_query(row, normalized_query)
            ]
            return hits[: normalized_query.candidate_limit]
        except sqlite3.Error as error:
            raise RetrievalError("词法检索失败") from error
        finally:
            connection.close()

    def search_vector(
        self,
        query: RetrievalQuery,
        query_embedding: Sequence[float],
    ) -> list[RetrievalHit]:
        normalized_query = _normalize_retrieval_query(query)
        if self.embedding_provider is None:
            return []
        connection = self._connect()
        try:
            generation = self._active_generation_in(connection)
            if generation is None:
                return []
            if not generation.vector_enabled:
                return []
            self._require_provider_matches_generation(generation)
            vector = _normalize_embedding(
                query_embedding,
                expected_dimension=generation.embedding_dimension,
            )
            vector_table = _vector_table_name(generation.embedding_dimension)
            partitions = self._resolve_query_partitions(connection, normalized_query)
            vector_rows: list[tuple[float, int]] = []
            for corpus_type, scope_key, kb_id in partitions:
                rows = connection.execute(
                    f"""
                    SELECT rowid, distance
                    FROM {vector_table}
                    WHERE embedding MATCH ?
                      AND k = ?
                      AND generation_id = ?
                      AND corpus_type = ?
                      AND scope_key = ?
                      AND kb_id = ?
                    ORDER BY distance ASC
                    """,
                    (
                        json.dumps(vector),
                        normalized_query.candidate_limit,
                        generation.generation_id,
                        corpus_type,
                        scope_key,
                        kb_id,
                    ),
                ).fetchall()
                vector_rows.extend(
                    (float(row["distance"]), int(row["rowid"])) for row in rows
                )
            vector_rows.sort(key=lambda item: (item[0], item[1]))
            hits: list[RetrievalHit] = []
            for distance, row_id in vector_rows:
                row = connection.execute(
                    f"""
                    SELECT record_id, corpus_type, scope_key, content, kb_id,
                           document_id, content_hash, lexical_text, source_ref,
                           metadata_json, updated_at
                    FROM {RAG_RECORD_TABLE}
                    WHERE id = ? AND generation_id = ?
                    """,
                    (row_id, generation.generation_id),
                ).fetchone()
                # SQL 内过滤是第一道边界；这里再校验一次，防止索引元数据损坏。
                if row is None or not _row_matches_query(row, normalized_query):
                    continue
                hits.append(
                    RetrievalHit(
                        record=_row_to_retrieval_record(row),
                        score=1.0 / (1.0 + max(0.0, distance)),
                        vector_rank=len(hits) + 1,
                        vector_distance=distance,
                    )
                )
                if len(hits) >= normalized_query.candidate_limit:
                    break
            return hits
        except sqlite3.Error as error:
            raise RetrievalError("向量检索失败") from error
        finally:
            connection.close()

    def _connect(self, *, require_vector: bool | None = None) -> sqlite3.Connection:
        load_vector = self.vector_enabled if require_vector is None else require_vector
        connection = self.connection_factory.connect(
            load_vector_extension=load_vector
        )
        initialize_sqlite_retrieval_schema(connection)
        if load_vector:
            _ensure_vector_table(connection, self.embedding_dimension)
        return connection

    def _active_generation_in(
        self,
        connection: sqlite3.Connection,
    ) -> IndexGeneration | None:
        row = connection.execute(
            f"""
            SELECT generation_id, status, embedding_model_fingerprint,
                   embedding_dimension, vector_enabled, record_count,
                   created_at, activated_at
            FROM {RAG_GENERATION_TABLE}
            WHERE status = ?
            """,
            (GENERATION_STATUS_ACTIVE,),
        ).fetchone()
        return _row_to_generation(row) if row is not None else None

    def _create_active_generation(
        self,
        connection: sqlite3.Connection,
    ) -> IndexGeneration:
        generation_id = str(uuid.uuid4())
        connection.execute(
            f"""
            INSERT INTO {RAG_GENERATION_TABLE} (
                generation_id, status, embedding_model_fingerprint,
                embedding_dimension, vector_enabled, record_count, activated_at
            )
            VALUES (?, ?, ?, ?, ?, 0, CURRENT_TIMESTAMP)
            """,
            (
                generation_id,
                GENERATION_STATUS_ACTIVE,
                self.embedding_model_fingerprint,
                self.embedding_dimension,
                int(self.vector_enabled),
            ),
        )
        generation = self._active_generation_in(connection)
        if generation is None:
            raise RetrievalError("初始 active generation 创建失败")
        return generation

    def _require_provider_matches_generation(
        self,
        generation: IndexGeneration,
    ) -> None:
        if (
            generation.vector_enabled != self.vector_enabled
            or generation.embedding_dimension != self.embedding_dimension
            or generation.embedding_model_fingerprint
            != self.embedding_model_fingerprint
        ):
            raise RetrievalError(
                "当前 EmbeddingProvider 与 active generation 不一致，请先重建索引"
            )

    def _validate_knowledge_partitions(
        self,
        connection: sqlite3.Connection,
        records: Sequence[RetrievalRecord],
    ) -> None:
        sources: dict[str, KnowledgeSource | None] = {}
        for record in records:
            if record.corpus_type != CORPUS_TYPE_KNOWLEDGE:
                continue
            if record.kb_id not in sources:
                row = connection.execute(
                    f"""
                    SELECT kb_id, root_path, scope_key, allowed_extensions_json,
                           enabled, created_at, updated_at
                    FROM {RAG_SOURCE_TABLE}
                    WHERE kb_id = ?
                    """,
                    (record.kb_id,),
                ).fetchone()
                sources[record.kb_id] = (
                    _row_to_knowledge_source(row) if row is not None else None
                )
            source = sources[record.kb_id]
            if source is None:
                raise RetrievalError(f"知识索引引用了未注册 kb_id：{record.kb_id}")
            if source.scope_key != record.scope_key:
                raise RetrievalError(
                    "知识索引作用域与注册表不一致："
                    f"kb_id={record.kb_id} expected={source.scope_key} "
                    f"actual={record.scope_key}"
                )

    def _embed_and_store_records(
        self,
        connection: sqlite3.Connection,
        generation_id: str,
        records: Sequence[RetrievalRecord],
    ) -> None:
        if self.embedding_provider is None:
            for record in records:
                self._upsert_record(connection, generation_id, record, None)
            return
        for start in range(0, len(records), self.embedding_batch_size):
            batch = records[start : start + self.embedding_batch_size]
            embeddings = list(
                self.embedding_provider.embed_documents(
                    [record.content for record in batch]
                )
            )
            if len(embeddings) != len(batch):
                raise RetrievalError(
                    "EmbeddingProvider 返回数量不匹配："
                    f"expected={len(batch)} actual={len(embeddings)}"
                )
            for record, embedding in zip(batch, embeddings, strict=True):
                self._upsert_record(
                    connection,
                    generation_id,
                    record,
                    _normalize_embedding(
                        embedding,
                        expected_dimension=self.embedding_dimension,
                    ),
                )

    def _upsert_record(
        self,
        connection: sqlite3.Connection,
        generation_id: str,
        record: RetrievalRecord,
        embedding: tuple[float, ...] | None,
    ) -> None:
        existing = connection.execute(
            f"""
            SELECT id
            FROM {RAG_RECORD_TABLE}
            WHERE generation_id = ? AND record_id = ?
            """,
            (generation_id, record.record_id),
        ).fetchone()
        if existing is not None:
            self._delete_row_ids(
                connection,
                [int(existing["id"])],
                embedding_dimension=self.embedding_dimension,
                vector_enabled=self.vector_enabled,
            )
        cursor = connection.execute(
            f"""
            INSERT INTO {RAG_RECORD_TABLE} (
                generation_id, record_id, corpus_type, scope_key, kb_id, document_id,
                content, content_hash, lexical_text, source_ref,
                metadata_json, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                generation_id,
                record.record_id,
                record.corpus_type,
                record.scope_key,
                record.kb_id,
                record.document_id,
                record.content,
                record.content_hash,
                record.lexical_text,
                record.source_ref,
                json.dumps(record.metadata, ensure_ascii=False, sort_keys=True),
                record.updated_at,
            ),
        )
        row_id = int(cursor.lastrowid)
        if embedding is not None:
            vector_table = _vector_table_name(self.embedding_dimension)
            connection.execute(
                f"""
                INSERT INTO {vector_table} (
                    rowid, embedding, generation_id, corpus_type, scope_key, kb_id
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    row_id,
                    json.dumps(embedding),
                    generation_id,
                    record.corpus_type,
                    record.scope_key,
                    record.kb_id,
                ),
            )
        connection.execute(
            f"""
            INSERT INTO {RAG_FTS_TABLE}(rowid, content, lexical_text)
            VALUES (?, ?, ?)
            """,
            (row_id, record.content, record.lexical_text),
        )

    @staticmethod
    def _refresh_generation_count(
        connection: sqlite3.Connection,
        generation_id: str,
    ) -> None:
        connection.execute(
            f"""
            UPDATE {RAG_GENERATION_TABLE}
            SET record_count = (
                SELECT COUNT(*)
                FROM {RAG_RECORD_TABLE}
                WHERE generation_id = ?
            )
            WHERE generation_id = ?
            """,
            (generation_id, generation_id),
        )

    @staticmethod
    def _delete_row_ids(
        connection: sqlite3.Connection,
        row_ids: Sequence[int],
        *,
        embedding_dimension: int,
        vector_enabled: bool,
    ) -> None:
        if not row_ids:
            return
        placeholders = ", ".join("?" for _ in row_ids)
        if vector_enabled:
            vector_table = _vector_table_name(embedding_dimension)
            connection.execute(
                f"DELETE FROM {vector_table} WHERE rowid IN ({placeholders})",
                tuple(row_ids),
            )
        connection.execute(
            f"DELETE FROM {RAG_FTS_TABLE} WHERE rowid IN ({placeholders})",
            tuple(row_ids),
        )
        connection.execute(
            f"DELETE FROM {RAG_RECORD_TABLE} WHERE id IN ({placeholders})",
            tuple(row_ids),
        )

    def _resolve_query_partitions(
        self,
        connection: sqlite3.Connection,
        query: RetrievalQuery,
    ) -> list[tuple[str, str, str]]:
        partitions: list[tuple[str, str, str]] = []
        allowed_scopes = set(query.allowed_scope_keys)
        if CORPUS_TYPE_MEMORY in query.corpus_types:
            partitions.extend(
                (CORPUS_TYPE_MEMORY, scope_key, "")
                for scope_key in query.allowed_scope_keys
            )
        if CORPUS_TYPE_KNOWLEDGE in query.corpus_types:
            for kb_id in query.kb_ids:
                row = connection.execute(
                    f"""
                    SELECT scope_key, enabled
                    FROM {RAG_SOURCE_TABLE}
                    WHERE kb_id = ?
                    """,
                    (kb_id,),
                ).fetchone()
                if row is None or not bool(row["enabled"]):
                    continue
                scope_key = str(row["scope_key"])
                if scope_key not in allowed_scopes:
                    continue
                partitions.append((CORPUS_TYPE_KNOWLEDGE, scope_key, kb_id))
        return partitions


class ReciprocalRankHybridRetriever:
    """RRF 融合器；向量通道异常时保留词法结果。"""

    def __init__(
        self,
        index: RetrievalIndex,
        embedding_provider: EmbeddingProvider,
        *,
        rrf_k: int = 60,
        max_vector_distance: float = 0.55,
        fallback_to_lexical: bool = True,
        on_vector_error: Callable[[Exception], None] | None = None,
    ):
        if rrf_k <= 0:
            raise RetrievalError("rrf_k 必须大于 0")
        if max_vector_distance <= 0 or max_vector_distance > 2:
            raise RetrievalError("max_vector_distance 必须大于 0 且不超过 2")
        self.index = index
        self.embedding_provider = embedding_provider
        self.rrf_k = int(rrf_k)
        self.max_vector_distance = float(max_vector_distance)
        self.fallback_to_lexical = bool(fallback_to_lexical)
        self.on_vector_error = on_vector_error

    def retrieve(self, query: RetrievalQuery) -> list[RetrievalHit]:
        normalized_query = _normalize_retrieval_query(query)
        lexical_hits = self.index.search_lexical(normalized_query)
        try:
            generation = self.index.active_generation()
            if generation is None or not generation.vector_enabled:
                vector_hits = []
            else:
                if (
                    generation.embedding_dimension != self.embedding_provider.dimension
                    or generation.embedding_model_fingerprint
                    != self.embedding_provider.model_fingerprint
                ):
                    raise RetrievalError(
                        "active generation 与 query embedding 模型不一致，"
                        "请先原子重建索引"
                    )
                query_embedding = self.embedding_provider.embed_query(
                    normalized_query.text
                )
                vector_hits = self.index.search_vector(
                    normalized_query,
                    query_embedding,
                )
                vector_hits = [
                    hit
                    for hit in vector_hits
                    if hit.vector_distance is not None
                    and hit.vector_distance <= self.max_vector_distance
                ]
        except Exception as error:
            if not self.fallback_to_lexical:
                raise
            if self.on_vector_error is not None:
                try:
                    self.on_vector_error(error)
                except Exception:
                    # 诊断回调不能反过来阻断安全降级。
                    pass
            vector_hits = []

        merged: dict[str, RetrievalHit] = {}
        for rank, hit in enumerate(lexical_hits, start=1):
            merged[hit.record.record_id] = RetrievalHit(
                record=hit.record,
                score=1.0 / (self.rrf_k + rank),
                lexical_rank=rank,
            )
        for rank, hit in enumerate(vector_hits, start=1):
            existing = merged.get(hit.record.record_id)
            score = 1.0 / (self.rrf_k + rank)
            if existing is None:
                merged[hit.record.record_id] = RetrievalHit(
                    record=hit.record,
                    score=score,
                    vector_rank=rank,
                    vector_distance=hit.vector_distance,
                )
            else:
                merged[hit.record.record_id] = replace(
                    existing,
                    score=existing.score + score,
                    vector_rank=rank,
                    vector_distance=hit.vector_distance,
                )

        allowed = [
            hit
            for hit in merged.values()
            if _row_matches_query(hit.record, normalized_query)
        ]
        allowed.sort(key=lambda hit: (-hit.score, hit.record.record_id))
        return allowed[: normalized_query.limit]


def _load_sqlite_vec(connection: sqlite3.Connection) -> None:
    try:
        import sqlite_vec
    except ImportError as error:
        raise RetrievalError(
            "缺少 sqlite-vec；请安装 requirements-rag.txt"
        ) from error
    connection.enable_load_extension(True)
    try:
        sqlite_vec.load(connection)
    finally:
        connection.enable_load_extension(False)


def _ensure_vector_table(connection: sqlite3.Connection, dimension: int) -> None:
    vector_table = _vector_table_name(dimension)
    connection.execute(
        f"""
        CREATE VIRTUAL TABLE IF NOT EXISTS {vector_table} USING vec0(
            embedding float[{dimension}] distance_metric=cosine,
            generation_id text,
            corpus_type text,
            scope_key text,
            kb_id text
        )
        """
    )
    connection.commit()


def _vector_table_name(dimension: int) -> str:
    return f"rag_embeddings_d{_normalize_dimension(dimension)}"


def _normalize_dimension(value: Any) -> int:
    if isinstance(value, bool):
        raise RetrievalError("embedding dimension 必须是正整数")
    try:
        dimension = int(value)
    except (TypeError, ValueError) as error:
        raise RetrievalError("embedding dimension 必须是正整数") from error
    if dimension <= 0 or dimension > 65536:
        raise RetrievalError("embedding dimension 必须在 1 到 65536 之间")
    return dimension


def _normalize_embedding(
    embedding: Sequence[float],
    *,
    expected_dimension: int,
) -> tuple[float, ...]:
    try:
        values = tuple(float(value) for value in embedding)
    except (TypeError, ValueError) as error:
        raise RetrievalError("embedding 必须是数值序列") from error
    if len(values) != expected_dimension:
        raise RetrievalError(
            "embedding 维度不匹配："
            f"expected={expected_dimension} actual={len(values)}"
        )
    if any(not math.isfinite(value) for value in values):
        raise RetrievalError("embedding 包含非有限数值")
    return values


def _normalize_knowledge_source(source: KnowledgeSource) -> KnowledgeSource:
    extensions = _normalize_extensions(source.allowed_extensions)
    return KnowledgeSource(
        kb_id=_normalize_required_text(source.kb_id, "kb_id"),
        root_path=_normalize_required_text(source.root_path, "root_path"),
        scope_key=_normalize_required_text(source.scope_key, "scope_key"),
        allowed_extensions=extensions,
        enabled=bool(source.enabled),
        created_at=str(source.created_at).strip(),
        updated_at=str(source.updated_at).strip(),
    )


def _normalize_extensions(values: Iterable[str]) -> tuple[str, ...]:
    normalized: list[str] = []
    for value in values:
        extension = str(value).strip().lower()
        if not extension:
            continue
        if not extension.startswith("."):
            extension = f".{extension}"
        if not re.fullmatch(r"\.[a-z0-9]+", extension):
            raise RetrievalError(f"知识目录扩展名不合法：{extension}")
        if extension not in normalized:
            normalized.append(extension)
    if not normalized:
        raise RetrievalError("知识目录至少需要一个允许的扩展名")
    return tuple(normalized)


def _normalize_record_batch(
    records: Iterable[RetrievalRecord],
) -> list[RetrievalRecord]:
    normalized: list[RetrievalRecord] = []
    seen_ids: set[str] = set()
    for record in records:
        item = _normalize_retrieval_record(record)
        if item.record_id in seen_ids:
            raise RetrievalError(f"同一批次出现重复 record_id：{item.record_id}")
        normalized.append(item)
        seen_ids.add(item.record_id)
    return normalized


def _normalize_retrieval_record(record: RetrievalRecord) -> RetrievalRecord:
    corpus_type = str(record.corpus_type).strip().lower()
    if corpus_type not in CORPUS_TYPES:
        raise RetrievalError(f"不支持的 corpus_type：{corpus_type}")
    record_id = _normalize_required_text(record.record_id, "record_id")
    scope_key = _normalize_required_text(record.scope_key, "scope_key")
    content = _normalize_required_text(record.content, "content")
    kb_id = str(record.kb_id).strip()
    if corpus_type == CORPUS_TYPE_MEMORY and kb_id:
        raise RetrievalError("memory 索引记录不能携带 kb_id")
    if corpus_type == CORPUS_TYPE_KNOWLEDGE and not kb_id:
        raise RetrievalError("knowledge 索引记录必须携带 kb_id")
    metadata = _normalize_metadata(record.metadata)
    lexical_text = (
        str(record.lexical_text).strip()
        or build_retrieval_lexical_text(content)
    )
    return RetrievalRecord(
        record_id=record_id,
        corpus_type=corpus_type,
        scope_key=scope_key,
        content=content,
        kb_id=kb_id,
        document_id=str(record.document_id).strip(),
        content_hash=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        lexical_text=lexical_text,
        source_ref=str(record.source_ref).strip(),
        metadata=metadata,
        updated_at=str(record.updated_at).strip(),
    )


def _normalize_metadata(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise RetrievalError("metadata 必须是映射对象")
    normalized = {str(key): item for key, item in value.items()}
    try:
        json.dumps(normalized, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError) as error:
        raise RetrievalError("metadata 必须可以序列化为 JSON") from error
    return normalized


def _normalize_retrieval_query(query: RetrievalQuery) -> RetrievalQuery:
    text = _normalize_required_text(query.text, "query text")
    scope_keys = tuple(_unique_non_empty_texts(query.allowed_scope_keys))
    if not scope_keys:
        raise RetrievalError("检索必须显式提供 allowed_scope_keys")
    corpus_types = tuple(
        _unique_non_empty_texts(str(value).strip().lower() for value in query.corpus_types)
    )
    if not corpus_types or any(value not in CORPUS_TYPES for value in corpus_types):
        raise RetrievalError("检索 corpus_types 必须是 memory 和/或 knowledge")
    kb_ids = tuple(_unique_non_empty_texts(query.kb_ids))
    if CORPUS_TYPE_KNOWLEDGE in corpus_types and not kb_ids:
        raise RetrievalError("knowledge 检索必须显式提供 kb_ids 白名单")
    if query.limit <= 0:
        raise RetrievalError("检索 limit 必须大于 0")
    if query.candidate_limit <= 0:
        raise RetrievalError("检索 candidate_limit 必须大于 0")
    candidate_limit = max(int(query.limit), int(query.candidate_limit))
    return RetrievalQuery(
        text=text,
        allowed_scope_keys=scope_keys,
        corpus_types=corpus_types,
        kb_ids=kb_ids,
        limit=int(query.limit),
        candidate_limit=candidate_limit,
    )


def _row_matches_query(
    row_or_record: sqlite3.Row | RetrievalRecord,
    query: RetrievalQuery,
) -> bool:
    if isinstance(row_or_record, RetrievalRecord):
        corpus_type = row_or_record.corpus_type
        scope_key = row_or_record.scope_key
        kb_id = row_or_record.kb_id
    else:
        corpus_type = str(row_or_record["corpus_type"])
        scope_key = str(row_or_record["scope_key"])
        kb_id = str(row_or_record["kb_id"])
    if corpus_type not in query.corpus_types:
        return False
    if scope_key not in query.allowed_scope_keys:
        return False
    if corpus_type == CORPUS_TYPE_KNOWLEDGE and kb_id not in query.kb_ids:
        return False
    return corpus_type != CORPUS_TYPE_MEMORY or not kb_id


def _row_to_knowledge_source(row: sqlite3.Row) -> KnowledgeSource:
    try:
        raw_extensions = json.loads(str(row["allowed_extensions_json"]))
    except json.JSONDecodeError:
        raw_extensions = []
    return KnowledgeSource(
        kb_id=str(row["kb_id"]),
        root_path=str(row["root_path"]),
        scope_key=str(row["scope_key"]),
        allowed_extensions=tuple(str(value) for value in raw_extensions),
        enabled=bool(row["enabled"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_generation(row: sqlite3.Row) -> IndexGeneration:
    return IndexGeneration(
        generation_id=str(row["generation_id"]),
        status=str(row["status"]),
        embedding_model_fingerprint=str(row["embedding_model_fingerprint"]),
        embedding_dimension=int(row["embedding_dimension"]),
        record_count=int(row["record_count"]),
        created_at=str(row["created_at"]),
        activated_at=str(row["activated_at"]),
        vector_enabled=bool(row["vector_enabled"]),
    )


def _row_to_retrieval_record(row: sqlite3.Row) -> RetrievalRecord:
    try:
        metadata = json.loads(str(row["metadata_json"]))
    except json.JSONDecodeError:
        metadata = {}
    if not isinstance(metadata, dict):
        metadata = {}
    return RetrievalRecord(
        record_id=str(row["record_id"]),
        corpus_type=str(row["corpus_type"]),
        scope_key=str(row["scope_key"]),
        content=str(row["content"]),
        kb_id=str(row["kb_id"]),
        document_id=str(row["document_id"]),
        content_hash=str(row["content_hash"]),
        lexical_text=str(row["lexical_text"]),
        source_ref=str(row["source_ref"]),
        metadata=metadata,
        updated_at=str(row["updated_at"]),
    )


def build_retrieval_lexical_text(text: str) -> str:
    """生成可由 unicode61 索引的中英文词项；P2 会在切块时复用。"""
    normalized = str(text).lower()
    terms: list[str] = re.findall(r"[a-z0-9_]{2,}", normalized)
    for block in re.findall(r"[\u4e00-\u9fff]{2,}", normalized):
        terms.append(block)
        terms.extend(block[index : index + 2] for index in range(len(block) - 1))
        if len(block) > 3:
            terms.extend(block[index : index + 3] for index in range(len(block) - 2))
    return " ".join(_unique_non_empty_texts(terms))


def _build_fts_match_query(text: str) -> str:
    terms = build_retrieval_lexical_text(text).split()
    return " OR ".join(f'"{term.replace(chr(34), chr(34) * 2)}"' for term in terms)


def _normalize_required_text(value: Any, field_name: str) -> str:
    normalized = str(value).strip()
    if not normalized:
        raise RetrievalError(f"{field_name} 不能为空")
    return normalized


def _unique_non_empty_texts(values: Iterable[Any]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value).strip()
        if not text or text in seen:
            continue
        normalized.append(text)
        seen.add(text)
    return normalized


def _normalize_journal_mode(value: str) -> str:
    normalized = str(value).strip().upper()
    if normalized not in _SQLITE_JOURNAL_MODES:
        raise RetrievalError(f"不支持的 SQLite journal_mode：{value}")
    return normalized


def _ensure_retrieval_column(
    connection: sqlite3.Connection,
    table_name: str,
    column_name: str,
    column_definition: str,
) -> None:
    columns = {
        str(row["name"])
        for row in connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    }
    if column_name in columns:
        return
    connection.execute(
        f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_definition}"
    )
