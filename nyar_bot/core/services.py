from dataclasses import dataclass, field
from typing import Any

from nyar_bot.ai.memory import SensoryMemoryStore, ShortTermMemoryStore
from nyar_bot.config import AiConfig
from nyar_bot.core.help_catalog import HelpCatalog
from nyar_bot.core.reply_templates import ReplyTemplates
from nyar_bot.storage.message_recorder import MessageRecorder


@dataclass(slots=True)
class CommandServices:
    """集中保存指令处理器可使用的项目服务。"""

    message_recorder: MessageRecorder | None = None
    reply_templates: ReplyTemplates = field(default_factory=ReplyTemplates)
    help_catalog: HelpCatalog = field(default_factory=HelpCatalog)
    ai_config: AiConfig = field(default_factory=AiConfig)
    # 测试命令允许注入假客户端，避免单元测试依赖真实模型服务。
    ai_client: Any = None
    ai_sensory_memory: SensoryMemoryStore | None = None
    ai_short_term_memory: ShortTermMemoryStore | None = None
    ai_task_lock: Any = None
    ai_runtime: Any = None
    ai_task_manager: Any = None
    ai_chat_state_store: Any = None
    ai_chat_trigger: Any = None
    ai_chat_cancel_pending: Any = None
    ai_chat_reset_session: Any = None
    dsh_gateway_client: Any = None
