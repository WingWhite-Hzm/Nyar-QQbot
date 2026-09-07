import hashlib
import io
import os
import sqlite3
import threading
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from nyar_bot.ai.retrieval import (
    CORPUS_TYPE_KNOWLEDGE,
    RAG_DOCUMENT_TABLE,
    KnowledgeSource,
    KnowledgeSourceRegistry,
    LazySqliteRetrievalConnectionFactory,
    RetrievalError,
    RetrievalIndex,
    RetrievalRecord,
    initialize_sqlite_retrieval_schema,
)


PARSER_VERSION = "p2-parser-v1"
CHUNKER_VERSION = "p2-chunker-v1"
DOCUMENT_STATUS_INDEXED = "indexed"
DOCUMENT_STATUS_ERROR = "error"
SUPPORTED_KNOWLEDGE_EXTENSIONS = frozenset({".txt", ".md", ".pdf"})
_DOCUMENT_ID_NAMESPACE = uuid.UUID("507f50a8-c10f-5d1f-a739-d267f6f7e6a2")
_SKIPPED_DIRECTORY_NAMES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".idea",
        ".vscode",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        "node_modules",
        "models",
        "model",
        "checkpoints",
        "weights",
        "cache",
        "logs",
        "log",
        "config",
        "configs",
        "configuration",
        "keys",
        "secrets",
        "secret",
        "credentials",
        "private",
    }
)
_SENSITIVE_FILE_TOKENS = (
    "secret",
    "password",
    "passwd",
    "credential",
    "api_key",
    "apikey",
    "private_key",
    "account",
    "config",
    "token",
)
_WINDOWS_REPARSE_POINT = 0x0400
_WINDOWS_HIDDEN = 0x0002
_PDF_PARSE_LOCK = threading.Lock()


class KnowledgeIngestionError(RetrievalError):
    """知识文件扫描、解析或状态持久化失败。"""


@dataclass(frozen=True, slots=True)
class KnowledgeIngestionSettings:
    """P2 的保守资源上限；避免异常文件拖垮常驻 Bot。"""

    max_file_bytes: int = 20 * 1024 * 1024
    max_document_chars: int = 2_000_000
    max_pdf_pages: int = 300
    max_pdf_stream_bytes: int = 16 * 1024 * 1024
    chunk_chars: int = 1200
    chunk_overlap_chars: int = 150

    def validate(self) -> None:
        if self.max_file_bytes <= 0:
            raise KnowledgeIngestionError("max_file_bytes 必须大于 0")
        if self.max_document_chars <= 0:
            raise KnowledgeIngestionError("max_document_chars 必须大于 0")
        if self.max_pdf_pages <= 0:
            raise KnowledgeIngestionError("max_pdf_pages 必须大于 0")
        if self.max_pdf_stream_bytes <= 0:
            raise KnowledgeIngestionError("max_pdf_stream_bytes 必须大于 0")
        if self.chunk_chars <= 0:
            raise KnowledgeIngestionError("chunk_chars 必须大于 0")
        if self.chunk_overlap_chars < 0:
            raise KnowledgeIngestionError("chunk_overlap_chars 不能小于 0")
        if self.chunk_overlap_chars >= self.chunk_chars:
            raise KnowledgeIngestionError(
                "chunk_overlap_chars 必须小于 chunk_chars"
            )


@dataclass(frozen=True, slots=True)
class KnowledgeDocumentState:
    """文件事实源的索引状态；不保存文件正文。"""

    document_id: str
    kb_id: str
    scope_key: str
    relative_path: str
    content_hash: str
    size_bytes: int
    modified_ns: int
    parser_version: str
    chunker_version: str
    status: str
    error_message: str = ""
    chunk_count: int = 0
    created_at: str = ""
    updated_at: str = ""


