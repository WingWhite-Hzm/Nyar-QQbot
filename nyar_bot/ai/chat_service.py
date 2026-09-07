import logging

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
from nyar_bot.ai.rag_rollout import RAG_REQUEST_AUTOMATIC
from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices


_log = logging.getLogger(__name__)


async def build_ai_reply_action(
    context: MessageContext,
    services: CommandServices,
    *,
    suppress_busy: bool = False,
    suppress_errors: bool = False,
    allow_file_rag: bool = True,
    rag_request_kind: str = RAG_REQUEST_AUTOMATIC,
) -> Action:
    """为被动触发的聊天消息生成 AI 回复动作。"""
    if not services.ai_config.enabled:
        return Action.reply_text(
            services.reply_templates.render("ai.disabled")
        )

    prompt = context.clean_content.strip()
    if not prompt:
        return Action.none()

    runtime = _runtime_from_services(services)
    try:
        result = await _chat_with_task_status_async(
            runtime,
            context,
            prompt,
            services,
            allow_file_rag=allow_file_rag,
            rag_request_kind=rag_request_kind,
        )
    except AiTaskBusyError as error:
        if suppress_busy:
            return Action.none()
        return _task_busy_action(error, services)
    except AiRuntimeError as error:
        if suppress_errors:
            _log.warning("AI 回复被静默跳过：%s", error)
            return Action.none()
        return _runtime_error_action(error, services)

    return Action.reply_text(result.reply)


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


async def _chat_with_task_status_async(
    runtime: AiRuntime,
    context: MessageContext,
    prompt: str,
    services: CommandServices,
    *,
    allow_file_rag: bool,
    rag_request_kind: str,
):
    task_manager = services.ai_task_manager
    if task_manager is None:
        return await runtime.chat_async(
            context,
            prompt,
            allow_file_rag=allow_file_rag,
            rag_request_kind=rag_request_kind,
        )

    ticket = task_manager.begin(
        context,
        timeout_seconds=services.ai_config.timeout_seconds,
    )
    try:
        return await runtime.chat_async(
            context,
            prompt,
            allow_file_rag=allow_file_rag,
            rag_request_kind=rag_request_kind,
        )
    finally:
        task_manager.finish(ticket)


def _task_busy_action(error: AiTaskBusyError, services: CommandServices) -> Action:
    status = error.status
    if status.is_timeout_reached():
        return Action.reply_text(
            services.reply_templates.render(
                "ai.busy.timeout",
                elapsed_seconds=status.elapsed_seconds(),
                timeout_seconds=status.timeout_seconds,
            )
        )
    return Action.reply_text(
        services.reply_templates.render(
            "ai.busy",
            elapsed_seconds=status.elapsed_seconds(),
            timeout_seconds=status.timeout_seconds,
        )
    )


def _runtime_error_action(error: AiRuntimeError, services: CommandServices) -> Action:
    if isinstance(error, AiServerUnavailableError):
        return Action.reply_text(
            services.reply_templates.render(
                "ai.server_unavailable",
                error=error,
            )
        )
    if isinstance(error, AiNoModelsError):
        return Action.reply_text(
            services.reply_templates.render("ai.no_models")
        )
    if isinstance(error, AiPromptBuildRuntimeError):
        return Action.reply_text(
            services.reply_templates.render("ai.prompt_error", error=error)
        )
    if isinstance(error, AiChatTimeoutError):
        return Action.reply_text(
            services.reply_templates.render(
                "ai.timeout",
                timeout_seconds=int(services.ai_config.timeout_seconds),
                error=error,
            )
        )
    if isinstance(error, AiChatFailedError):
        return Action.reply_text(
            services.reply_templates.render("ai.failed", error=error)
        )
    if isinstance(error, AiEmptyReplyError):
        return Action.reply_text(services.reply_templates.render("ai.empty_reply"))

    _log.warning("未知 AI 运行时错误：%s", error)
    return Action.reply_text(
        services.reply_templates.render("ai.failed", error=error)
    )
