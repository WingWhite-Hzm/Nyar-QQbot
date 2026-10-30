from dataclasses import dataclass, field
from nyar_bot.core.help_catalog import HelpCatalog
from nyar_bot.core.reply_templates import ReplyTemplates
from nyar_bot.storage.message_recorder import MessageRecorder


@dataclass(slots=True)
class CommandServices:
    """命令仅依赖业务存储、帮助与回复模板。"""
    message_recorder: MessageRecorder | None = None
    reply_templates: ReplyTemplates = field(default_factory=ReplyTemplates)
    help_catalog: HelpCatalog = field(default_factory=HelpCatalog)
