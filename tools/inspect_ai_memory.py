import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from nyar_bot.ai.memory_debug import MemoryDebugService, build_memory_debug_service
from nyar_bot.ai.memory_repository import MemoryRepositoryError
from nyar_bot.config import ConfigError, load_ai_config


def main() -> int:
    args = parse_args()
    try:
        service = build_memory_debug_service(load_ai_config(args.config))
        payload = _run_command(service, args)
    except (ConfigError, MemoryRepositoryError, ValueError) as error:
        print(f"记忆调试工具失败：{error}", file=sys.stderr)
        return 1

    if args.format == "json":
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_text(payload, args.command)
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="本地 AI 记忆维护工具；支持只读、dry-run 和显式确认的半写入操作。"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config.json"),
        help="机器人 config.json 路径；工具只读取其中的 ai 配置。",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="输出格式。",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("overview", help="查看长时记忆和候选池总览。")

    export_parser = subparsers.add_parser(
        "export",
        help="导出本地维护快照，供备份或未来 localhost 前端调试使用。",
    )
    export_parser.add_argument("--output", type=Path, default=None, help="写入 JSON 文件路径；省略时输出到控制台。")
    export_parser.add_argument("--overwrite", action="store_true", help="允许覆盖已有导出文件。")
    export_parser.add_argument("--status", default="all", help="导出的候选状态；使用 all 表示全部状态。")
    export_parser.add_argument("--limit", type=int, default=0, help="最多导出多少条候选；小于等于 0 表示不限制。")
    export_parser.add_argument("--query", default="", help="按候选内容、分类、标签、来源等文本筛选。")
    export_parser.add_argument("--scope", default="", help="只导出指定作用域的候选。")
    export_parser.add_argument("--without-candidates", action="store_true", help="导出时不包含候选池明细。")

    restore_parser = subparsers.add_parser(
        "restore",
        help="从维护快照恢复长时记忆；没有 --yes 时只预览。",
    )
    restore_parser.add_argument("--input", type=Path, required=True, help="由 export 生成的 JSON 快照路径。")
    restore_parser.add_argument("--include-candidates", action="store_true", help="同时恢复候选池；默认只恢复长时记忆作用域。")
    restore_parser.add_argument("--replace-candidates", action="store_true", help="恢复候选池时先清空当前候选池；会隐含 include-candidates。")
    _add_confirm_argument(restore_parser)

    subparsers.add_parser("scopes", help="列出已有长时记忆作用域。")

    show_parser = subparsers.add_parser("show", help="查看指定作用域的长时记忆。")
    show_parser.add_argument("--scope", required=True, help="记忆作用域 scope_key。")

    rolling_scopes_parser = subparsers.add_parser(
        "rolling-scopes",
        help="按域列出感觉记忆或短时记忆。",
    )
    rolling_scopes_parser.add_argument(
        "--layer",
        choices=("sensory", "short_term", "short"),
        required=True,
        help="滚动记忆层：sensory=感觉记忆，short_term=短时记忆。",
    )

    rolling_show_parser = subparsers.add_parser(
        "rolling-show",
        help="查看某个作用域下的感觉记忆或短时记忆。",
    )
    rolling_show_parser.add_argument(
        "--layer",
        choices=("sensory", "short_term", "short"),
        required=True,
        help="滚动记忆层：sensory=感觉记忆，short_term=短时记忆。",
    )
    rolling_show_parser.add_argument("--scope", required=True, help="记忆作用域 scope_key。")
    rolling_show_parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="最多显示最近多少条；小于等于 0 表示不限制。",
    )

    rolling_clear_parser = subparsers.add_parser(
        "rolling-clear",
        help="清空某个作用域下的感觉记忆或短时记忆。",
    )
    rolling_clear_parser.add_argument(
        "--layer",
        choices=("sensory", "short_term", "short"),
        required=True,
        help="滚动记忆层：sensory=感觉记忆，short_term=短时记忆。",
    )
    rolling_clear_parser.add_argument("--scope", required=True, help="记忆作用域 scope_key。")
    _add_confirm_argument(rolling_clear_parser)

    candidate_parser = subparsers.add_parser(
        "candidates",
        help="查看长时记忆候选池。",
    )
    candidate_parser.add_argument(
        "--status",
        default="pending",
        help="候选状态；使用 all 查看全部状态。",
    )
    candidate_parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="最多显示多少条；小于等于 0 表示不限制。",
    )
    candidate_parser.add_argument("--query", default="", help="按候选内容、分类、标签、来源等文本筛选。")
    candidate_parser.add_argument("--scope", default="", help="只显示指定作用域的候选。")

    conflict_parser = subparsers.add_parser(
        "conflicts",
        help="预览候选池中需要人工确认的长时记忆冲突。",
    )
    conflict_parser.add_argument(
        "--status",
        default="pending",
        help="候选状态；使用 all 查看全部状态。",
    )
    conflict_parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="最多检查多少条候选；小于等于 0 表示不限制。",
    )

    review_parser = subparsers.add_parser(
        "review-preview",
        help="预览候选审核决策，不写入正式记忆，也不更新候选状态。",
    )
    review_parser.add_argument(
        "--status",
        default="pending",
        help="候选状态；使用 all 查看全部状态。",
    )
    review_parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="最多检查多少条候选；小于等于 0 表示不限制。",
    )

    compact_parser = subparsers.add_parser(
        "compact-preview",
        help="预览指定作用域的长时记忆压缩结果，不写回。",
    )
    compact_parser.add_argument("--scope", required=True, help="记忆作用域 scope_key。")

    review_apply_parser = subparsers.add_parser(
        "review-apply",
        help="执行一批 pending 候选审核，可能写入正式长时记忆。",
    )
    review_apply_parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="最多审核多少条 pending 候选。",
    )
    _add_confirm_argument(review_apply_parser)

    status_parser = subparsers.add_parser(
        "candidate-status",
        help="按候选列表序号手动修改候选状态。",
    )
    status_parser.add_argument("--index", type=int, default=None, help="候选列表序号，从 1 开始。")
    status_parser.add_argument("--id", dest="candidate_id", default="", help="候选稳定短 ID，可从 candidates 命令复制。")
    status_parser.add_argument(
        "--status",
        required=True,
        choices=(
            "pending",
            "accepted",
            "duplicate",
            "needs_review",
            "rejected",
            "resolved",
            "resolution_failed",
        ),
        help="要写入的新状态。",
    )
    status_parser.add_argument(
        "--status-filter",
        default="pending",
        help="用于定位候选的原状态筛选；使用 all 表示全部状态。",
    )
    status_parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="用于定位候选的列表上限；小于等于 0 表示不限制。",
    )
    status_parser.add_argument("--query", default="", help="用于定位候选的文本筛选。")
    status_parser.add_argument("--scope", default="", help="用于定位候选的作用域筛选。")
    _add_confirm_argument(status_parser)

    promote_parser = subparsers.add_parser(
        "candidate-promote",
        help="按候选列表序号手动提升候选为正式长时记忆。",
    )
    promote_parser.add_argument("--index", type=int, default=None, help="候选列表序号，从 1 开始。")
    promote_parser.add_argument("--id", dest="candidate_id", default="", help="候选稳定短 ID，可从 candidates 命令复制。")
    promote_parser.add_argument(
        "--status-filter",
        default="needs_review",
        help="用于定位候选的原状态筛选；使用 all 表示全部状态。",
    )
    promote_parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="用于定位候选的列表上限；小于等于 0 表示不限制。",
    )
    promote_parser.add_argument("--query", default="", help="用于定位候选的文本筛选。")
    promote_parser.add_argument("--scope", default="", help="用于定位候选的作用域筛选。")
    _add_confirm_argument(promote_parser)

    resolve_parser = subparsers.add_parser(
        "candidate-resolve",
        help="按精确 entry_id 执行已审核的遗忘或替代请求。",
    )
    resolve_parser.add_argument(
        "--id",
        dest="candidate_id",
        required=True,
        help="待处理候选的稳定短 ID。",
    )
    resolve_parser.add_argument(
        "--target-entry-id",
        required=True,
        help="要遗忘或替代的正式长时记忆 entry_id。",
    )
    resolve_parser.add_argument(
        "--replacement-content",
        default="",
        help="替代后的完整记忆；forget_request 必须留空。",
    )
    _add_confirm_argument(resolve_parser)

    compact_apply_parser = subparsers.add_parser(
        "compact-apply",
        help="应用指定作用域的长时记忆压缩计划。",
    )
    compact_apply_parser.add_argument("--scope", required=True, help="记忆作用域 scope_key。")
    _add_confirm_argument(compact_apply_parser)
    return parser.parse_args()


