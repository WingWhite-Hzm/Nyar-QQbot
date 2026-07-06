from nyar_bot.commands.dice import handle_dice_command
from nyar_bot.core.context import MessageContext


def dispatch_message(context: MessageContext) -> str:
    """
    统一指令分发入口。

    输入：
        标准化后的消息上下文。

    输出：
        需要回复的文本。
        如果返回空字符串，表示不回复。
    """
    # 指令模块只处理清洗后的文本，其余消息信息仍可通过 context 获取。
    content = context.clean_content.strip()

    if not content:
        return ""

    dice_reply = handle_dice_command(content)
    if dice_reply:
        return dice_reply

    return ""
