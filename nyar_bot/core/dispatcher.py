from nyar_bot.commands.admin import handle_admin_command
from nyar_bot.commands.dice import handle_dice_command
from nyar_bot.commands.nickname import handle_nickname_command
from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.storage.message_recorder import MessageRecorder


def dispatch_message(
    context: MessageContext,
    message_recorder: MessageRecorder | None = None,
) -> list[Action]:
    """
    统一指令分发入口。

    输入：
        标准化后的消息上下文。

    输出：
        需要依次执行的动作列表。
        空列表表示不执行任何动作。
    """
    # 指令模块只处理清洗后的文本，其余消息信息仍可通过 context 获取。
    content = context.clean_content.strip()

    if not content:
        return []

    admin_actions = handle_admin_command(context, message_recorder)
    if admin_actions is not None:
        return admin_actions

    nickname_actions = handle_nickname_command(context, message_recorder)
    if nickname_actions is not None:
        return nickname_actions

    dice_reply = handle_dice_command(content)
    if dice_reply:
        return [Action.reply_text(dice_reply)]

    return []