def _run_command(service: MemoryDebugService, args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "overview":
        return asdict(service.get_overview())

    if args.command == "export":
        snapshot = service.export_snapshot(
            include_candidates=not args.without_candidates,
            candidate_status=_normalize_status_filter(args.status),
            candidate_limit=_normalize_limit(args.limit),
            candidate_query=args.query,
            candidate_scope_key=args.scope,
        )
        payload = {"snapshot": asdict(snapshot)}
        if args.output is not None:
            _write_json_file(args.output, payload["snapshot"], overwrite=args.overwrite)
            payload["output_path"] = str(args.output)
        return payload

    if args.command == "restore":
        snapshot_payload = _read_json_file(args.input)
        include_candidates = args.include_candidates or args.replace_candidates
        if args.yes:
            result = service.restore_snapshot(
                snapshot_payload,
                include_candidates=include_candidates,
                replace_candidates=args.replace_candidates,
            )
            return {"result": asdict(result)}
        plan = service.preview_restore_snapshot(
            snapshot_payload,
            include_candidates=include_candidates,
            replace_candidates=args.replace_candidates,
        )
        return {"plan": asdict(plan), "applied": False}

    if args.command == "scopes":
        return {
            "scopes": [
                asdict(summary) for summary in service.list_long_term_scopes()
            ]
        }

    if args.command == "show":
        snapshot = service.get_long_term_scope(args.scope)
        return {"scope": asdict(snapshot)}

    if args.command == "rolling-scopes":
        scopes = service.list_rolling_memory_scopes(args.layer)
        return {"scopes": [asdict(summary) for summary in scopes]}

    if args.command == "rolling-show":
        snapshot = service.get_rolling_memory_scope(
            args.layer,
            args.scope,
            limit=_normalize_limit(args.limit),
        )
        return {"scope": asdict(snapshot)}

    if args.command == "rolling-clear":
        _require_confirm(args)
        result = service.clear_rolling_memory_scope(args.layer, args.scope)
        return {"result": asdict(result)}

    if args.command == "candidates":
        status = None if args.status == "all" else args.status
        limit = None if args.limit <= 0 else args.limit
        candidates = service.list_long_term_candidate_views(
            status=status,
            limit=limit,
            query=args.query,
            scope_key=args.scope,
        )
        return {"candidates": [asdict(candidate) for candidate in candidates]}

    if args.command == "conflicts":
        status = None if args.status == "all" else args.status
        limit = None if args.limit <= 0 else args.limit
        previews = service.preview_candidate_conflicts(status=status, limit=limit)
        return {"conflicts": [asdict(preview) for preview in previews]}

    if args.command == "review-preview":
        status = None if args.status == "all" else args.status
        limit = None if args.limit <= 0 else args.limit
        decisions = service.preview_candidate_review_decisions(
            status=status,
            limit=limit,
        )
        return {"decisions": [asdict(decision) for decision in decisions]}

    if args.command == "compact-preview":
        preview = service.preview_long_term_compaction(args.scope)
        return {"preview": asdict(preview)}

    if args.command == "review-apply":
        _require_confirm(args)
        result = service.apply_candidate_reviews(limit=args.limit)
        return {"result": asdict(result)}

    if args.command == "candidate-status":
        _require_confirm(args)
        status_filter = _normalize_status_filter(args.status_filter)
        limit = _normalize_limit(args.limit)
        if args.candidate_id:
            result = service.set_candidate_status_by_id(
                candidate_id=args.candidate_id,
                new_status=args.status,
                status_filter=None,
                limit=None,
            )
        else:
            result = service.set_candidate_status_by_index(
                index=args.index,
                new_status=args.status,
                status_filter=status_filter,
                limit=limit,
                query=args.query,
                scope_key=args.scope,
            )
        return {"result": asdict(result)}

    if args.command == "candidate-promote":
        _require_confirm(args)
        status_filter = _normalize_status_filter(args.status_filter)
        limit = _normalize_limit(args.limit)
        if args.candidate_id:
            result = service.promote_candidate_by_id(
                candidate_id=args.candidate_id,
                status_filter=None,
                limit=None,
            )
        else:
            result = service.promote_candidate_by_index(
                index=args.index,
                status_filter=status_filter,
                limit=limit,
                query=args.query,
                scope_key=args.scope,
            )
        return {"result": asdict(result)}

    if args.command == "candidate-resolve":
        _require_confirm(args)
        result = service.resolve_candidate_by_id(
            candidate_id=args.candidate_id,
            target_entry_id=args.target_entry_id,
            replacement_content=args.replacement_content,
        )
        return {"result": asdict(result)}

    if args.command == "compact-apply":
        _require_confirm(args)
        result = service.apply_long_term_compaction(args.scope)
        return {"result": asdict(result)}

    raise ValueError(f"未知命令：{args.command}")


def _print_text(payload: dict[str, Any], command: str) -> None:
    if command == "overview":
        _print_overview(payload)
    elif command == "export":
        _print_export_result(payload)
    elif command == "restore":
        _print_restore_result(payload)
    elif command == "scopes":
        _print_scopes(payload["scopes"])
    elif command == "show":
        _print_scope(payload["scope"])
    elif command == "rolling-scopes":
        _print_rolling_scopes(payload["scopes"])
    elif command == "rolling-show":
        _print_rolling_scope(payload["scope"])
    elif command == "rolling-clear":
        _print_rolling_clear_result(payload["result"])
    elif command == "candidates":
        _print_candidates(payload["candidates"])
    elif command == "conflicts":
        _print_conflicts(payload["conflicts"])
    elif command == "review-preview":
        _print_review_decisions(payload["decisions"])
    elif command == "compact-preview":
        _print_compaction_preview(payload["preview"])
    elif command == "review-apply":
        _print_review_apply_result(payload["result"])
    elif command in {"candidate-status", "candidate-promote"}:
        _print_candidate_mutation_result(payload["result"])
    elif command == "candidate-resolve":
        _print_candidate_resolution_result(payload["result"])
    elif command == "compact-apply":
        _print_compaction_apply_result(payload["result"])


def _add_confirm_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--yes",
        action="store_true",
        help="确认执行写入操作；没有该参数时命令会拒绝修改记忆。",
    )


