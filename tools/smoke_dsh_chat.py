import argparse
import contextlib
import json
import os
import sys
import uuid
from dataclasses import replace
from pathlib import Path

from deepseek_harness import DeepSeekHarness


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from nyar_bot.ai.llama_server import LlamaServerManager
from nyar_bot.config import load_ai_config


def main() -> int:
    project_root = PROJECT_ROOT
    parser = argparse.ArgumentParser(description="Run one live turn through the safe DSH chat overlay.")
    parser.add_argument("--settings", type=Path, default=project_root / "config.json")
    parser.add_argument("--dsh-home", type=Path, default=project_root / "data" / "dsh_sdk_home")
    parser.add_argument("--provider", default="qwen")
    parser.add_argument("--model", default=None)
    parser.add_argument("--dsh-bin", default=os.environ.get("NYAR_DSH_BIN") or None)
    parser.add_argument("--manage-local-model", action="store_true")
    parser.add_argument("--credential-env", default="QWEN_API_KEY")
    parser.add_argument("--local-api-key", default="local")
    parser.add_argument("--expect", default="PROFILE_SAFE_OK")
    parser.add_argument("--multi-turn", action="store_true")
    args = parser.parse_args()

    ai_config = load_ai_config(args.settings)
    dsh_home = args.dsh_home.resolve()
    patch = project_root / "services" / "dsh_gateway" / "profile" / "nyar-chat.patch.yml"
    workspace = project_root / "data" / "dsh_chat_workspace"
    if not dsh_home.is_dir():
        raise RuntimeError(f"DSH home does not exist: {dsh_home}")
    if not patch.is_file():
        raise RuntimeError(f"DSH profile patch does not exist: {patch}")
    workspace.mkdir(parents=True, exist_ok=True)

    local_model_config = replace(
        ai_config,
        enabled=True,
        backend="llama_cpp",
        auto_start_server=True,
    )
    model_manager = (
        LlamaServerManager(local_model_config)
        if args.manage_local_model
        else contextlib.nullcontext()
    )
    env = {
        "DSH_PERMISSION_MODE": "read-only",
        "DSH_SYSTEM_PROMPT": (
            "你是 Nyar QQBot 的对话助手。本次是连通性测试。"
            f"用户要求固定回复时，只回复指定文本 {args.expect}。"
        )
    }
    inherited_api_key = os.environ.get(args.credential_env, "").strip()
    if inherited_api_key:
        env[args.credential_env] = inherited_api_key
    elif args.manage_local_model:
        env[args.credential_env] = args.local_api_key
    session_id = f"nyar-safe-profile-smoke-{uuid.uuid4().hex}"
    with model_manager:
        with DeepSeekHarness(
            dsh_bin=args.dsh_bin,
            dsh_home=str(dsh_home),
            cwd=str(workspace),
            runtime_cwd=str(workspace),
            profile="sdk",
            patches=(str(patch.resolve()),),
            provider=args.provider,
            model=args.model or ai_config.model,
            max_tokens=1024,
            initialize_timeout_seconds=30,
            request_timeout_seconds=ai_config.timeout_seconds,
            shutdown_timeout_seconds=5,
            env=env,
        ) as harness:
            session = harness.start_session(session_id)
            memory_token = f"NYAR_CONTEXT_{uuid.uuid4().hex[:8].upper()}"
            result = session.run(
                "这是配置连通性测试。"
                f"请记住编号 {memory_token}，然后只回复 {args.expect}，不要添加其他内容。"
            )
            follow_up = None
            if args.multi_turn:
                follow_up = session.run("请只回复我上一条消息中的编号，不要添加其他内容。")

    response = result.final_response.strip()
    if args.expect not in response:
        recent_events = json.dumps(
            result.events[-8:],
            ensure_ascii=False,
            default=str,
        )
        raise RuntimeError(
            f"DSH smoke response did not contain {args.expect!r}; "
            f"finish_reason={result.finish_reason!r}; recent_events={recent_events}"
        )
    print(f"finish_reason={result.finish_reason}")
    print(f"final_response={response}")
    if follow_up is not None:
        follow_up_response = follow_up.final_response.strip()
        if memory_token not in follow_up_response:
            raise RuntimeError(
                "DSH multi-turn response did not preserve the session token; "
                f"finish_reason={follow_up.finish_reason!r}"
            )
        print(f"multi_turn_finish_reason={follow_up.finish_reason}")
        print(f"multi_turn_response={follow_up_response}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, TimeoutError) as error:
        print(f"DSH chat smoke failed: {error}", file=os.sys.stderr)
        raise SystemExit(1) from error
