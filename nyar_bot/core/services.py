from dataclasses import dataclass

from nyar_bot.storage.message_recorder import MessageRecorder


@dataclass(slots=True)
class CommandServices:
    """集中保存指令处理器可使用的项目服务。"""

    message_recorder: MessageRecorder | None = None
