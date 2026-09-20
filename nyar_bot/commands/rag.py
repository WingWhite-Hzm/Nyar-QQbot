import re
from collections.abc import Awaitable
from dataclasses import replace

from nyar_bot.ai.chat_service import build_ai_reply_action
from nyar_bot.ai.rag_rollout import RAG_REQUEST_EXPLICIT
from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices


RAG_COMMAND_PATTERN = re.compile(r"^[./]rag(?:\s+|$)", re.IGNORECASE)


def handle_rag_command(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | Awaitable[list[Action]] | None:
    """显式文件 RAG 入口；只在 explicit/auto 发布阶段执行。"""
    query = _extract_rag_query(context)
    if query is None:
        return None
    if not query:
        return [Action.reply_text(services.reply_templates.render("rag.usage"))]
    config = services.ai_config
    if not config.enabled:
        return [Action.reply_text(services.reply_templates.render("ai.disabled"))]
    if config.backend == "dsh":
        return [Action.reply_text(services.reply_templates.render("rag.disabled"))]
    if not config.rag_enabled or config.rag_prompt_chars <= 0:
        return [Action.reply_text(services.reply_templates.render("rag.disabled"))]
    if config.rag_activation_mode not in {"explicit", "auto"}:
        return [
            Action.reply_text(
                services.reply_templates.render(
                    "rag.mode_unavailable",
                    mode=config.rag_activation_mode,
                )
            )
        ]
    if config.backend != "llama_cpp" and not config.rag_allow_external_api:
        return [
            Action.reply_text(
                services.reply_templates.render("rag.external_api_blocked")
            )
        ]

    async def build_reply() -> list[Action]:
        query_context = replace(
            context,
            event_type="rag_explicit_query",
            content=query,
            clean_content=query,
        )
        action = await build_ai_reply_action(
            query_context,
            services,
            allow_file_rag=True,
            rag_request_kind=RAG_REQUEST_EXPLICIT,
        )
        return [] if action.type == "none" else [action]

    return build_reply()


def _extract_rag_query(context: MessageContext) -> str | None:
    content = context.clean_content.strip()
    if not RAG_COMMAND_PATTERN.match(content):
        return None
    return RAG_COMMAND_PATTERN.sub("", content, count=1).strip()