def _require_confirm(args: argparse.Namespace) -> None:
    if not getattr(args, "yes", False):
        raise ValueError("写入操作需要显式添加 --yes")


def _normalize_status_filter(status_filter: str) -> str | None:
    return None if status_filter == "all" else status_filter


def _normalize_limit(limit: int) -> int | None:
    return None if limit <= 0 else limit


def _write_json_file(path: Path, payload: dict[str, Any], *, overwrite: bool) -> None:
    if path.exists() and not overwrite:
        raise ValueError(f"导出文件已存在，请使用 --overwrite 覆盖：{path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _read_json_file(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"维护快照不是有效 JSON：{path}") from error
    if not isinstance(payload, dict):
        raise ValueError(f"维护快照根节点必须是对象：{path}")
    return payload


def _print_overview(payload: dict[str, Any]) -> None:
    scopes = payload["scopes"]
    statuses = payload["candidate_statuses"]
    entry_count = sum(scope["entry_count"] for scope in scopes)
    char_count = sum(scope["char_count"] for scope in scopes)
    print(
        f"长时记忆：{len(scopes)} 个作用域，"
        f"{entry_count} 条，{char_count} 字符"
    )
    if statuses:
        status_text = "，".join(
            f"{status['status']}={status['count']}" for status in statuses
        )
        print(f"候选池：{status_text}")
    else:
        print("候选池：未启用或暂无候选")


def _print_export_result(payload: dict[str, Any]) -> None:
    snapshot = payload["snapshot"]
    output_path = payload.get("output_path", "")
    scope_count = len(snapshot["scopes"])
    candidate_count = len(snapshot["candidates"])
    if output_path:
        print(f"已导出维护快照：{output_path}")
    print(
        f"快照 schema={snapshot['schema_version']}，"
        f"generated_at={snapshot['generated_at']}，"
        f"作用域 {scope_count} 个，候选 {candidate_count} 条"
    )


def _print_restore_result(payload: dict[str, Any]) -> None:
    if "result" in payload:
        result = payload["result"]
        plan = result["plan"]
        print(
            "恢复已写回："
            f"作用域 {result['restored_scope_count']} 个，"
            f"长时记忆 {result['restored_memory_entry_count']} 条，"
            f"候选 {result['restored_candidate_count']} 条，"
            f"候选模式 {plan['candidate_mode']}"
        )
        return

    plan = payload["plan"]
    print(
        "恢复预览："
        f"schema={plan['schema_version']}，"
        f"source_generated_at={plan['source_generated_at']}，"
        f"作用域 {plan['scope_count']} 个，"
        f"长时记忆 {plan['memory_entry_count']} 条，"
        f"候选 {plan['candidate_count']} 条，"
        f"候选模式 {plan['candidate_mode']}"
    )
    if plan["target_scope_keys"]:
        print("将替换作用域：" + "，".join(plan["target_scope_keys"]))
    print("未写入；如确认恢复，请重新运行并添加 --yes。")


def _print_scopes(scopes: list[dict[str, Any]]) -> None:
    if not scopes:
        print("没有找到长时记忆作用域。")
        return
    for scope in scopes:
        categories = "，".join(scope["categories"]) or "无分类"
        print(
            f"{scope['scope_key']}："
            f"{scope['entry_count']} 条，"
            f"{scope['char_count']} 字符，"
            f"分类：{categories}"
        )


def _print_scope(scope: dict[str, Any]) -> None:
    print(
        f"作用域 {scope['scope_key']}："
        f"{len(scope['entries'])} 条，"
        f"{scope['char_count']} 字符"
    )
    for index, entry in enumerate(scope["entries"], start=1):
        _print_entry(index, entry)


def _print_rolling_scopes(scopes: list[dict[str, Any]]) -> None:
    if not scopes:
        print("没有找到该层滚动记忆作用域。")
        return
    for scope in scopes:
        latest_timestamp = scope.get("latest_timestamp") or "无时间"
        print(
            f"{scope['scope_key']}："
            f"{scope['record_count']} 条，"
            f"{scope['char_count']} 字符，"
            f"最近时间：{latest_timestamp}"
        )


def _print_rolling_scope(scope: dict[str, Any]) -> None:
    print(
        f"{scope['layer']} 作用域 {scope['scope_key']}："
        f"显示 {len(scope['records'])}/{scope['total_count']} 条，"
        f"{scope['char_count']} 字符"
    )
    for index, record in enumerate(scope["records"], start=1):
        timestamp = record.get("timestamp") or "无时间"
        role = record.get("role") or "unknown"
        name = record.get("display_name") or record.get("user_ref") or "unknown"
        message_id = record.get("message_id") or ""
        print(f"{index}. [{timestamp}] {role} {name} msg={message_id}")
        print(f"   {record.get('content', '')}")


def _print_rolling_clear_result(result: dict[str, Any]) -> None:
    print(
        f"滚动记忆已清空：layer={result['layer']}，"
        f"scope={result['scope_key']}，"
        f"删除 {result['removed_count']} 条，保留 {result['kept_count']} 条"
    )


def _print_candidates(candidates: list[dict[str, Any]]) -> None:
    if not candidates:
        print("没有找到符合条件的长时记忆候选。")
        return
    for view in candidates:
        candidate = view["candidate"]
        tags = "，".join(candidate["tags"]) or "无标签"
        print(
            f"{view['index']}. id={view['candidate_id']} "
            f"[{candidate['status']}] {candidate['scope_key']} "
            f"action={candidate.get('action', 'add')} {candidate['category']} "
            f"importance={candidate['importance']} "
            f"confidence={candidate.get('confidence', 1.0)} "
            f"polarity={candidate.get('polarity', 'neutral')} "
            f"tags={tags}"
        )
        print(f"   {candidate['content']}")
        if candidate["source_key"]:
            print(f"   来源：{candidate['source_type']} {candidate['source_key']}")


def _print_conflicts(conflicts: list[dict[str, Any]]) -> None:
    if not conflicts:
        print("没有找到需要人工确认的长时记忆冲突。")
        return
    for index, preview in enumerate(conflicts, start=1):
        candidate = preview["candidate"]
        print(f"{index}. 候选：[{candidate['scope_key']}] {candidate['content']}")
        for conflict in preview["conflicts"]:
            words = "，".join(conflict["matched_words"]) or "无"
            print(
                f"   冲突：{conflict['reason']}，"
                f"命中词：{words}，"
                f"旧记忆：{conflict['existing_content']}"
            )


def _print_review_decisions(decisions: list[dict[str, Any]]) -> None:
    if not decisions:
        print("没有找到符合条件的长时记忆候选。")
        return
    for index, decision in enumerate(decisions, start=1):
        candidate = decision["candidate"]
        print(
            f"{index}. [{decision['status']}] "
            f"action={decision['suggested_action']} "
            f"reason={decision['reason']}"
        )
        print(f"   候选：[{candidate['scope_key']}] {candidate['content']}")
        for conflict in decision["conflicts"]:
            words = "，".join(conflict["matched_words"]) or "无"
            print(
                f"   冲突旧记忆：{conflict['existing_content']} "
                f"(reason={conflict['reason']}，命中词={words})"
            )


def _print_compaction_preview(preview: dict[str, Any]) -> None:
    print(
        f"作用域 {preview['scope_key']} 压缩预览："
        f"changed={preview['changed']}，"
        f"{preview['original_count']} -> {preview['compacted_count']} 条，"
        f"{preview['original_chars']} -> {preview['compacted_chars']} 字符，"
        f"去重 {preview['removed_duplicate_count']} 条，"
        f"摘要 {preview['summarized_entry_count']} 条"
    )
    for index, entry in enumerate(preview["compacted_entries"], start=1):
        _print_entry(index, entry)


def _print_review_apply_result(result: dict[str, Any]) -> None:
    print(
        "候选审核完成："
        f"扫描 {result['scanned_count']} 条，"
        f"接收 {result['accepted_count']} 条，"
        f"重复 {result['duplicate_count']} 条，"
        f"拒绝 {result['rejected_count']} 条，"
        f"需人工确认 {result['needs_review_count']} 条"
    )


def _print_candidate_mutation_result(result: dict[str, Any]) -> None:
    candidate = result["candidate"]
    print(
        f"候选状态更新：updated={result['updated']}，"
        f"promoted={result['promoted']}，"
        f"{result['old_status']} -> {result['new_status']}"
    )
    print(f"候选：[{candidate['scope_key']}] {candidate['content']}")


def _print_candidate_resolution_result(result: dict[str, Any]) -> None:
    print(
        f"记忆变更：applied={result['applied']}，action={result['action']}，"
        f"target={result['target_entry_id']}"
    )
    print(f"变更前：{result['before_content']}")
    print(f"变更后：{result['after_content'] or '(已遗忘)'}")


def _print_compaction_apply_result(result: dict[str, Any]) -> None:
    print(f"压缩写回：applied={result['applied']}")
    _print_compaction_preview(result["preview"])


def _print_entry(index: int, entry: dict[str, Any]) -> None:
    tags = "，".join(entry["tags"]) or "无标签"
    print(
        f"{index}. [{entry['category'] or '未分类'}] "
        f"visibility={entry['visibility']} "
        f"importance={entry['importance']} "
        f"confidence={entry.get('confidence', 1.0)} "
        f"polarity={entry.get('polarity', 'neutral')} "
        f"tags={tags}"
    )
    print(f"   {entry['content']}")


if __name__ == "__main__":
    raise SystemExit(main())
