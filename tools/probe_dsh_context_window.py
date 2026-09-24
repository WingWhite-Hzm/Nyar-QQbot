from __future__ import annotations

import argparse
import hashlib
import os
import sys
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Iterable


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


from services.dsh_gateway.runner import DshSdkRunner, RunnerError, RunnerProtocol
from services.dsh_gateway.settings import GatewaySettings, GatewaySettingsError
from tools.run_dsh_stack import DshStackConfigurationError, load_powershell_environment


PROBE_SYSTEM_PROMPT = (
    "你是 Nyar QQBot 的上下文边界测试助手。严格遵守每轮要求的固定回复格式，"
    "不要调用工具，不要解释测试内容。"
)
MIN_PAYLOAD_CHARS = 128
MAX_PAYLOAD_CHARS = 8000
MAX_FILLER_TURNS = 64


class ContextProbeError(RuntimeError):
    """The context-window probe could not establish the requested boundary."""


@dataclass(frozen=True, slots=True)
class ContextProbeResult:
    filler_turns: int
    prompt_chars: int
    duration_ms: int


def parse_case_turns(value: str) -> tuple[int, ...]:
    try:
        parsed = tuple(int(item.strip()) for item in value.split(",") if item.strip())
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            "case turns must be comma-separated integers"
        ) from error
    if not parsed:
        raise argparse.ArgumentTypeError("at least one context case is required")
    if any(turns <= 0 or turns > MAX_FILLER_TURNS for turns in parsed):
        raise argparse.ArgumentTypeError(
            f"case turns must be between 1 and {MAX_FILLER_TURNS}"
        )
    return tuple(sorted(set(parsed)))


def build_filler(case_turns: int, turn_index: int, length: int) -> str:
    """Build deterministic, non-personal text that does not compress to one phrase."""
    chunks: list[str] = []
    counter = 0
    accumulated = 0
    while accumulated < length:
        source = f"nyar-context:{case_turns}:{turn_index}:{counter}".encode()
        chunk = hashlib.sha256(source).hexdigest()
        chunks.append(chunk)
        accumulated += len(chunk)
        counter += 1
    return "".join(chunks)[:length]


class ContextWindowProbe:
    def __init__(
        self,
        runner: RunnerProtocol,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        marker_factory: Callable[[], str] | None = None,
        session_factory: Callable[[], str] | None = None,
    ):
        self.runner = runner
        self.monotonic = monotonic
        self.marker_factory = marker_factory or (
            lambda: f"NYAR_CONTEXT_{uuid.uuid4().hex[:16].upper()}"
        )
        self.session_factory = session_factory or (
            lambda: f"nyar-context-probe-{uuid.uuid4().hex}"
        )

    def run(
        self,
        case_turns: Iterable[int],
        *,
        payload_chars: int,
    ) -> tuple[ContextProbeResult, ...]:
        if payload_chars < MIN_PAYLOAD_CHARS or payload_chars > MAX_PAYLOAD_CHARS:
            raise ContextProbeError(
                f"payload chars must be between {MIN_PAYLOAD_CHARS} and "
                f"{MAX_PAYLOAD_CHARS}"
            )
        cases = tuple(case_turns)
        if not cases:
            raise ContextProbeError("at least one context case is required")
        return tuple(
            self._run_case(filler_turns, payload_chars=payload_chars)
            for filler_turns in cases
        )

    def _run_case(self, filler_turns: int, *, payload_chars: int) -> ContextProbeResult:
        if filler_turns <= 0 or filler_turns > MAX_FILLER_TURNS:
            raise ContextProbeError(
                f"filler turns must be between 1 and {MAX_FILLER_TURNS}"
            )

        session_id = self.session_factory()
        marker = self.marker_factory()
        initial_prompt = (
            f"这是上下文边界测试。请记住编号 {marker}，直到本会话结束。"
            "现在只回复 CONTEXT_READY。"
        )
        recall_prompt = (
            "请只回复本会话第一条消息要求你记住的编号，不要添加其他内容。"
        )
        prompt_chars = len(initial_prompt) + len(recall_prompt)
        started_at = self.monotonic()

        initial = self.runner.run(initial_prompt, session_id=session_id)
        if "CONTEXT_READY" not in initial.text:
            raise ContextProbeError(
                f"initial acknowledgement failed for {filler_turns}-turn case"
            )

        for turn_index in range(1, filler_turns + 1):
            expected = f"CONTEXT_ACK_{turn_index:02d}"
            prompt = (
                f"上下文填充轮次 {turn_index}/{filler_turns}。"
                "不要总结，不要复述此前编号。"
                f"只回复 {expected}。\n"
                f"测试数据：{build_filler(filler_turns, turn_index, payload_chars)}"
            )
            prompt_chars += len(prompt)
            response = self.runner.run(prompt, session_id=session_id)
            if expected not in response.text:
                raise ContextProbeError(
                    f"filler acknowledgement failed at turn {turn_index} "
                    f"for {filler_turns}-turn case"
                )

        recall = self.runner.run(recall_prompt, session_id=session_id)
        if marker not in recall.text:
            raise ContextProbeError(
                f"context recall failed for {filler_turns}-turn case"
            )

        duration_ms = max(0, round((self.monotonic() - started_at) * 1000))
        return ContextProbeResult(
            filler_turns=filler_turns,
            prompt_chars=prompt_chars,
            duration_ms=duration_ms,
        )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Probe DSH session recall under controlled context pressure.",
    )
    parser.add_argument(
        "--gateway-env",
        type=Path,
        default=PROJECT_ROOT / "data" / "dsh_gateway" / "gateway-env.ps1",
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        default=PROJECT_ROOT / "data" / "dsh_context_probe_workspace",
    )
    parser.add_argument(
        "--case-turns",
        type=parse_case_turns,
        default=parse_case_turns("2,6,10"),
        help="Comma-separated independent filler-turn cases (default: 2,6,10).",
    )
    parser.add_argument("--payload-chars", type=int, default=600)
    parser.add_argument("--max-tokens", type=int, default=64)
    args = parser.parse_args()

    workspace = args.workspace.expanduser().resolve()
    environment = dict(os.environ)
    environment.update(load_powershell_environment(args.gateway_env))
    settings = GatewaySettings.from_env(environment, project_root=PROJECT_ROOT)
    if workspace == settings.workspace_root.expanduser().resolve():
        raise ContextProbeError(
            "context probe workspace must differ from the gateway workspace"
        )
    if args.max_tokens <= 0:
        raise ContextProbeError("max tokens must be positive")

    probe_settings = replace(
        settings,
        workspace_root=workspace,
        database_path=workspace / "unused.sqlite3",
        system_prompt=PROBE_SYSTEM_PROMPT,
        max_tokens=args.max_tokens,
    )
    runner = DshSdkRunner(probe_settings)
    try:
        results = ContextWindowProbe(runner).run(
            args.case_turns,
            payload_chars=args.payload_chars,
        )
    finally:
        runner.close()

    for result in results:
        print(
            f"case_turns={result.filler_turns} "
            f"prompt_chars={result.prompt_chars} "
            f"duration_ms={result.duration_ms} status=passed"
        )
    print(f"highest_passed_turns={results[-1].filler_turns}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (
        ContextProbeError,
        DshStackConfigurationError,
        GatewaySettingsError,
        RunnerError,
        OSError,
        TimeoutError,
    ) as error:
        print(f"DSH context probe failed: {error}", file=sys.stderr)
        raise SystemExit(1) from error
