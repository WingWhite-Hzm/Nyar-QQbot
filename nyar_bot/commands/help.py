import re

from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices


HELP_COMMAND_PATTERN = re.compile(r"^[./]help(?:\s+|$)", re.IGNORECASE)
def handle_help_command(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    """处理帮助查询；具体文案由 HelpCatalog 提供，便于外部 JSON 覆盖。"""
    content = context.clean_content.strip()
    if not HELP_COMMAND_PATTERN.match(content):
        return None

    arguments = HELP_COMMAND_PATTERN.sub("", content, count=1).strip()
    if not arguments:
        return [
            Action.reply_text(
                services.help_catalog.render_summary(services.reply_templates)
            )
        ]

    if len(arguments.split()) != 1:
        return [Action.reply_text(services.reply_templates.render("help.usage"))]

    return [
        Action.reply_text(
            services.help_catalog.render_detail(arguments, services.reply_templates)
        )
    ]
