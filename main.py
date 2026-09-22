import logging

from nyar_bot.app import run_bot
from nyar_bot.config import load_config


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


def main():
    config = load_config()
    warn_legacy_local_model_setting(config)
    run_bot(config)


if __name__ == "__main__":
    main()
