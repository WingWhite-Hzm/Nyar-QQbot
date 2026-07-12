import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from nyar_bot.ai.memory_web import (
    DEFAULT_MEMORY_WEB_HOST,
    DEFAULT_MEMORY_WEB_PORT,
    MemoryWebError,
    serve_memory_web,
)
from nyar_bot.config import ConfigError


def main() -> int:
    args = parse_args()
    try:
        serve_memory_web(
            config_path=args.config,
            host=args.host,
            port=args.port,
        )
    except KeyboardInterrupt:
        print("AI 记忆维护页面已停止。")
        return 0
    except (ConfigError, MemoryWebError, ValueError) as error:
        print(f"AI 记忆维护页面启动失败：{error}", file=sys.stderr)
        return 1
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="启动本地 AI 记忆维护页面；默认监听 127.0.0.1:8765。"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config.json"),
        help="机器人 config.json 路径；页面只读取其中的 ai 记忆配置。",
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_MEMORY_WEB_HOST,
        help="监听地址；默认只绑定本机回环地址 127.0.0.1。",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_MEMORY_WEB_PORT,
        help="监听端口；默认 8765，避开 llama.cpp 常用的 8080/8081。",
    )
    return parser.parse_args()


if __name__ == "__main__":
    raise SystemExit(main())
