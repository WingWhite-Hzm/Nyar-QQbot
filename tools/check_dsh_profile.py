import argparse
import importlib.metadata
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


EXPECTED_VERSION = "0.2.1rc2"
REQUIRED_ACTIVE_ROWS = {
    "llm-pi-ai",
    "session-persistence-jsonl",
    "system-prompt",
    "agent-loop",
    "sdk-app-startup",
    "sdk-jsonrpc-server",
}
FORBIDDEN_ACTIVE_ROWS = {
    "session-log-deepseek",
    "deepseek-llm-api-extensions",
    "llm-deepseek",
    "plugin-package-inventory-deepseek",
    "plugin-manager",
    "tool-plugin-manager",
    "tool-working-directory",
    "remote-access",
    "timer",
    "deepseek-account",
    "llm-deepseek-account",
    "skill-office",
    "workspace-dependencies",
    "session-telemetry-otel",
    "user-questions",
    "attachment-local",
    "session-query-sqlite",
    "agent-instructions",
    "skill",
    "skill-filesystem",
    "tool-skill",
    "commands",
    "command-feedback",
    "goal",
    "goal-round-driver",
    "command-goal",
    "plan-mode",
    "command-compact",
    "subagent",
    "subagent-spawn-in-process",
    "subagent-fork-in-process",
    "tool-subagent-control",
    "tool-subagent-list-agents",
    "tool-subagent",
    "tool-subagent-fork",
    "tool-workflow",
    "tool-bash",
    "tool-pwsh",
    "tool-jobs",
    "tool-fs",
    "tool-fs-search",
    "tool-todo",
    "tool-goal",
    "web-search-deepseek",
    "web-fetch-http",
    "tool-web",
}
ALLOWED_INTERNAL_TOOL_ROWS = {"tool-result-pruner"}
# Removed upstream in 0.2.1rc2; if reintroduced they must still stay disabled.
RETIRED_FORBIDDEN_ROWS = {"workflow-worker-thread", "tool-ralph"}


def parse_rows(config_text: str) -> dict[str, str]:
    rows: dict[str, str] = {}
    current_id: str | None = None
    current_lines: list[str] = []
    for line in config_text.splitlines():
        match = re.match(r"^- id: ([A-Za-z0-9_-]+)\s*$", line)
        if match:
            if current_id is not None:
                rows[current_id] = "\n".join(current_lines)
            current_id = match.group(1)
            current_lines = [line]
        elif current_id is not None:
            current_lines.append(line)
    if current_id is not None:
        rows[current_id] = "\n".join(current_lines)
    return rows


def disabled(row: str) -> bool:
    return bool(re.search(r"^\s+disabled:\s+true\s*$", row, re.MULTILINE))


def validate_expanded_profile(config_text: str) -> None:
    rows = parse_rows(config_text)
    missing = sorted(REQUIRED_ACTIVE_ROWS - rows.keys())
    if missing:
        raise RuntimeError(f"missing required DSH rows: {', '.join(missing)}")

    disabled_required = sorted(row_id for row_id in REQUIRED_ACTIVE_ROWS if disabled(rows[row_id]))
    if disabled_required:
        raise RuntimeError(f"required DSH rows are disabled: {', '.join(disabled_required)}")

    unsafe = sorted(
        row_id
        for row_id in FORBIDDEN_ACTIVE_ROWS
        if row_id not in rows or not disabled(rows[row_id])
    )
    if unsafe:
        raise RuntimeError(f"unsafe DSH rows remain active or are missing: {', '.join(unsafe)}")

    active_retired = sorted(
        row_id for row_id in RETIRED_FORBIDDEN_ROWS
        if row_id in rows and not disabled(rows[row_id])
    )
    if active_retired:
        raise RuntimeError(f"retired DSH rows remain active: {', '.join(active_retired)}")

    active_tool_rows = sorted(
        row_id
        for row_id, row in rows.items()
        if row_id.startswith("tool-")
        and row_id not in ALLOWED_INTERNAL_TOOL_ROWS
        and not disabled(row)
    )
    if active_tool_rows:
        raise RuntimeError(f"model tools remain active: {', '.join(active_tool_rows)}")

    system_prompt = rows["system-prompt"]
    if "personaSuffix: ''" not in system_prompt:
        raise RuntimeError("system-prompt must remove the coding workspace suffix")
    if "DSH_SYSTEM_PROMPT" not in system_prompt:
        raise RuntimeError("system-prompt must support DSH_SYSTEM_PROMPT")

    sandbox_policy = rows.get("sandbox-policy", "")
    if not re.search(r"^\s+mode:\s+read-only\s*$", sandbox_policy, re.MULTILINE):
        raise RuntimeError("sandbox-policy must remain read-only")


