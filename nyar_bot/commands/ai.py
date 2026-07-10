import logging
import re
from contextlib import nullcontext

from nyar_bot.ai.llama_cpp_client import (
    LlamaCppChatConfig,
    LlamaCppClient,
    LlamaCppError,
)
from nyar_bot.ai.memory import (
    MemoryStoreError,
    ShortTermMemoryStore,
    memory_identity_from_context,
)
from nyar_bot.ai.prompt_builder import PromptBuildError, PromptBuilder
from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices
from nyar_bot.storage.json_store import StorageError


AI_COMMAND_PATTERN = re.compile(r"^[./]ai(?:\s+|$)", re.IGNORECASE)
AI_USAGE_TEXT = "AI 测试命令格式：.ai <提示词>"
_log = logging.getLogger(__name__)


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

    try:
        with _ai_task_guard(services):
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

            memory_identity = _memory_identity_from_services(context, services)
            prompt_builder = PromptBuilder(
                config,
                sensory_store=services.ai_sensory_memory,
                short_term_store=services.ai_short_term_memory,
            )
            messages = prompt_builder.build_messages(
                prompt,
                dynamic_scope_key=context.user_key(),
                exclude_message_id=context.message_id,
                current_identity=memory_identity,
            )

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
    except (OSError, MemoryStoreError, PromptBuildError, StorageError, ValueError) as error:
        return [Action.reply_text(f"AI 提示词构建失败：{error}")]

    if not reply:
        return [Action.reply_text("AI 没有返回可发送内容，请稍后重试。")]

    _record_short_term_memory(context, services, prompt, reply, memory_identity)
    return [Action.reply_text(reply)]


def _record_short_term_memory(
    context: MessageContext,
    services: CommandServices,
    prompt: str,
    reply: str,
    memory_identity,
) -> None:
    """记录 AI 参与过的问答；失败时只写日志，不影响本次回复。"""
    short_term_store = services.ai_short_term_memory or ShortTermMemoryStore(
        services.ai_config.short_term_memory_path,
        max_entries=services.ai_config.short_term_memory_max_entries,
        max_chars=services.ai_config.short_term_memory_max_chars,
        compact_recent_entries=services.ai_config.short_term_memory_compact_recent_entries,
        summary_max_chars=services.ai_config.short_term_memory_summary_max_chars,
    )
    try:
        short_term_store.append_exchange(
            context,
            prompt=prompt,
            reply=reply,
            identity=memory_identity,
        )
    except Exception as error:
        _log.warning("AI 短时记忆写入失败：%s", error)


def _memory_identity_from_services(
    context: MessageContext,
    services: CommandServices,
):
    display_info = {}
    if services.message_recorder is not None:
        display_info = services.message_recorder.get_display_name_info(context)
    return memory_identity_from_context(
        context,
        display_name=str(display_info.get("display_name", "")),
        display_name_source=str(display_info.get("display_name_source", "fallback")),
    )


def _ai_task_guard(services: CommandServices):
    lock = services.ai_task_lock
    if lock is None:
        return nullcontext()
    return lock