@dataclass(frozen=True, slots=True)
class KnowledgeSyncResult:
    """一次目录同步结果；便于 CLI、日志和后续维护页展示。"""

    kb_id: str
    scanned_files: int
    indexed_files: int
    unchanged_files: int
    deleted_files: int
    failed_files: int
    skipped_entries: int
    written_chunks: int
    deleted_chunks: int
    errors: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _SafeScanResult:
    files: tuple[Path, ...]
    skipped_entries: int


@dataclass(frozen=True, slots=True)
class _FileSnapshot:
    path: Path
    relative_path: str
    data: bytes
    content_hash: str
    size_bytes: int
    modified_ns: int


@dataclass(frozen=True, slots=True)
class _ParsedUnit:
    content: str
    start_line: int = 0
    end_line: int = 0
    page_number: int = 0


@dataclass(frozen=True, slots=True)
class _KnowledgeChunk:
    content: str
    start_line: int = 0
    end_line: int = 0
    page_number: int = 0


class SqliteKnowledgeDocumentRepository:
    """保存文件指纹和解析状态，供增量同步判断。"""

    def __init__(self, connection_factory: LazySqliteRetrievalConnectionFactory):
        self.connection_factory = connection_factory

    def get_document(
        self,
        kb_id: str,
        relative_path: str,
    ) -> KnowledgeDocumentState | None:
        connection = self._connect()
        try:
            row = connection.execute(
                f"""
                SELECT document_id, kb_id, scope_key, relative_path,
                       content_hash, size_bytes, modified_ns, parser_version,
                       chunker_version, status, error_message, chunk_count,
                       created_at, updated_at
                FROM {RAG_DOCUMENT_TABLE}
                WHERE kb_id = ? AND relative_path = ?
                """,
                (str(kb_id).strip(), _normalize_relative_path(relative_path)),
            ).fetchone()
            return _row_to_document_state(row) if row is not None else None
        except sqlite3.Error as error:
            raise KnowledgeIngestionError("知识文档状态读取失败") from error
        finally:
            connection.close()

    def list_documents(self, kb_id: str) -> list[KnowledgeDocumentState]:
        normalized_kb_id = str(kb_id).strip()
        if not normalized_kb_id:
            raise KnowledgeIngestionError("kb_id 不能为空")
        connection = self._connect()
        try:
            rows = connection.execute(
                f"""
                SELECT document_id, kb_id, scope_key, relative_path,
                       content_hash, size_bytes, modified_ns, parser_version,
                       chunker_version, status, error_message, chunk_count,
                       created_at, updated_at
                FROM {RAG_DOCUMENT_TABLE}
                WHERE kb_id = ?
                ORDER BY relative_path ASC
                """,
                (normalized_kb_id,),
            ).fetchall()
            return [_row_to_document_state(row) for row in rows]
        except sqlite3.Error as error:
            raise KnowledgeIngestionError("知识文档状态列表读取失败") from error
        finally:
            connection.close()

    def upsert_document(
        self,
        state: KnowledgeDocumentState,
    ) -> KnowledgeDocumentState:
        normalized = _normalize_document_state(state)
        connection = self._connect()
        try:
            with connection:
                connection.execute(
                    f"""
                    INSERT INTO {RAG_DOCUMENT_TABLE} (
                        document_id, kb_id, scope_key, relative_path,
                        content_hash, size_bytes, modified_ns, parser_version,
                        chunker_version, status, error_message, chunk_count,
                        created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                            CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    ON CONFLICT(document_id) DO UPDATE SET
                        kb_id = excluded.kb_id,
                        scope_key = excluded.scope_key,
                        relative_path = excluded.relative_path,
                        content_hash = excluded.content_hash,
                        size_bytes = excluded.size_bytes,
                        modified_ns = excluded.modified_ns,
                        parser_version = excluded.parser_version,
                        chunker_version = excluded.chunker_version,
                        status = excluded.status,
                        error_message = excluded.error_message,
                        chunk_count = excluded.chunk_count,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        normalized.document_id,
                        normalized.kb_id,
                        normalized.scope_key,
                        normalized.relative_path,
                        normalized.content_hash,
                        normalized.size_bytes,
                        normalized.modified_ns,
                        normalized.parser_version,
                        normalized.chunker_version,
                        normalized.status,
                        normalized.error_message,
                        normalized.chunk_count,
                    ),
                )
            stored = self.get_document(normalized.kb_id, normalized.relative_path)
            if stored is None:
                raise KnowledgeIngestionError("知识文档状态写入后读取失败")
            return stored
        except sqlite3.Error as error:
            raise KnowledgeIngestionError("知识文档状态写入失败") from error
        finally:
            connection.close()

    def delete_document(self, document_id: str) -> bool:
        normalized_id = str(document_id).strip()
        if not normalized_id:
            raise KnowledgeIngestionError("document_id 不能为空")
        connection = self._connect()
        try:
            with connection:
                cursor = connection.execute(
                    f"DELETE FROM {RAG_DOCUMENT_TABLE} WHERE document_id = ?",
                    (normalized_id,),
                )
                return cursor.rowcount > 0
        except sqlite3.Error as error:
            raise KnowledgeIngestionError("知识文档状态删除失败") from error
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        connection = self.connection_factory.connect()
        initialize_sqlite_retrieval_schema(connection)
        return connection


class KnowledgeIngestionService:
    """把已注册目录同步为可重建的知识 chunk 索引。"""

    def __init__(
        self,
        source_registry: KnowledgeSourceRegistry,
        document_repository: SqliteKnowledgeDocumentRepository,
        retrieval_index: RetrievalIndex,
        *,
        settings: KnowledgeIngestionSettings | None = None,
    ):
        self.source_registry = source_registry
        self.document_repository = document_repository
        self.retrieval_index = retrieval_index
        self.settings = settings or KnowledgeIngestionSettings()
        self.settings.validate()

    def sync_source(self, kb_id: str) -> KnowledgeSyncResult:
        source = self.source_registry.get_source(kb_id)
        if source is None:
            raise KnowledgeIngestionError(f"知识目录不存在：{kb_id}")
        if not source.enabled:
            raise KnowledgeIngestionError(f"知识目录已停用：{source.kb_id}")
        root = resolve_knowledge_root(source.root_path)
        scan = scan_knowledge_files(root, source.allowed_extensions)
        existing_states = {
            state.relative_path: state
            for state in self.document_repository.list_documents(source.kb_id)
        }

        indexed_files = 0
        unchanged_files = 0
        failed_files = 0
        written_chunks = 0
        deleted_files = 0
        deleted_chunks = 0
        errors: list[str] = []
        seen_paths: set[str] = set()

        for file_path in scan.files:
            relative_path = _relative_path(root, file_path)
            seen_paths.add(relative_path)
            previous = existing_states.get(relative_path)
            try:
                snapshot = read_safe_file_snapshot(
                    root,
                    file_path,
                    max_file_bytes=self.settings.max_file_bytes,
                )
                if _document_is_unchanged(previous, source, snapshot):
                    unchanged_files += 1
                    continue
                chunks = parse_and_chunk_snapshot(snapshot, self.settings)
                document_id = stable_document_id(source.kb_id, relative_path)
                records = _chunks_to_records(source, snapshot, document_id, chunks)
                self.retrieval_index.replace_document_records(document_id, records)
                self.document_repository.upsert_document(
                    KnowledgeDocumentState(
                        document_id=document_id,
                        kb_id=source.kb_id,
                        scope_key=source.scope_key,
                        relative_path=relative_path,
                        content_hash=snapshot.content_hash,
                        size_bytes=snapshot.size_bytes,
                        modified_ns=snapshot.modified_ns,
                        parser_version=PARSER_VERSION,
                        chunker_version=CHUNKER_VERSION,
                        status=DOCUMENT_STATUS_INDEXED,
                        chunk_count=len(chunks),
                    )
                )
                indexed_files += 1
                written_chunks += len(chunks)
            except Exception as error:
                failed_files += 1
                errors.append(f"{relative_path}: {error}")
                self._record_file_error(source, relative_path, previous, error)

        for relative_path, state in existing_states.items():
            if relative_path in seen_paths:
                continue
            try:
                removed = self.retrieval_index.delete_document_records(
                    source.kb_id,
                    state.document_id,
                )
                self.document_repository.delete_document(state.document_id)
                deleted_files += 1
                deleted_chunks += removed
            except Exception as error:
                failed_files += 1
                errors.append(f"{relative_path}: 删除旧索引失败：{error}")

        return KnowledgeSyncResult(
            kb_id=source.kb_id,
            scanned_files=len(scan.files),
            indexed_files=indexed_files,
            unchanged_files=unchanged_files,
            deleted_files=deleted_files,
            failed_files=failed_files,
            skipped_entries=scan.skipped_entries,
            written_chunks=written_chunks,
            deleted_chunks=deleted_chunks,
            errors=tuple(errors),
        )

    def _record_file_error(
        self,
        source: KnowledgeSource,
        relative_path: str,
        previous: KnowledgeDocumentState | None,
        error: Exception,
    ) -> None:
        document_id = stable_document_id(source.kb_id, relative_path)
        try:
            self.document_repository.upsert_document(
                KnowledgeDocumentState(
                    document_id=document_id,
                    kb_id=source.kb_id,
                    scope_key=source.scope_key,
                    relative_path=relative_path,
                    content_hash=(previous.content_hash if previous else ""),
                    size_bytes=(previous.size_bytes if previous else 0),
                    modified_ns=(previous.modified_ns if previous else 0),
                    parser_version=PARSER_VERSION,
                    chunker_version=CHUNKER_VERSION,
                    status=DOCUMENT_STATUS_ERROR,
                    error_message=str(error)[:1000],
                    chunk_count=(previous.chunk_count if previous else 0),
                )
            )
        except Exception:
            # 主错误会通过同步结果返回；状态记录失败不能覆盖原始诊断。
            return


def resolve_knowledge_root(root_path: str | Path) -> Path:
    """规范化知识目录，并拒绝 UNC 或以重解析点作为根目录。"""
    raw_path = str(root_path).strip()
    if not raw_path:
        raise KnowledgeIngestionError("知识目录路径不能为空")
    if _looks_like_unc_path(raw_path):
        raise KnowledgeIngestionError("知识目录不允许使用 UNC/网络路径")
    path = Path(raw_path)
    if not path.exists():
        raise KnowledgeIngestionError(f"知识目录不存在：{path}")
    if not path.is_dir():
        raise KnowledgeIngestionError(f"知识目录不是文件夹：{path}")
    if _is_reparse_point(path):
        raise KnowledgeIngestionError(f"知识目录根路径不能是符号链接或重解析点：{path}")
    try:
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise KnowledgeIngestionError(f"知识目录无法解析：{path}") from error
    if _looks_like_unc_path(str(resolved)):
        raise KnowledgeIngestionError("知识目录解析后指向 UNC/网络路径")
    return resolved


def scan_knowledge_files(
    root: Path,
    allowed_extensions: Iterable[str],
) -> _SafeScanResult:
    """不跟随链接地扫描白名单文件，并默认跳过敏感目录和文件。"""
    normalized_root = resolve_knowledge_root(root)
    extensions = {
        _normalize_extension(extension)
        for extension in allowed_extensions
        if str(extension).strip()
    }
    extensions.intersection_update(SUPPORTED_KNOWLEDGE_EXTENSIONS)
    if not extensions:
        raise KnowledgeIngestionError("知识目录没有 P2 支持的文件扩展名")

    files: list[Path] = []
    skipped_entries = 0
    pending = [normalized_root]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name.casefold())
        except OSError as error:
            raise KnowledgeIngestionError(f"知识目录无法扫描：{directory}") from error
        for entry in entries:
            path = Path(entry.path)
            try:
                if _is_hidden_path(path) or _is_reparse_point(path):
                    skipped_entries += 1
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if entry.name.casefold() in _SKIPPED_DIRECTORY_NAMES:
                        skipped_entries += 1
                        continue
                    _require_within_root(normalized_root, path)
                    pending.append(path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    skipped_entries += 1
                    continue
            except OSError:
                skipped_entries += 1
                continue
            if path.suffix.casefold() not in extensions or _is_sensitive_file_name(path.name):
                skipped_entries += 1
                continue
            _require_within_root(normalized_root, path)
            files.append(path)
    files.sort(key=lambda path: _relative_path(normalized_root, path).casefold())
    return _SafeScanResult(files=tuple(files), skipped_entries=skipped_entries)


def read_safe_file_snapshot(
    root: Path,
    file_path: Path,
    *,
    max_file_bytes: int,
) -> _FileSnapshot:
    """在读取前后校验文件身份，降低扫描期间链接替换造成的越界风险。"""
    normalized_root = resolve_knowledge_root(root)
    safe_path = _require_safe_regular_file(normalized_root, file_path)
    before = safe_path.stat(follow_symlinks=False)
    if before.st_size > max_file_bytes:
        raise KnowledgeIngestionError(
            f"文件超过大小上限：{_relative_path(normalized_root, safe_path)}"
        )
    try:
        with safe_path.open("rb") as file:
            opened = os.fstat(file.fileno())
            if not _same_file_identity(before, opened):
                raise KnowledgeIngestionError("文件在打开前发生变化")
            data = file.read(max_file_bytes + 1)
    except OSError as error:
        raise KnowledgeIngestionError(f"文件读取失败：{safe_path.name}") from error
    if len(data) > max_file_bytes:
        raise KnowledgeIngestionError(
            f"文件超过大小上限：{_relative_path(normalized_root, safe_path)}"
        )
    after = safe_path.stat(follow_symlinks=False)
    if not _same_file_snapshot(before, after):
        raise KnowledgeIngestionError("文件在读取期间发生变化，请重新同步")
    return _FileSnapshot(
        path=safe_path,
        relative_path=_relative_path(normalized_root, safe_path),
        data=data,
        content_hash=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
        modified_ns=int(after.st_mtime_ns),
    )


def parse_and_chunk_snapshot(
    snapshot: _FileSnapshot,
    settings: KnowledgeIngestionSettings,
) -> list[_KnowledgeChunk]:
    extension = snapshot.path.suffix.casefold()
    if extension in {".txt", ".md"}:
        units = _parse_utf8_text(snapshot, settings)
    elif extension == ".pdf":
        units = _parse_pdf(snapshot, settings)
    else:
        raise KnowledgeIngestionError(f"不支持的文件类型：{extension}")
    return _chunk_units(units, settings)


def stable_document_id(kb_id: str, relative_path: str) -> str:
    payload = f"{str(kb_id).strip()}\0{_normalize_relative_path(relative_path)}"
    return str(uuid.uuid5(_DOCUMENT_ID_NAMESPACE, payload))


def _parse_utf8_text(
    snapshot: _FileSnapshot,
    settings: KnowledgeIngestionSettings,
) -> list[_ParsedUnit]:
    if b"\x00" in snapshot.data:
        raise KnowledgeIngestionError("文本文件包含 NUL 字节，疑似二进制文件")
    try:
        text = snapshot.data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise KnowledgeIngestionError("文本文件必须使用 UTF-8 或 UTF-8-SIG") from error
    text = _normalize_text(text)
    if len(text) > settings.max_document_chars:
        raise KnowledgeIngestionError("文本内容超过字符上限")
    return [
        _ParsedUnit(content=line.rstrip(), start_line=index, end_line=index)
        for index, line in enumerate(text.split("\n"), start=1)
        if line.strip()
    ]


def _parse_pdf(
    snapshot: _FileSnapshot,
    settings: KnowledgeIngestionSettings,
) -> list[_ParsedUnit]:
    try:
        from pypdf import PdfReader
        from pypdf import filters as pdf_filters
    except ImportError as error:
        raise KnowledgeIngestionError(
            "缺少 pypdf；请安装 requirements-rag.txt"
        ) from error
    try:
        # pypdf 的解压上限是进程级配置，因此在锁内暂时收紧并在结束后恢复。
        with _PDF_PARSE_LOCK:
            original_limit = pdf_filters.ZLIB_MAX_OUTPUT_LENGTH
            pdf_filters.ZLIB_MAX_OUTPUT_LENGTH = min(
                original_limit,
                settings.max_pdf_stream_bytes,
            )
            try:
                reader = PdfReader(io.BytesIO(snapshot.data), strict=False)
                if reader.is_encrypted:
                    raise KnowledgeIngestionError("暂不支持加密 PDF")
                if len(reader.pages) > settings.max_pdf_pages:
                    raise KnowledgeIngestionError("PDF 页数超过上限")
                units: list[_ParsedUnit] = []
                total_chars = 0
                for page_number, page in enumerate(reader.pages, start=1):
                    text = _normalize_text(page.extract_text() or "")
                    total_chars += len(text)
                    if total_chars > settings.max_document_chars:
                        raise KnowledgeIngestionError("PDF 提取文本超过字符上限")
                    for line in text.split("\n"):
                        if line.strip():
                            units.append(
                                _ParsedUnit(
                                    content=line.rstrip(),
                                    page_number=page_number,
                                )
                            )
            finally:
                pdf_filters.ZLIB_MAX_OUTPUT_LENGTH = original_limit
        if not units:
            raise KnowledgeIngestionError("PDF 没有可读取的文本层")
        return units
    except KnowledgeIngestionError:
        raise
    except Exception as error:
        raise KnowledgeIngestionError("PDF 解析失败或没有可读取的文本层") from error


def _chunk_units(
    units: Sequence[_ParsedUnit],
    settings: KnowledgeIngestionSettings,
) -> list[_KnowledgeChunk]:
    expanded = _split_oversized_units(units, settings.chunk_chars)
    if not expanded:
        return []
    chunks: list[_KnowledgeChunk] = []
    current: list[_ParsedUnit] = []
    current_chars = 0
    current_page = expanded[0].page_number

    for unit in expanded:
        page_changed = bool(current) and unit.page_number != current_page
        separator = 1 if current else 0
        would_overflow = current_chars + separator + len(unit.content) > settings.chunk_chars
        if current and (page_changed or would_overflow):
            chunks.append(_units_to_chunk(current))
            if page_changed:
                current = []
            else:
                current = _overlap_tail(current, settings.chunk_overlap_chars)
            current_chars = _joined_length(current)
        if current and current_chars + 1 + len(unit.content) > settings.chunk_chars:
            current = []
            current_chars = 0
        if not current:
            current_page = unit.page_number
        current.append(unit)
        current_chars = _joined_length(current)
    if current:
        chunks.append(_units_to_chunk(current))
    return chunks


def _split_oversized_units(
    units: Sequence[_ParsedUnit],
    chunk_chars: int,
) -> list[_ParsedUnit]:
    expanded: list[_ParsedUnit] = []
    for unit in units:
        content = unit.content.strip()
        if not content:
            continue
        if len(content) <= chunk_chars:
            expanded.append(
                _ParsedUnit(
                    content=content,
                    start_line=unit.start_line,
                    end_line=unit.end_line,
                    page_number=unit.page_number,
                )
            )
            continue
        for start in range(0, len(content), chunk_chars):
            expanded.append(
                _ParsedUnit(
                    content=content[start : start + chunk_chars],
                    start_line=unit.start_line,
                    end_line=unit.end_line,
                    page_number=unit.page_number,
                )
            )
    return expanded


def _overlap_tail(
    units: Sequence[_ParsedUnit],
    overlap_chars: int,
) -> list[_ParsedUnit]:
    if overlap_chars <= 0:
        return []
    selected: list[_ParsedUnit] = []
    total = 0
    for unit in reversed(units):
        next_total = total + (1 if selected else 0) + len(unit.content)
        if next_total > overlap_chars:
            break
        selected.append(unit)
        total = next_total
    selected.reverse()
    return selected


def _units_to_chunk(units: Sequence[_ParsedUnit]) -> _KnowledgeChunk:
    return _KnowledgeChunk(
        content="\n".join(unit.content for unit in units).strip(),
        start_line=min((unit.start_line for unit in units if unit.start_line), default=0),
        end_line=max((unit.end_line for unit in units if unit.end_line), default=0),
        page_number=next(
            (unit.page_number for unit in units if unit.page_number),
            0,
        ),
    )


def _chunks_to_records(
    source: KnowledgeSource,
    snapshot: _FileSnapshot,
    document_id: str,
    chunks: Sequence[_KnowledgeChunk],
) -> list[RetrievalRecord]:
    records: list[RetrievalRecord] = []
    for index, chunk in enumerate(chunks):
        locator = _chunk_locator(snapshot.relative_path, chunk)
        record_id = "knowledge:" + hashlib.sha256(
            f"{source.kb_id}\0{document_id}\0{index}".encode("utf-8")
        ).hexdigest()
        records.append(
            RetrievalRecord(
                record_id=record_id,
                corpus_type=CORPUS_TYPE_KNOWLEDGE,
                scope_key=source.scope_key,
                content=chunk.content,
                kb_id=source.kb_id,
                document_id=document_id,
                source_ref=locator,
                metadata={
                    "relative_path": snapshot.relative_path,
                    "chunk_index": index,
                    "page_number": chunk.page_number,
                    "start_line": chunk.start_line,
                    "end_line": chunk.end_line,
                    "file_content_hash": snapshot.content_hash,
                },
            )
        )
    return records


def _chunk_locator(relative_path: str, chunk: _KnowledgeChunk) -> str:
    if chunk.page_number:
        return f"{relative_path}:p{chunk.page_number}"
    if chunk.start_line == chunk.end_line:
        return f"{relative_path}:L{chunk.start_line}"
    return f"{relative_path}:L{chunk.start_line}-L{chunk.end_line}"


def _document_is_unchanged(
    previous: KnowledgeDocumentState | None,
    source: KnowledgeSource,
    snapshot: _FileSnapshot,
) -> bool:
    return bool(
        previous is not None
        and previous.status == DOCUMENT_STATUS_INDEXED
        and previous.scope_key == source.scope_key
        and previous.content_hash == snapshot.content_hash
        and previous.parser_version == PARSER_VERSION
        and previous.chunker_version == CHUNKER_VERSION
    )


def _normalize_document_state(
    state: KnowledgeDocumentState,
) -> KnowledgeDocumentState:
    status = str(state.status).strip().lower()
    if status not in {DOCUMENT_STATUS_INDEXED, DOCUMENT_STATUS_ERROR}:
        raise KnowledgeIngestionError(f"不支持的文档状态：{status}")
    if state.size_bytes < 0 or state.modified_ns < 0 or state.chunk_count < 0:
        raise KnowledgeIngestionError("文档状态中的计数不能小于 0")
    return KnowledgeDocumentState(
        document_id=_required_text(state.document_id, "document_id"),
        kb_id=_required_text(state.kb_id, "kb_id"),
        scope_key=_required_text(state.scope_key, "scope_key"),
        relative_path=_normalize_relative_path(state.relative_path),
        content_hash=str(state.content_hash).strip(),
        size_bytes=int(state.size_bytes),
        modified_ns=int(state.modified_ns),
        parser_version=_required_text(state.parser_version, "parser_version"),
        chunker_version=_required_text(state.chunker_version, "chunker_version"),
        status=status,
        error_message=str(state.error_message).strip(),
        chunk_count=int(state.chunk_count),
        created_at=str(state.created_at).strip(),
        updated_at=str(state.updated_at).strip(),
    )


def _row_to_document_state(row: sqlite3.Row) -> KnowledgeDocumentState:
    return KnowledgeDocumentState(
        document_id=str(row["document_id"]),
        kb_id=str(row["kb_id"]),
        scope_key=str(row["scope_key"]),
        relative_path=str(row["relative_path"]),
        content_hash=str(row["content_hash"]),
        size_bytes=int(row["size_bytes"]),
        modified_ns=int(row["modified_ns"]),
        parser_version=str(row["parser_version"]),
        chunker_version=str(row["chunker_version"]),
        status=str(row["status"]),
        error_message=str(row["error_message"]),
        chunk_count=int(row["chunk_count"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _require_safe_regular_file(root: Path, path: Path) -> Path:
    if _is_hidden_path(path) or _is_reparse_point(path):
        raise KnowledgeIngestionError("拒绝读取隐藏文件、符号链接或重解析点")
    resolved = _require_within_root(root, path)
    if not resolved.is_file():
        raise KnowledgeIngestionError("知识条目不是普通文件")
    return resolved


def _require_within_root(root: Path, path: Path) -> Path:
    try:
        resolved_root = root.resolve(strict=True)
        resolved_path = path.resolve(strict=True)
        common = os.path.commonpath((str(resolved_root), str(resolved_path)))
    except (OSError, ValueError) as error:
        raise KnowledgeIngestionError(f"知识路径无法安全解析：{path}") from error
    if os.path.normcase(common) != os.path.normcase(str(resolved_root)):
        raise KnowledgeIngestionError(f"知识路径越过注册根目录：{path}")
    return resolved_path


def _is_reparse_point(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        if callable(is_junction) and is_junction():
            return True
        attributes = getattr(path.stat(follow_symlinks=False), "st_file_attributes", 0)
        return bool(attributes & _WINDOWS_REPARSE_POINT)
    except OSError:
        return True


def _is_hidden_path(path: Path) -> bool:
    if path.name.startswith("."):
        return True
    try:
        attributes = getattr(path.stat(follow_symlinks=False), "st_file_attributes", 0)
        return bool(attributes & _WINDOWS_HIDDEN)
    except OSError:
        return True


def _is_sensitive_file_name(name: str) -> bool:
    normalized = name.casefold()
    return any(token in normalized for token in _SENSITIVE_FILE_TOKENS)


def _looks_like_unc_path(value: str) -> bool:
    normalized = str(value).strip().replace("/", "\\")
    return normalized.startswith("\\\\")


def _relative_path(root: Path, path: Path) -> str:
    resolved = _require_within_root(root, path)
    return resolved.relative_to(root.resolve(strict=True)).as_posix()


def _normalize_relative_path(value: str) -> str:
    normalized = str(value).strip().replace("\\", "/")
    if not normalized:
        raise KnowledgeIngestionError("relative_path 不能为空")
    candidate = Path(normalized)
    if candidate.is_absolute() or any(part in {"", ".", ".."} for part in candidate.parts):
        raise KnowledgeIngestionError(f"relative_path 不安全：{value}")
    return "/".join(candidate.parts)


def _normalize_extension(value: str) -> str:
    normalized = str(value).strip().casefold()
    return normalized if normalized.startswith(".") else f".{normalized}"


def _normalize_text(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n").strip()


def _joined_length(units: Sequence[_ParsedUnit]) -> int:
    return sum(len(unit.content) for unit in units) + max(0, len(units) - 1)


def _same_file_identity(first: os.stat_result, second: os.stat_result) -> bool:
    first_inode = getattr(first, "st_ino", 0)
    second_inode = getattr(second, "st_ino", 0)
    if first_inode and second_inode and first_inode != second_inode:
        return False
    return int(first.st_size) == int(second.st_size)


def _same_file_snapshot(first: os.stat_result, second: os.stat_result) -> bool:
    return _same_file_identity(first, second) and int(first.st_mtime_ns) == int(
        second.st_mtime_ns
    )


def _required_text(value: object, field_name: str) -> str:
    normalized = str(value).strip()
    if not normalized:
        raise KnowledgeIngestionError(f"{field_name} 不能为空")
    return normalized
