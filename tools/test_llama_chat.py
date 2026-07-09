import argparse
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from nyar_bot.ai.llama_cpp_client import (
    ChatMessage,
    LlamaCppChatConfig,
    LlamaCppClient,
    LlamaCppError,
)


DEFAULT_MODEL_PATH = Path("E:/Model/Qwen3-8B-GGUF/Qwen3-8B-Q4_K_M.gguf")
DEFAULT_SERVER_PATH = Path("llama.cpp/llama-server.exe")


def main() -> int:
    args = parse_args()
    server_process: subprocess.Popen | None = None

    try:
        if args.start_server:
            server_process = start_llama_server(args)
            wait_until_ready(args.base_url, args.timeout)

        client = LlamaCppClient(
            LlamaCppChatConfig(
                base_url=args.base_url,
                model=args.model,
                timeout_seconds=args.timeout,
                temperature=args.temperature,
                max_tokens=args.max_tokens,
            )
        )
        models = client.list_models()
        if models:
            print("server models:", ", ".join(models))

        messages = [
            ChatMessage(
                "system",
                "你是 QQ 跑团骰娘的本地 AI 测试助手。请直接、简短地回答，不要展示思考过程。",
            ),
            ChatMessage("user", args.prompt),
        ]
        reply = client.chat(messages)
        print("\nassistant:\n" + reply)
        return 0
    except (LlamaCppError, RuntimeError) as error:
        print(f"测试失败：{error}", file=sys.stderr)
        return 1
    finally:
        if server_process is not None:
            stop_process(server_process)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="测试本地 llama.cpp chat 接口。")
    parser.add_argument(
        "prompt",
        nargs="?",
        default="用一句中文介绍你自己。",
        help="要发送给模型的测试问题。",
    )
    parser.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    parser.add_argument("--model", default="qwen3-8b-q4_k_m")
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--max-tokens", type=int, default=256)
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--start-server", action="store_true", help="临时启动 llama-server。")
    parser.add_argument("--server-path", type=Path, default=DEFAULT_SERVER_PATH)
    parser.add_argument("--model-path", type=Path, default=DEFAULT_MODEL_PATH)
    parser.add_argument("--ctx-size", type=int, default=4096)
    parser.add_argument("--gpu-layers", type=int, default=99)
    parser.add_argument(
        "--reasoning",
        choices=("on", "off", "auto"),
        default="off",
        help="控制 Qwen3/推理模型的 thinking 模式；QQbot 测试默认关闭。",
    )
    parser.add_argument(
        "--reasoning-format",
        choices=("none", "deepseek", "deepseek-legacy"),
        default="none",
        help="控制思考内容如何返回；默认放入普通 content，配合 --reasoning off 使用。",
    )
    return parser.parse_args()


def start_llama_server(args: argparse.Namespace) -> subprocess.Popen:
    server_path = args.server_path
    model_path = args.model_path
    if not server_path.exists():
        raise RuntimeError(f"未找到 llama-server：{server_path}")
    if not model_path.exists():
        raise RuntimeError(f"未找到 GGUF 模型：{model_path}")

    command = [
        str(server_path),
        "-m",
        str(model_path),
        "-ngl",
        str(args.gpu_layers),
        "-c",
        str(args.ctx_size),
        "--host",
        "127.0.0.1",
        "--port",
        "8080",
        "--reasoning",
        args.reasoning,
        "--reasoning-format",
        args.reasoning_format,
    ]
    print("starting:", " ".join(command))
    return subprocess.Popen(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
    )


def wait_until_ready(base_url: str, timeout_seconds: float) -> None:
    deadline = time.monotonic() + timeout_seconds
    client = LlamaCppClient(
        LlamaCppChatConfig(base_url=base_url, timeout_seconds=5)
    )
    while time.monotonic() < deadline:
        try:
            client.list_models()
            return
        except LlamaCppError:
            time.sleep(1)
    raise RuntimeError("llama-server 启动超时")


def stop_process(process: subprocess.Popen) -> None:
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


if __name__ == "__main__":
    raise SystemExit(main())
