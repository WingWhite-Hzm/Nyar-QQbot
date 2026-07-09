#!/usr/bin/env python3
"""Upload every file in a local directory to a path in another GitHub repo.

This script is intentionally standalone and only uses the Python standard
library. It creates one commit in the target repository using GitHub's Git Data
API, so it does not need to clone the target repository or touch this project's
git state.

Example:
    python tools/upload_directory_to_github.py ./dist \
        --repo octocat/example-repo \
        --branch main \
        --target-path assets/bot \
        --message "Upload bot assets"

Authentication:
    Set GITHUB_TOKEN or GH_TOKEN, or pass --token. The token needs contents
    write permission for the target repository.
"""

from __future__ import annotations

import argparse
import base64
import fnmatch
import json
import os
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any


DEFAULT_API_URL = "https://api.github.com"


class GitHubApiError(RuntimeError):
    """Raised when GitHub returns an API error."""


@dataclass(frozen=True)
class UploadItem:
    relative_path: str
    source_path: Path
    mode: str
    data: bytes


class GitHubClient:
    def __init__(self, api_url: str, token: str, timeout: float = 60.0) -> None:
        self.api_url = api_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def get_ref(self, owner: str, repo: str, branch: str) -> dict[str, Any]:
        endpoint = self._repo_endpoint(owner, repo, f"/git/ref/heads/{quote_path(branch)}")
        return self.request("GET", endpoint)

    def get_commit(self, owner: str, repo: str, sha: str) -> dict[str, Any]:
        endpoint = self._repo_endpoint(owner, repo, f"/git/commits/{quote_path(sha)}")
        return self.request("GET", endpoint)

    def get_tree(self, owner: str, repo: str, sha: str, recursive: bool = False) -> dict[str, Any]:
        suffix = "?recursive=1" if recursive else ""
        endpoint = self._repo_endpoint(owner, repo, f"/git/trees/{quote_path(sha)}{suffix}")
        return self.request("GET", endpoint)

    def create_blob(self, owner: str, repo: str, data: bytes) -> str:
        endpoint = self._repo_endpoint(owner, repo, "/git/blobs")
        payload = {
            "content": base64.b64encode(data).decode("ascii"),
            "encoding": "base64",
        }
        result = self.request("POST", endpoint, payload)
        return str(result["sha"])

    def create_tree(
        self,
        owner: str,
        repo: str,
        base_tree_sha: str,
        entries: list[dict[str, Any]],
    ) -> dict[str, Any]:
        endpoint = self._repo_endpoint(owner, repo, "/git/trees")
        return self.request(
            "POST",
            endpoint,
            {"base_tree": base_tree_sha, "tree": entries},
        )

    def create_commit(
        self,
        owner: str,
        repo: str,
        message: str,
        tree_sha: str,
        parent_sha: str,
    ) -> dict[str, Any]:
        endpoint = self._repo_endpoint(owner, repo, "/git/commits")
        return self.request(
            "POST",
            endpoint,
            {"message": message, "tree": tree_sha, "parents": [parent_sha]},
        )

    def update_ref(self, owner: str, repo: str, branch: str, commit_sha: str) -> dict[str, Any]:
        endpoint = self._repo_endpoint(owner, repo, f"/git/refs/heads/{quote_path(branch)}")
        return self.request("PATCH", endpoint, {"sha": commit_sha, "force": False})

    def request(
        self,
        method: str,
        endpoint: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.api_url}{endpoint}"
        data = None
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "User-Agent": "nyar-qqbot-upload-directory-tool",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            raw_error = error.read().decode("utf-8", errors="replace")
            raise GitHubApiError(
                f"{method} {endpoint} failed with HTTP {error.code}: "
                f"{extract_github_error(raw_error)}"
            ) from error
        except urllib.error.URLError as error:
            raise GitHubApiError(f"{method} {endpoint} failed: {error.reason}") from error

        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError as error:
            raise GitHubApiError(f"{method} {endpoint} returned invalid JSON") from error

    @staticmethod
    def _repo_endpoint(owner: str, repo: str, suffix: str) -> str:
        return f"/repos/{quote_path(owner)}/{quote_path(repo)}{suffix}"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Upload a local directory into a path in a GitHub repository.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python tools/upload_directory_to_github.py ./dist "
            "--repo octocat/example --branch main --target-path releases/latest\n"
            "  python tools/upload_directory_to_github.py ./assets "
            "--repo https://github.com/octocat/example.git "
            "--target-path public/assets --prune\n"
        ),
    )
    parser.add_argument("source_dir", type=Path, help="Local directory to upload.")
    parser.add_argument(
        "--repo",
        required=True,
        help="Target repository as owner/name or a GitHub URL.",
    )
    parser.add_argument("--branch", default="main", help="Target branch. Default: main.")
    parser.add_argument(
        "--target-path",
        required=True,
        help="Directory path inside the target repo. Use . or / for repo root.",
    )
    parser.add_argument(
        "--message",
        help="Commit message. Default: generated from source and target paths.",
    )
    parser.add_argument(
        "--token",
        help="GitHub token. Defaults to GITHUB_TOKEN or GH_TOKEN.",
    )
    parser.add_argument(
        "--api-url",
        default=DEFAULT_API_URL,
        help=f"GitHub API URL. Default: {DEFAULT_API_URL}",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="fnmatch pattern, relative to source_dir, to skip. Repeatable.",
    )
    parser.add_argument(
        "--prune",
        action="store_true",
        help="Delete remote files under target-path that are not present locally.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be uploaded without calling GitHub.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])

    try:
        owner, repo = parse_repo(args.repo)
        target_path = normalize_target_path(args.target_path)
        source_dir = args.source_dir.resolve()
        items = collect_upload_items(source_dir, args.exclude)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    if not items and not args.prune:
        print(f"error: no uploadable files found in {source_dir}", file=sys.stderr)
        return 2

    print_plan(owner, repo, args.branch, source_dir, target_path, items, args.prune)
    if args.dry_run:
        return 0

    token = args.token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        print("error: provide --token or set GITHUB_TOKEN/GH_TOKEN", file=sys.stderr)
        return 2

    try:
        upload_directory(
            client=GitHubClient(args.api_url, token),
            owner=owner,
            repo=repo,
            branch=args.branch,
            source_dir=source_dir,
            target_path=target_path,
            items=items,
            message=args.message or default_commit_message(source_dir, target_path, len(items)),
            prune=args.prune,
        )
    except GitHubApiError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    return 0


def upload_directory(
    client: GitHubClient,
    owner: str,
    repo: str,
    branch: str,
    source_dir: Path,
    target_path: str,
    items: list[UploadItem],
    message: str,
    prune: bool,
) -> None:
    ref = client.get_ref(owner, repo, branch)
    head_sha = str(ref["object"]["sha"])
    head_commit = client.get_commit(owner, repo, head_sha)
    base_tree_sha = str(head_commit["tree"]["sha"])

    tree_entries: list[dict[str, Any]] = []
    local_remote_paths: set[str] = set()

    for index, item in enumerate(items, start=1):
        blob_sha = client.create_blob(owner, repo, item.data)
        remote_path = join_github_path(target_path, item.relative_path)
        local_remote_paths.add(remote_path)
        tree_entries.append(
            {
                "path": remote_path,
                "mode": item.mode,
                "type": "blob",
                "sha": blob_sha,
            }
        )
        print(f"prepared {index}/{len(items)}: {item.relative_path}")

    if prune:
        tree_entries.extend(
            build_prune_entries(
                client=client,
                owner=owner,
                repo=repo,
                base_tree_sha=base_tree_sha,
                target_path=target_path,
                local_remote_paths=local_remote_paths,
            )
        )

    if not tree_entries:
        print("nothing to upload")
        return

    new_tree = client.create_tree(owner, repo, base_tree_sha, tree_entries)
    new_tree_sha = str(new_tree["sha"])
    if new_tree_sha == base_tree_sha:
        print("remote tree already matches local files; no commit created")
        return

    new_commit = client.create_commit(owner, repo, message, new_tree_sha, head_sha)
    new_commit_sha = str(new_commit["sha"])
    client.update_ref(owner, repo, branch, new_commit_sha)

    target_display = target_path or "/"
    print(
        f"uploaded {len(items)} file(s) from {source_dir} "
        f"to {owner}/{repo}:{target_display} on {branch}"
    )
    print(f"commit: {new_commit_sha}")


def build_prune_entries(
    client: GitHubClient,
    owner: str,
    repo: str,
    base_tree_sha: str,
    target_path: str,
    local_remote_paths: set[str],
) -> list[dict[str, Any]]:
    remote_tree = client.get_tree(owner, repo, base_tree_sha, recursive=True)
    if remote_tree.get("truncated"):
        raise GitHubApiError(
            "remote tree is too large for safe pruning; rerun without --prune"
        )

    entries: list[dict[str, Any]] = []
    prefix = f"{target_path}/" if target_path else ""

    for remote_entry in remote_tree.get("tree", []):
        if remote_entry.get("type") != "blob":
            continue
        remote_path = str(remote_entry.get("path", ""))
        if target_path and remote_path != target_path and not remote_path.startswith(prefix):
            continue
        if remote_path in local_remote_paths:
            continue
        entries.append(
            {
                "path": remote_path,
                "mode": remote_entry.get("mode", "100644"),
                "type": "blob",
                "sha": None,
            }
        )

    if entries:
        print(f"prune will delete {len(entries)} remote file(s)")
    return entries


def collect_upload_items(source_dir: Path, exclude_patterns: list[str]) -> list[UploadItem]:
    if not source_dir.exists():
        raise ValueError(f"source directory does not exist: {source_dir}")
    if not source_dir.is_dir():
        raise ValueError(f"source path is not a directory: {source_dir}")

    items: list[UploadItem] = []
    for path in sorted(source_dir.rglob("*"), key=lambda item: item.as_posix()):
        if path.is_dir() and not path.is_symlink():
            continue
        if not path.is_file() and not path.is_symlink():
            continue

        relative_path = path.relative_to(source_dir).as_posix()
        if should_exclude(relative_path, path.name, exclude_patterns):
            continue

        mode, data = read_git_blob_data(path)
        items.append(
            UploadItem(
                relative_path=relative_path,
                source_path=path,
                mode=mode,
                data=data,
            )
        )
    return items


def read_git_blob_data(path: Path) -> tuple[str, bytes]:
    if path.is_symlink():
        return "120000", os.readlink(path).encode("utf-8")

    mode = "100755" if is_executable(path) else "100644"
    return mode, path.read_bytes()


def is_executable(path: Path) -> bool:
    if os.name == "nt":
        return False
    return bool(path.stat().st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))


