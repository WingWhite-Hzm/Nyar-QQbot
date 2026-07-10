import logging
import re

from nyar_bot.ai.runtime import (
    AiChatFailedError,
    AiChatTimeoutError,
    AiEmptyReplyError,
    AiNoModelsError,
    AiPromptBuildRuntimeError,
    AiRuntime,
    AiRuntimeError,
    AiServerUnavailableError,
)
from nyar_bot.ai.task_state import AiTaskBusyError
from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices


AI_COMMAND_PATTERN = re.compile(r"^[./]ai(?:\s+|$)", re.IGNORECASE)
AI_USAGE_TEXT = "AI 测试命令格式：.ai <提示词>"
_log = logging.getLogger(__name__)


def handle_ai_command(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    """处理临时 AI 测试命令；正式聊天能力确定前不写入 help。"""
    prompt = _extract_ai_prompt(context)
    if prompt is None:
        return None
    precheck_action = _precheck_action(prompt, services)
    if precheck_action is not None:
        return [precheck_action]

    runtime = _runtime_from_services(services)
    try:
        result = _chat_with_task_status(runtime, context, prompt, services)
    except AiTaskBusyError as error:
        return [_task_busy_action(error)]
    except AiRuntimeError as error:
        return [_runtime_error_action(error, services)]

    return [Action.reply_text(result.reply)]


async def handle_ai_command_async(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    """异步处理 AI 命令，避免阻塞 botpy 事件循环。"""
    prompt = _extract_ai_prompt(context)
    if prompt is None:
        return None
    precheck_action = _precheck_action(prompt, services)
    if precheck_action is not None:
        return [precheck_action]

    runtime = _runtime_from_services(services)
    try:
        result = await _chat_with_task_status_async(runtime, context, prompt, services)
    except AiTaskBusyError as error:
        return [_task_busy_action(error)]
    except AiRuntimeError as error:
        return [_runtime_error_action(error, services)]

    return [Action.reply_text(result.reply)]


def _extract_ai_prompt(context: MessageContext) -> str | None:
    content = context.clean_content.strip()
    if not AI_COMMAND_PATTERN.match(content):
        return None
    return AI_COMMAND_PATTERN.sub("", content, count=1).strip()


def _precheck_action(prompt: str, services: CommandServices) -> Action | None:
    if not prompt:
        return Action.reply_text(AI_USAGE_TEXT)
    if not services.ai_config.enabled:
        return Action.reply_text(
            "AI 测试功能尚未启用，请先在 config.json 中设置 ai.enabled=true。"
        )
    return None


def _runtime_from_services(services: CommandServices) -> AiRuntime:
    if services.ai_runtime is not None:
        return services.ai_runtime
    return AiRuntime(
        config=services.ai_config,
        client=services.ai_client,
        sensory_store=services.ai_sensory_memory,
        short_term_store=services.ai_short_term_memory,
        message_recorder=services.message_recorder,
        task_lock=services.ai_task_lock,
    )


def _chat_with_task_status(
    runtime: AiRuntime,
    context: MessageContext,
    prompt: str,
    services: CommandServices,
):
    task_manager = services.ai_task_manager
    if task_manager is None:
        return runtime.chat(context, prompt)

    ticket = task_manager.begin(
        context,
        timeout_seconds=services.ai_config.timeout_seconds,
    )
    try:
        return runtime.chat(context, prompt)
    finally:
        task_manager.finish(ticket)


async def _chat_with_task_status_async(
    runtime: AiRuntime,
    context: MessageContext,
    prompt: str,
    services: CommandServices,
):
    task_manager = services.ai_task_manager
    if task_manager is None:
        return await runtime.chat_async(context, prompt)

    ticket = task_manager.begin(
        context,
        timeout_seconds=services.ai_config.timeout_seconds,
    )
    try:
        return await runtime.chat_async(context, prompt)
    finally:
        task_manager.finish(ticket)


def _task_busy_action(error: AiTaskBusyError) -> Action:
    status = error.status
    if status.is_timeout_reached():
        return Action.reply_text(
            f"AI 正在处理上一条请求，已运行 {status.elapsed_seconds()} 秒，"
            "已经超过当前超时设置；请稍后再试，或检查 llama-server 是否卡住。"
        )
    return Action.reply_text(status.busy_reply())


def _runtime_error_action(error: AiRuntimeError, services: CommandServices) -> Action:
    if isinstance(error, AiServerUnavailableError):
        return Action.reply_text(
            "本地 AI 服务暂时不可用，请确认 llama-server 已启动。\n"
            f"错误：{error}"
        )
    if isinstance(error, AiNoModelsError):
        return Action.reply_text(
            "本地 AI 服务已连接，但没有返回可用模型，请检查 llama-server 的模型加载状态。"
        )
    if isinstance(error, AiPromptBuildRuntimeError):
        return Action.reply_text(f"AI 提示词构建失败：{error}")
    if isinstance(error, AiChatTimeoutError):
        return Action.reply_text(
            f"AI 回复超时（当前超时 {int(services.ai_config.timeout_seconds)} 秒），"
            "请稍后重试或降低 max_tokens。"
        )
    if isinstance(error, AiChatFailedError):
        return Action.reply_text(f"AI 回复失败：{error}")
    if isinstance(error, AiEmptyReplyError):
        return Action.reply_text("AI 没有返回可发送内容，请稍后重试。")

    _log.warning("未知 AI 运行时错误：%s", error)
    return Action.reply_text(f"AI 回复失败：{error}")
