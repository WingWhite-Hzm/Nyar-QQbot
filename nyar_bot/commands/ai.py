import re

from nyar_bot.ai.llama_cpp_client import (
    LlamaCppChatConfig,
    LlamaCppClient,
    LlamaCppError,
)
from nyar_bot.ai.prompt_builder import PromptBuildError, PromptBuilder
from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices


AI_COMMAND_PATTERN = re.compile(r"^[./]ai(?:\s+|$)", re.IGNORECASE)
AI_USAGE_TEXT = "AI 测试命令格式：.ai <提示词>"


def handle_ai_command(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    """处理临时 AI 测试命令；正式聊天能力确定前不写入 help。"""
    content = context.clean_content.strip()
    if not AI_COMMAND_PATTERN.match(content):
        return None

    prompt = AI_COMMAND_PATTERN.sub("", content, count=1).strip()
    if not prompt:
        return [Action.reply_text(AI_USAGE_TEXT)]

    config = services.ai_config
    if not config.enabled:
        return [
            Action.reply_text(
                "AI 测试功能尚未启用，请先在 config.json 中设置 ai.enabled=true。"
            )
        ]

    client = services.ai_client or LlamaCppClient(
        LlamaCppChatConfig.from_ai_config(config)
    )

    # 先请求 /v1/models，尽早发现 server 未启动、端口错误或服务卡死。
    try:
        models = client.list_models()
    except LlamaCppError as error:
        return [
            Action.reply_text(
                "本地 AI 服务暂时不可用，请确认 llama-server 已启动。\n"
                f"错误：{error}"
            )
        ]
    if not models:
        return [
            Action.reply_text(
                "本地 AI 服务已连接，但没有返回可用模型，请检查 llama-server 的模型加载状态。"
            )
        ]

    try:
        messages = PromptBuilder(config).build_messages(
            prompt,
            dynamic_scope_key=context.user_key(),
        )
    except (OSError, PromptBuildError, ValueError) as error:
        return [Action.reply_text(f"AI 提示词构建失败：{error}")]

    try:
        reply = client.chat(messages).strip()
    except LlamaCppError as error:
        message = str(error)
        if "超时" in message:
            return [
                Action.reply_text(
                    f"AI 回复超时（当前超时 {int(config.timeout_seconds)} 秒），"
                    "请稍后重试或降低 max_tokens。"
                )
            ]
        return [Action.reply_text(f"AI 回复失败：{error}")]

    if not reply:
        return [Action.reply_text("AI 没有返回可发送内容，请稍后重试。")]

    return [Action.reply_text(reply)]
