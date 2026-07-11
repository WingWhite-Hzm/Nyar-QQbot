import re

from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices
from nyar_bot.storage.json_store import StorageError
from nyar_bot.storage.replay_store import ReplayStatus


REPLAY_COMMAND_PATTERN = re.compile(r"^[./]replay(?:\s+|$)", re.IGNORECASE)


def handle_replay_command(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    """处理当前聊天域的本地回放记录开关。"""
    argument = _extract_replay_argument(context)
    if argument is None:
        return None

    message_recorder = services.message_recorder
    if message_recorder is None:
        return [
            Action.reply_text(
                services.reply_templates.render("replay.recorder_unavailable")
            )
        ]

    try:
        if argument in {"", "status"}:
            return [
                Action.reply_text(
                    _render_status(message_recorder.replay_status(context), services)
                )
            ]

        if argument == "on":
            status = message_recorder.set_replay_enabled(context, True)
            return [
                Action.reply_text(
                    services.reply_templates.render(
                        "replay.enabled",
                        path=str(status.log_path),
                        count=status.message_count,
                    )
                )
            ]

        if argument == "off":
            status = message_recorder.set_replay_enabled(context, False)
            return [
                Action.reply_text(
                    services.reply_templates.render(
                        "replay.disabled",
                        path=str(status.log_path),
                        count=status.message_count,
                    )
                )
            ]
    except (OSError, StorageError, ValueError) as error:
        return [
            Action.reply_text(
                services.reply_templates.render(
                    "replay.state_error",
                    error=error,
                )
            )
        ]

    return [Action.reply_text(services.reply_templates.render("replay.usage"))]


def _extract_replay_argument(context: MessageContext) -> str | None:
    content = context.clean_content.strip()
    if not REPLAY_COMMAND_PATTERN.match(content):
        return None

    argument = REPLAY_COMMAND_PATTERN.sub("", content, count=1).strip()
    if not argument:
        return ""

    parts = argument.split()
    if len(parts) != 1:
        return argument.lower()
    return parts[0].lower()


def _render_status(status: ReplayStatus, services: CommandServices) -> str:
    return services.reply_templates.render(
        "replay.status",
        status="开启" if status.enabled else "关闭",
        enabled=status.enabled,
        path=str(status.log_path),
        count=status.message_count,
    )