def installed_version(distribution: str) -> str:
    try:
        return importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError as error:
        raise RuntimeError(f"missing required distribution: {distribution}") from error


def resolve_dsh_command() -> str:
    executable = "dsh.exe" if os.name == "nt" else "dsh"
    sibling = Path(sys.executable).with_name(executable)
    if sibling.is_file():
        return str(sibling)
    resolved = shutil.which("dsh")
    if resolved:
        return resolved
    raise RuntimeError("cannot find dsh executable in the active Python environment")


def main(argv: list[str] | None = None) -> int:
    project_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Validate the pinned DSH runtime and safe chat overlay.")
    parser.add_argument(
        "--dsh-bin",
        type=Path,
        default=os.environ.get("NYAR_DSH_BIN") or None,
        help="Optional official dsh CLI (including the desktop installation's dsh.cmd).",
    )
    parser.add_argument(
        "--dsh-home",
        type=Path,
        default=project_root / "data" / "dsh_sdk_home",
        help="Existing isolated DSH home used to expand the sdk profile.",
    )
    parser.add_argument(
        "--patch",
        type=Path,
        default=project_root / "services" / "dsh_gateway" / "profile" / "nyar-chat.patch.yml",
        help="Security overlay to validate.",
    )
    args = parser.parse_args(argv)

    sdk_version = installed_version("deepseek-harness-sdk")
    runtime_version = installed_version("deepseek-harness-runtime-bin")
    if sdk_version != EXPECTED_VERSION or runtime_version != EXPECTED_VERSION:
        raise RuntimeError(
            "DSH version mismatch: "
            f"sdk={sdk_version}, runtime={runtime_version}, expected={EXPECTED_VERSION}"
        )

    dsh_home = args.dsh_home.resolve()
    patch = args.patch.resolve()
    if not dsh_home.is_dir():
        raise RuntimeError(f"DSH home does not exist: {dsh_home}")
    if not patch.is_file():
        raise RuntimeError(f"DSH profile patch does not exist: {patch}")

    env = os.environ.copy()
    env["DSH_HOME"] = str(dsh_home)
    command = resolve_dsh_command()
    if args.dsh_bin is not None:
        if not args.dsh_bin.is_absolute() or not args.dsh_bin.is_file():
            raise RuntimeError("dsh-bin must be an existing absolute CLI path")
        command = str(args.dsh_bin)
        version = subprocess.run(
            [command, "--version"], env=env, capture_output=True,
            text=True, encoding="utf-8", timeout=30, check=False,
        )
        if version.returncode != 0 or version.stdout.strip() not in {
            EXPECTED_VERSION, "0.2.1-rc.2",
        }:
            raise RuntimeError("external DSH CLI version does not match the pinned SDK")
    completed = subprocess.run(
        [
            command,
            "--profile",
            "sdk",
            "--patch",
            str(patch),
            "--dump-config",
        ],
        cwd=project_root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if completed.returncode != 0:
        details = completed.stderr.strip() or completed.stdout.strip()
        raise RuntimeError(f"DSH profile expansion failed: {details}")

    validate_expanded_profile(completed.stdout)
    print(f"DSH SDK/runtime {EXPECTED_VERSION}: OK")
    print("Nyar chat security overlay: OK")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, subprocess.TimeoutExpired) as error:
        print(f"DSH profile check failed: {error}", file=sys.stderr)
        raise SystemExit(1) from error
