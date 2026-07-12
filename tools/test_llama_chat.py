import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from nyar_bot.ai.llama_cpp_client import (
    LlamaCppChatConfig,
    LlamaCppClient,
    LlamaCppError,
)
from nyar_bot.ai.llama_server import LlamaServerError, LlamaServerManager
from nyar_bot.ai.prompt_builder import PromptBuilder
from nyar_bot.config import AiConfig


DEFAULT_MODEL_PATH = Path("E:/Model/Qwen3-8B-GGUF/Qwen3-8B-Q4_K_M.gguf")
DEFAULT_SERVER_PATH = Path("llama.cpp/llama-server.exe")


def main() -> int:
    args = parse_args()
    config = build_ai_config(args)

    try:
        with LlamaServerManager(config):
            client = LlamaCppClient(
                LlamaCppChatConfig.from_ai_config(config)
            )
            if config.check_models:
                models = client.list_models()
                if models:
                    print("server models:", ", ".join(models))

            messages = PromptBuilder(config).build_messages(args.prompt)
            reply = client.chat(messages)
            print("\nassistant:\n" + reply)
        return 0
    except (LlamaCppError, LlamaServerError) as error:
        print(f"测试失败：{error}", file=sys.stderr)
        return 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="测试 OpenAI-compatible chat 接口。")
    parser.add_argument(
        "prompt",
        nargs="?",
        default="用一句中文介绍你自己。",
        help="要发送给模型的测试问题。",
    )
    parser.add_argument("--backend", choices=("llama_cpp", "api"), default="llama_cpp")
    parser.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    parser.add_argument("--model", default="qwen3-8b-q4_k_m")
    parser.add_argument("--api-key", default="", help="外部模型 API 密钥；更推荐使用 --api-key-env。")
    parser.add_argument("--api-key-env", default="", help="从环境变量读取外部模型 API 密钥。")
    parser.add_argument("--api-key-header", default="Authorization")
    parser.add_argument("--api-key-prefix", default="Bearer")
    parser.add_argument(
        "--skip-model-check",
        action="store_true",
        help="跳过 /v1/models 探测，适合不暴露模型列表的外部 API。",
    )
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--max-tokens", type=int, default=256)
    parser.add_argument("--top-p", type=float, default=0.95)
    parser.add_argument("--top-k", type=int, default=40)
    parser.add_argument("--min-p", type=float, default=0.05)
    parser.add_argument("--repeat-penalty", type=float, default=1.05)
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


def build_ai_config(args: argparse.Namespace) -> AiConfig:
    return AiConfig(
        enabled=True,
        backend=args.backend,
        base_url=args.base_url,
        model=args.model,
        api_key=args.api_key,
        api_key_env=args.api_key_env,
        api_key_header=args.api_key_header,
        api_key_prefix=args.api_key_prefix,
        check_models=not args.skip_model_check,
        timeout_seconds=args.timeout,
        temperature=args.temperature,
        max_tokens=args.max_tokens,
        top_p=args.top_p,
        top_k=args.top_k,
        min_p=args.min_p,
        repeat_penalty=args.repeat_penalty,
        auto_start_server=args.start_server,
        server_path=str(args.server_path),
        model_path=str(args.model_path),
        ctx_size=args.ctx_size,
        gpu_layers=args.gpu_layers,
        reasoning=args.reasoning,
        reasoning_format=args.reasoning_format,
        server_startup_timeout_seconds=args.timeout,
    )


if __name__ == "__main__":
    raise SystemExit(main())