def should_exclude(relative_path: str, name: str, patterns: list[str]) -> bool:
    return any(
        fnmatch.fnmatch(relative_path, pattern) or fnmatch.fnmatch(name, pattern)
        for pattern in patterns
    )


def parse_repo(repo_spec: str) -> tuple[str, str]:
    repo_spec = repo_spec.strip()
    if not repo_spec:
        raise ValueError("--repo cannot be empty")

    if "://" in repo_spec:
        parsed = urllib.parse.urlparse(repo_spec)
        if parsed.netloc.lower() != "github.com":
            raise ValueError("only github.com repository URLs are supported by --repo")
        parts = [part for part in parsed.path.strip("/").split("/") if part]
        if len(parts) < 2:
            raise ValueError("GitHub URL must include owner and repository")
        owner, repo = parts[0], parts[1]
    else:
        parts = repo_spec.split("/")
        if len(parts) != 2:
            raise ValueError("--repo must be owner/name or a GitHub URL")
        owner, repo = parts

    if repo.endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        raise ValueError("--repo must include both owner and repository")
    return owner, repo


def normalize_target_path(path: str) -> str:
    normalized = path.replace("\\", "/").strip()
    if normalized in {"", ".", "/"}:
        return ""

    parts = [part for part in normalized.strip("/").split("/") if part and part != "."]
    if any(part == ".." for part in parts):
        raise ValueError("--target-path cannot contain '..'")
    return "/".join(parts)


def join_github_path(prefix: str, relative_path: str) -> str:
    return f"{prefix}/{relative_path}" if prefix else relative_path


def quote_path(value: str) -> str:
    return urllib.parse.quote(value, safe="/")


def extract_github_error(raw_error: str) -> str:
    try:
        payload = json.loads(raw_error)
    except json.JSONDecodeError:
        return raw_error.strip() or "unknown error"

    message = str(payload.get("message", "unknown error"))
    details = payload.get("errors")
    if details:
        return f"{message}; details: {details}"
    return message


def default_commit_message(source_dir: Path, target_path: str, file_count: int) -> str:
    target_display = target_path or "/"
    return f"Upload {file_count} file(s) from {source_dir.name} to {target_display}"


def print_plan(
    owner: str,
    repo: str,
    branch: str,
    source_dir: Path,
    target_path: str,
    items: list[UploadItem],
    prune: bool,
) -> None:
    target_display = target_path or "/"
    print(f"source: {source_dir}")
    print(f"target: {owner}/{repo}:{target_display} ({branch})")
    print(f"files: {len(items)}")
    print(f"prune: {'yes' if prune else 'no'}")


if __name__ == "__main__":
    raise SystemExit(main())
