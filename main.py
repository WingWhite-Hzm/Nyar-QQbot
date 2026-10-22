import logging
import os
import sys
from pathlib import Path

from nyar_bot.app import run_bot
from nyar_bot.config import ConfigError, load_config


_log = logging.getLogger(__name__)


def warn_legacy_local_model_setting(config) -> None:
    ai_config = config.ai
    if (
        ai_config.enabled
        and ai_config.backend == "llama_cpp"
        and ai_config.auto_start_server
    ):
        _log.warning(
            "ai.auto_start_server is ignored by main.py; "
            "use tools/run_with_local_llama.py for explicit local model management"
        )


def main(argv: list[str] | None = None) -> int:
    from tools.run_dsh_stack import create_parser, run_stack

    args = create_parser(entrypoint=True).parse_args(argv)
    # Relative legacy data paths must not depend on the IDE's working directory.
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, value.expanduser().resolve())
    os.chdir(Path(__file__).resolve().parent)
    try:
        config = load_config(args.account, args.config)
    except ConfigError as error:
        print(f"Startup failed: {error}", file=sys.stderr)
        return 1
    if config.ai.enabled and config.ai.backend == "dsh" and not args.bot_only:
        return run_stack(args)
    if args.local_model is not None:
        print("--local-model requires supervised DSH mode", file=sys.stderr)
        return 1
    if args.check_only:
        print("QQBot configuration: OK")
        return 0
    warn_legacy_local_model_setting(config)
    run_bot(config)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
