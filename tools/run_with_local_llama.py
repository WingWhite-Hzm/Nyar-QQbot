from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


from nyar_bot.ai.llama_server import LlamaServerError, LlamaServerManager
from nyar_bot.app import run_bot
from nyar_bot.config import AppConfig, ConfigError, load_config


class LocalLlamaConfigurationError(ValueError):
    """The explicit local-model launcher received an incompatible bot config."""


def prepare_local_llama_config(config: AppConfig) -> AppConfig:
    if not config.ai.enabled:
        raise LocalLlamaConfigurationError("AI must be enabled for the local launcher")
    if config.ai.backend != "llama_cpp":
        raise LocalLlamaConfigurationError(
            "AI backend must be llama_cpp for the local launcher"
        )
    return replace(
        config,
        ai=replace(config.ai, auto_start_server=True),
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Start llama-server explicitly, then run QQBot for local/offline use.",
    )
    parser.add_argument(
        "--account",
        type=Path,
        default=PROJECT_ROOT / "account.json",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "config.json",
    )
    args = parser.parse_args()

    try:
        config = prepare_local_llama_config(
            load_config(args.account, args.config)
        )
        with LlamaServerManager(config.ai):
            run_bot(config)
        return 0
    except (ConfigError, LocalLlamaConfigurationError, LlamaServerError) as error:
        print(f"Local llama launcher failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
