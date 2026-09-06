import argparse
import importlib.metadata
import json
import math
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any


SUPPORTED_PYTHON = (3, 13)
DEFAULT_MODEL = "BAAI/bge-small-zh-v1.5"
DEFAULT_CACHE_DIRECTORY = "data/ai_retrieval/model_cache"
EXPECTED_PACKAGES = {
    "fastembed": "0.8.0",
    "sqlite-vec": "0.1.9",
    "pypdf": "6.17.0",
}


def main() -> int:
    args = parse_args()
    try:
        result = run_compatibility_check(
            cache_directory=args.cache_directory,
            model_name=args.model,
            skip_model=args.skip_model,
        )
    except Exception as error:
        if args.format == "json":
            print(
                json.dumps(
                    {"ok": False, "error": str(error)},
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(f"RAG 兼容性门禁失败：{error}")
        return 1

    if args.format == "json":
        print(json.dumps({"ok": True, **result}, ensure_ascii=False, indent=2))
    else:
        print("RAG 兼容性门禁通过")
        print(f"- Python：{result['python']}")
        print(f"- 依赖：{', '.join(result['packages'])}")
        print(
            "- sqlite-vec："
            f"SQLite {result['sqlite_version']} / vec {result['sqlite_vec_version']}，"
            "作用域过滤、删除、重开连接均正常"
        )
        if result["embedding"] is None:
            print("- FastEmbed：仅检查安装，已跳过模型下载与推理")
        else:
            embedding = result["embedding"]
            print(
                f"- FastEmbed：{embedding['model']}，"
                f"维度 {embedding['dimension']}，CPU 推理及离线缓存重载正常"
            )
            print(f"- 模型缓存：{embedding['cache_directory']}")
        print(f"- pypdf：{result['pypdf_version']}，导入正常")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="验证 P0 锁定的 Python、sqlite-vec、FastEmbed 与 pypdf 兼容性。"
    )
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--cache-directory", default=DEFAULT_CACHE_DIRECTORY)
    parser.add_argument(
        "--skip-model",
        action="store_true",
        help="只检查依赖导入，不下载或加载 Embedding 模型。",
    )
    parser.add_argument("--format", choices=("text", "json"), default="text")
    return parser.parse_args()


def run_compatibility_check(
    *,
    cache_directory: str | Path,
    model_name: str,
    skip_model: bool = False,
) -> dict[str, Any]:
    _check_python_version()
    packages = _check_locked_packages()
    sqlite_result = _check_sqlite_vec()
    pypdf_version = _check_pypdf()
    embedding_result = None
    if not skip_model:
        embedding_result = _check_fastembed_model(cache_directory, model_name)
    return {
        "python": sys.version.split()[0],
        "packages": packages,
        **sqlite_result,
        "embedding": embedding_result,
        "pypdf_version": pypdf_version,
    }


def _check_python_version() -> None:
    current = sys.version_info[:2]
    if current != SUPPORTED_PYTHON:
        raise RuntimeError(
            "当前 P0 基线仅验证 CPython "
            f"{SUPPORTED_PYTHON[0]}.{SUPPORTED_PYTHON[1]}，"
            f"当前为 {current[0]}.{current[1]}"
        )


def _check_locked_packages() -> list[str]:
    installed: list[str] = []
    for package_name, expected_version in EXPECTED_PACKAGES.items():
        try:
            actual_version = importlib.metadata.version(package_name)
        except importlib.metadata.PackageNotFoundError as error:
            raise RuntimeError(
                f"缺少 {package_name}；请先安装 requirements-rag.txt"
            ) from error
        if actual_version != expected_version:
            raise RuntimeError(
                f"{package_name} 版本不匹配："
                f"expected={expected_version} actual={actual_version}"
            )
        installed.append(f"{package_name}=={actual_version}")
    return installed


def _check_sqlite_vec() -> dict[str, str]:
    import sqlite_vec

    with tempfile.TemporaryDirectory(prefix="nyar_rag_probe_") as directory:
        database_path = Path(directory) / "probe.sqlite3"
        connection = _open_vector_database(database_path, sqlite_vec)
        try:
            sqlite_version, vec_version = connection.execute(
                "SELECT sqlite_version(), vec_version()"
            ).fetchone()
            connection.execute(
                """
                CREATE VIRTUAL TABLE vec_probe USING vec0(
                    embedding float[2] distance_metric=cosine,
                    scope_key text
                )
                """
            )
            connection.executemany(
                "INSERT INTO vec_probe(rowid, embedding, scope_key) VALUES (?, ?, ?)",
                [
                    (1, json.dumps([1.0, 0.0]), "scope-a"),
                    (2, json.dumps([0.9, 0.1]), "scope-b"),
                    (3, json.dumps([0.8, 0.2]), "scope-a"),
                ],
            )
            rows = connection.execute(
                """
                SELECT rowid
                FROM vec_probe
                WHERE embedding MATCH ? AND k = 2 AND scope_key = ?
                ORDER BY distance
                """,
                (json.dumps([1.0, 0.0]), "scope-a"),
            ).fetchall()
            if rows != [(1,), (3,)]:
                raise RuntimeError(f"sqlite-vec 作用域过滤结果异常：{rows}")
            connection.execute("DELETE FROM vec_probe WHERE rowid = 1")
            connection.commit()
        finally:
            connection.close()

        reopened = _open_vector_database(database_path, sqlite_vec)
        try:
            rows = reopened.execute(
                """
                SELECT rowid
                FROM vec_probe
                WHERE embedding MATCH ? AND k = 2 AND scope_key = ?
                ORDER BY distance
                """,
                (json.dumps([1.0, 0.0]), "scope-a"),
            ).fetchall()
            if rows != [(3,)]:
                raise RuntimeError(f"sqlite-vec 删除或重开连接结果异常：{rows}")
        finally:
            reopened.close()

    return {
        "sqlite_version": str(sqlite_version),
        "sqlite_vec_version": str(vec_version),
    }


def _open_vector_database(database_path: Path, sqlite_vec) -> sqlite3.Connection:
    connection = sqlite3.connect(database_path)
    connection.enable_load_extension(True)
    try:
        sqlite_vec.load(connection)
    finally:
        connection.enable_load_extension(False)
    return connection


def _check_fastembed_model(
    cache_directory: str | Path,
    model_name: str,
) -> dict[str, Any]:
    from fastembed import TextEmbedding

    cache_path = Path(cache_directory).resolve()
    cache_path.mkdir(parents=True, exist_ok=True)
    model = TextEmbedding(
        model_name=model_name,
        cache_dir=str(cache_path),
        threads=2,
        providers=["CPUExecutionProvider"],
    )
    vectors = list(model.embed(["奈亚子是跑团骰娘。", "今天适合进行调查。"]))
    if len(vectors) != 2 or not vectors[0].shape:
        raise RuntimeError("FastEmbed 没有返回预期向量")
    dimension = int(vectors[0].shape[0])
    if dimension != 512:
        raise RuntimeError(f"Embedding 维度不匹配：expected=512 actual={dimension}")
    if any(not math.isfinite(float(value)) for vector in vectors for value in vector):
        raise RuntimeError("FastEmbed 返回了非有限数值")

    # 第二次强制只读本地缓存，避免部署后因网络不可用才暴露模型文件缺失。
    offline_model = TextEmbedding(
        model_name=model_name,
        cache_dir=str(cache_path),
        threads=2,
        providers=["CPUExecutionProvider"],
        local_files_only=True,
    )
    offline_vectors = list(offline_model.embed(["离线缓存验证。"]))
    if len(offline_vectors) != 1 or int(offline_vectors[0].shape[0]) != dimension:
        raise RuntimeError("FastEmbed 离线缓存重载结果异常")
    return {
        "model": model_name,
        "dimension": dimension,
        "cache_directory": str(cache_path),
    }


def _check_pypdf() -> str:
    import pypdf

    return str(pypdf.__version__)


if __name__ == "__main__":
    raise SystemExit(main())
