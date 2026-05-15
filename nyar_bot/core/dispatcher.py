from nyar_bot.commands.dice import handle_dice_command


def dispatch_message(content: str) -> str:
    """
    统一指令分发入口。

    输入：
        用户消息文本

    输出：
        需要回复的文本。
        如果返回空字符串，表示不回复。
    """
    content = content.strip()

    if not content:
        return ""

    dice_reply = handle_dice_command(content)
    if dice_reply:
        return dice_reply

    return ""