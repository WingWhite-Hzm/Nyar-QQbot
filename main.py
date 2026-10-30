"""轻量骰娘入口，仅启动 QQBot。"""
import argparse
import os
import sys
from pathlib import Path

from nyar_bot.config import ConfigError, load_config

PROJECT_ROOT = Path(__file__).resolve().parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nyar-QQbot 轻量骰娘")
    parser.add_argument("--account", type=Path, default=PROJECT_ROOT / "account.json")
    parser.add_argument("--config", type=Path, default=PROJECT_ROOT / "config.json")
    parser.add_argument("--check-only", action="store_true", help="只校验配置，不连接 QQ")
    # 保留旧纯 Bot 启动脚本的兼容参数；DSH 和模型参数不再接受。
    parser.add_argument("--bot-only", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    account, settings = args.account.expanduser().resolve(), args.config.expanduser().resolve()
    try:
        config = load_config(account, settings)
    except ConfigError as error:
        print(f"Startup failed: {error}", file=sys.stderr)
        return 1
    if args.check_only:
        print("QQBot configuration: OK (dice-only)")
        return 0
    # 仅实际启动时切换业务相对路径；预检不导入 SDK、不创建运行文件。
    from nyar_bot.app import run_bot
    os.chdir(PROJECT_ROOT)
    run_bot(config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
