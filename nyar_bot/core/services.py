from dataclasses import dataclass, field

from nyar_bot.core.help_catalog import HelpCatalog
from nyar_bot.core.reply_templates import ReplyTemplates
from nyar_bot.storage.message_recorder import MessageRecorder


@dataclass(slots=True)
class CommandServices:
    """集中保存指令处理器可使用的项目服务。"""

    message_recorder: MessageRecorder | None = None
    reply_templates: ReplyTemplates = field(default_factory=ReplyTemplates)
    help_catalog: HelpCatalog = field(default_factory=HelpCatalog)
