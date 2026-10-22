import logging

from nyar_bot.ai.dsh_gateway_client import (
    DshGatewayClient,
    DshGatewayConfigurationError,
    DshGatewayError,
    DshGatewayProtocolError,
    DshGatewayRequestError,
    DshGatewayTimeoutError,
    DshGatewayUnavailableError,
)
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
from nyar_bot.ai.rag_rollout import RAG_REQUEST_AUTOMATIC, RAG_REQUEST_PROACTIVE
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

    if services.ai_config.backend == "dsh":
        if rag_request_kind == RAG_REQUEST_PROACTIVE:
            return Action.none()
        return await _build_dsh_reply_action(
            context,
            services,
            suppress_errors=suppress_errors,
        )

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


async def _build_dsh_reply_action(
    context: MessageContext,
    services: CommandServices,
    *,
    suppress_errors: bool,
) -> Action:
    client = services.dsh_gateway_client
    if client is None:
        client = DshGatewayClient.from_ai_config(services.ai_config)
    try:
        result = await client.generate_reply(
            context,
            display_name=display_name_for(context, services),
        )
    except DshGatewayError as error:
        _log.warning(
            "event=dsh_bot_request_failed category=%s",
            _dsh_error_category(error),
        )
        if suppress_errors:
            return Action.none()
        return dsh_error_action(error, services)
    return Action.reply_text(
        result.text,
        delivery_action_id=result.action_id,
        expires_at=result.expires_at,
    )


def display_name_for(context: MessageContext, services: CommandServices) -> str:
    recorder = services.message_recorder
    if recorder is None:
        return ""
    try:
        info = recorder.get_display_name_info(context)
    except Exception:
        return ""
    if not isinstance(info, dict):
        return ""
    return str(info.get("display_name", "")).strip()


def dsh_error_action(error: DshGatewayError, services: CommandServices) -> Action:
    if isinstance(error, DshGatewayTimeoutError):
        return Action.reply_text(
            services.reply_templates.render(
                "ai.timeout",
                timeout_seconds=int(services.ai_config.timeout_seconds),
                error=error,
            )
        )
    if isinstance(error, (DshGatewayConfigurationError, DshGatewayUnavailableError)):
        return Action.reply_text(
            services.reply_templates.render("ai.server_unavailable", error=error)
        )
    if isinstance(error, DshGatewayRequestError):
        if error.code in {
            "not_ready",
            "queue_full",
            "dsh_unavailable",
            "storage_unavailable",
            "http_502",
            "http_503",
            "http_504",
        }:
            return Action.reply_text(
                services.reply_templates.render("ai.server_unavailable", error=error)
            )
        if error.code == "empty_response":
            return Action.reply_text(services.reply_templates.render("ai.empty_reply"))
    if isinstance(error, DshGatewayProtocolError):
        _log.warning("DSH gateway 协议校验失败：%s", error)
    return Action.reply_text(services.reply_templates.render("ai.failed", error=error))


def _dsh_error_category(error: DshGatewayError) -> str:
    if isinstance(error, DshGatewayRequestError):
        return error.code
    if isinstance(error, DshGatewayConfigurationError):
        return "configuration"
    if isinstance(error, DshGatewayTimeoutError):
        return "timeout"
    if isinstance(error, DshGatewayUnavailableError):
        return "unavailable"
    if isinstance(error, DshGatewayProtocolError):
        return "protocol"
    return "unknown"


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
