from __future__ import annotations

from typing import Callable

import botpy

from nyar_bot.bot import NyarClient
from nyar_bot.config import AppConfig


def run_bot(
    config: AppConfig,
    *,
    client_factory: Callable[..., NyarClient] = NyarClient,
    intents_factory: Callable[..., object] = botpy.Intents,
) -> None:
    """Start only QQBot; model and gateway processes belong to explicit launchers."""
    # 订阅 QQ 单聊与群消息；群全量消息解析器在客户端登录后补充安装。
    intents = intents_factory(public_messages=True)
    client = client_factory(
        intents=intents,
        admin_openid=config.admin_openid,
        ai_config=config.ai,
        timeout=config.qq_http_timeout_seconds,
    )
    client.run(
        appid=config.appid,
        secret=config.secret,
    )
