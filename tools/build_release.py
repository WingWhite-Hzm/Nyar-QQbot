"""从明确的 Git 提交生成源码发布包；不读取工作区中的配置和运行数据。"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import stat
import subprocess
import zipfile
from pathlib import Path, PurePosixPath


class ReleaseError(ValueError):
    pass


def _git(root: Path, *args: str) -> bytes:
    result = subprocess.run(
        ["git", "-c", f"safe.directory={root.as_posix()}", "-C", str(root), *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if result.returncode:
        raise ReleaseError("Git 操作失败，请确认提交存在且目录可访问")
    return result.stdout


def _check_path(name: str) -> None:
    path = PurePosixPath(name)
    parts = tuple(part.lower() for part in path.parts)
    if not parts or path.is_absolute() or ".." in parts or "\\" in name or ":" in name:
        raise ReleaseError(f"非法发布路径: {name}")
    # 此工具属于轻量分支，不能将旧完整提交误标为轻量发行版。
    # 历史 docs/dsh 文档不参与运行，允许保留；外部模型启动器也继续保留。
    retired_roots = {("nyar_bot", "ai"), ("services", "dsh_gateway")}
    retired_files = {
        "requirements-dsh.txt", "requirements-rag.txt",
        "nyar_bot/commands/ai.py", "nyar_bot/commands/rag.py",
        "tools/run_with_local_llama.py",
    }
    if (parts[:2] in retired_roots or path.as_posix().lower() in retired_files
            or parts[0] == "tools" and "dsh" in path.stem.lower()):
        raise ReleaseError(f"轻量发布包包含已退役 AI/DSH 组件，请选择完成解耦后的提交: {name}")
    runtime_dirs = {".git", ".venv", ".venv-dsh", ".venv313", "venv", "env", ".codex-tmp", "__pycache__", "logs", "models", "llama.cpp", "chat"}
    private_files = {"account.json", "config.json", "reply_templates.json", "help_topics.json", ".env"}
    if (any(part in runtime_dirs for part in parts) or parts[-1] in private_files
            or parts[0] == "data" and name != "data/.gitkeep"
            or parts[0] == "asset" and parts[-1] != ".gitkeep"
            or path.suffix.lower() in {".sqlite", ".sqlite3", ".db", ".pem", ".key", ".gguf", ".pyc", ".log"}):
        raise ReleaseError(f"发布包包含运行数据或私有文件: {name}")


def build_release(root: Path, revision: str, version: str, output: Path) -> dict:
    if not re.fullmatch(r"v\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)\.\d+)?", version):
        raise ReleaseError("版本格式应为 v2.1.0 或 v2.1.0-rc.1")
    root = root.resolve()
    commit = _git(root, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode("ascii").strip()
    source = _git(root, "archive", "--format=zip", commit)
    files = {}
    with zipfile.ZipFile(io.BytesIO(source)) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            _check_path(info.filename)
            if stat.S_ISLNK(info.external_attr >> 16):
                raise ReleaseError(f"发布包不允许符号链接: {info.filename}")
            files[info.filename] = archive.read(info)
    if not {"main.py", "requirements.txt", "config.example.json", "account.example.json"} <= files.keys():
        raise ReleaseError("发布包缺少必要入口或示例配置")
    if "RELEASE-MANIFEST.json" in files:
        raise ReleaseError("源码不能占用生成清单名称")
    manifest = {"format": 1, "version": version, "commit": commit,
                "files": {name: hashlib.sha256(body).hexdigest() for name, body in sorted(files.items())}}
    files["RELEASE-MANIFEST.json"] = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    # 固定顺序和时间，使相同提交与版本在同一工具链上得到相同归档。
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, body in sorted(files.items()):
            info = zipfile.ZipInfo(f"Nyar-QQbot-{version}/{name}", date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, body)
    content = buffer.getvalue()
    output.mkdir(parents=True, exist_ok=True)
    target = output / f"Nyar-QQbot-{version}.zip"
    checksum = target.with_suffix(".zip.sha256")
    if target.exists() or checksum.exists():
        raise ReleaseError("目标发布物已存在，请使用新的输出目录，禁止覆盖")
    digest = hashlib.sha256(content).hexdigest()
    with target.open("xb") as stream:
        stream.write(content)
    with checksum.open("x", encoding="ascii") as stream:
        stream.write(f"{digest}  {target.name}\n")
    return {"version": version, "commit": commit, "file_count": len(manifest["files"]),
            "sha256": digest, "archive": str(target.resolve())}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", required=True, help="明确的提交或标签；不包含未提交文件")
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, default=Path(".codex-tmp/releases"))
    args = parser.parse_args(argv)
    try:
        report = build_release(Path(__file__).resolve().parents[1], args.ref, args.version, args.output)
    except (OSError, ReleaseError, zipfile.BadZipFile) as error:
        print(f"Release build failed: {error}")
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
