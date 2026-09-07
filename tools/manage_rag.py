import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from nyar_bot.ai.knowledge_ingestion import resolve_knowledge_root
from nyar_bot.ai.knowledge_rag import (
    build_knowledge_ingestion_service,
    build_knowledge_retrieval_components,
    build_knowledge_store,
    render_knowledge_hits,
)
from nyar_bot.ai.memory_rag import (
    LongTermMemoryIndexSyncService,
    build_long_term_memory_repository,
    rebuild_retrieval_index,
)
from nyar_bot.ai.retrieval import (
    KnowledgeSource,
)
from nyar_bot.config import load_ai_config


def main() -> int:
    args = parse_args()
    try:
        config = load_ai_config(args.config)
        result = run_command(args, config)
    except Exception as error:
        if args.format == "json":
            print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        else:
            print(f"RAG 管理命令失败：{error}")
        return 1

    if args.format == "json":
        print(json.dumps({"ok": True, "result": result}, ensure_ascii=False, indent=2))
    else:
        print_text_result(args.command, result)
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="管理本地知识与长时记忆混合索引。")
    parser.add_argument("--config", default="config.json", help="项目配置文件路径。")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    subparsers = parser.add_subparsers(dest="command", required=True)

    source_add = subparsers.add_parser("source-add", help="注册或更新知识目录。")
    source_add.add_argument("--kb-id", required=True)
    source_add.add_argument("--root", required=True)
    source_add.add_argument(
        "--scope",
        required=True,
        help="必须显式填写 global、group:... 或 private:user:... 等作用域。",
    )
    source_add.add_argument(
        "--extensions",
        nargs="+",
        default=[".txt", ".md", ".pdf"],
    )

    subparsers.add_parser("source-list", help="列出已注册知识目录。")

    source_status = subparsers.add_parser("source-status", help="启用或停用知识目录。")
    source_status.add_argument("--kb-id", required=True)
    source_status.add_argument("--enabled", choices=("true", "false"), required=True)

    sync = subparsers.add_parser("sync", help="增量同步一个知识目录。")
    sync.add_argument("--kb-id", required=True)

    documents = subparsers.add_parser("documents", help="查看一个知识库的文件状态。")
    documents.add_argument("--kb-id", required=True)

    subparsers.add_parser("memory-sync", help="增量同步正式长时记忆。")
    subparsers.add_parser(
        "index-rebuild",
        help="按当前 embedding 模型原子重建完整索引。",
    )
    subparsers.add_parser("index-status", help="查看当前 generation 与检索模式。")

    search = subparsers.add_parser("search", help="执行当前配置模式的安全检索。")
    search.add_argument("--query", required=True)
    search.add_argument("--scope", action="append", required=True)
    search.add_argument("--kb-id", action="append", required=True)
    search.add_argument("--limit", type=int, default=4)
    return parser.parse_args()


def run_command(args: argparse.Namespace, config) -> object:
    components = build_knowledge_retrieval_components(config)
    if args.command == "source-add":
        root = resolve_knowledge_root(args.root)
        source = components.source_registry.upsert_source(
            KnowledgeSource(
                kb_id=args.kb_id,
                root_path=str(root),
                scope_key=args.scope,
                allowed_extensions=tuple(args.extensions),
            )
        )
        return asdict(source)
    if args.command == "source-list":
        return [
            asdict(source)
            for source in components.source_registry.list_sources(
                include_disabled=True
            )
        ]
    if args.command == "source-status":
        source = components.source_registry.get_source(args.kb_id)
        if source is None:
            raise ValueError(f"知识目录不存在：{args.kb_id}")
        updated = components.source_registry.upsert_source(
            KnowledgeSource(
                kb_id=source.kb_id,
                root_path=source.root_path,
                scope_key=source.scope_key,
                allowed_extensions=source.allowed_extensions,
                enabled=args.enabled == "true",
            )
        )
        return asdict(updated)
    if args.command == "sync":
        return asdict(build_knowledge_ingestion_service(config).sync_source(args.kb_id))
    if args.command == "documents":
        return [
            asdict(document)
            for document in components.document_repository.list_documents(args.kb_id)
        ]
    if args.command == "memory-sync":
        memory_repository = build_long_term_memory_repository(config)
        return asdict(
            LongTermMemoryIndexSyncService(
                memory_repository,
                components.retrieval_index,
            ).sync()
        )
    if args.command == "index-rebuild":
        if components.embedding_provider is None:
            raise ValueError(
                "index-rebuild 需要 rag_retrieval_mode=hybrid；"
                "词法模式不需要生成向量"
            )
        return asdict(
            rebuild_retrieval_index(
                components.retrieval_index,
                build_long_term_memory_repository(config),
            )
        )
    if args.command == "index-status":
        generation = components.retrieval_index.active_generation()
        return {
            "retrieval_mode": config.rag_retrieval_mode,
            "embedding_model": (
                components.embedding_provider.model_fingerprint
                if components.embedding_provider is not None
                else None
            ),
            "generation": asdict(generation) if generation is not None else None,
        }
    if args.command == "search":
        hits = build_knowledge_store(config).find_knowledge(
            query=args.query,
            allowed_scope_keys=tuple(args.scope),
            limit=args.limit,
            kb_ids=tuple(args.kb_id),
        )
        return {
            "retrieval_mode": config.rag_retrieval_mode,
            "references": [
                {
                    "record_id": hit.record.record_id,
                    "kb_id": hit.record.kb_id,
                    "scope_key": hit.record.scope_key,
                    "source_ref": hit.record.source_ref,
                    "content": hit.record.content,
                    "score": hit.score,
                    "lexical_rank": hit.lexical_rank,
                    "vector_rank": hit.vector_rank,
                    "vector_distance": hit.vector_distance,
                }
                for hit in hits
            ],
            "rendered": render_knowledge_hits(
                hits,
                max_chars=max(config.rag_prompt_chars, 4000),
            ),
        }
    raise ValueError(f"未知命令：{args.command}")


def print_text_result(command: str, result: object) -> None:
    if command == "search" and isinstance(result, dict):
        rendered = str(result.get("rendered", "")).strip()
        print(rendered or "没有命中允许范围内的资料。")
        return
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    raise SystemExit(main())
