import random
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices


JRRP_COMMAND_PATTERN = re.compile(r"^[./]?jrrp(?=$|\s)\s*(.*)$", re.IGNORECASE)
DEFAULT_JRRP_IMAGE_URLS_PATH = Path("resources/jrrp_picture_urls.txt")


class JrrpError(Exception):
    pass


def handle_jrrp_command(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    content = context.clean_content.strip()
    match = JRRP_COMMAND_PATTERN.match(content)
    if not match:
        return None

    if match.group(1).strip():
        return [Action.reply_text(services.reply_templates.render("jrrp.usage"))]

    try:
        result, is_repeat = _get_or_draw_today_result(context, services)
    except (JrrpError, ValueError) as error:
        return [
            Action.reply_text(
                services.reply_templates.render("jrrp.failed", error=error)
            )
        ]

    name = _display_name(context, services)
    text = _format_jrrp_reply(result, is_repeat, name, services)
    image_url = str(result.get("image_url", "")).strip()
    if image_url:
        return [Action.send_image(text, image_url)]
    return [Action.reply_text(text)]


def _get_or_draw_today_result(
    context: MessageContext,
    services: CommandServices,
) -> tuple[dict, bool]:
    if services.message_recorder is None:
        raise JrrpError("消息记录器尚未初始化，无法保存今日人品")

    today = _today()
    user_store = services.message_recorder.user_store
    user = user_store.ensure_user(context.user_id)
    if str(user.get("last_sign_date", "")) == today:
        return _sign_result_from_user(user), True

    rng = random.Random()
    luck = rng.randint(1, 100)
    image_url = _draw_image_url(load_jrrp_image_urls(), rng)
    user = user_store.update_sign(context.user_id, today, luck, image_url)
    return _sign_result_from_user(user), False


def _sign_result_from_user(user: dict) -> dict:
    return {
        "date": str(user.get("last_sign_date", "")),
        "luck": int(user.get("luck", 0)),
        "image_url": str(user.get("last_sign_image_url", "")).strip(),
    }


def load_jrrp_image_urls(file_path: str | Path | None = None) -> list[str]:
    """读取 .jrrp 抽签图片 URL；目前允许文件不存在或为空，等待后续补充图片。"""
    path = Path(file_path or DEFAULT_JRRP_IMAGE_URLS_PATH)
    if not path.exists():
        return []

    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise JrrpError(f"抽签图片 URL 文件读取失败：{path}") from error

    urls: list[str] = []
    for line_number, line in enumerate(lines, start=1):
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        if not _is_http_url(value):
            raise JrrpError(f"第 {line_number} 行不是有效的 HTTP 图片 URL")
        urls.append(value)
    return urls


def _draw_image_url(image_urls: list[str], rng: random.Random) -> str:
    if not image_urls:
        return ""
    return str(rng.choice(image_urls)).strip()


def _format_jrrp_reply(
    result: dict,
    is_repeat: bool,
    name: str,
    services: CommandServices,
) -> str:
    image_url = str(result.get("image_url", "")).strip()
    image_status = services.reply_templates.render(
        "jrrp.image_attached" if image_url else "jrrp.image_unavailable"
    )
    template_key = "jrrp.repeat" if is_repeat else "jrrp.draw"
    text = services.reply_templates.render(
        template_key,
        name=name,
        date=str(result.get("date", "")),
        luck=int(result.get("luck", 0)),
        image_url=image_url,
        image_status=image_status,
    ).rstrip()
    if text:
        return text
    return services.reply_templates.render(
        "jrrp.fallback",
        name=name,
        luck=int(result.get("luck", 0)),
        date=str(result.get("date", "")),
        image_url=image_url,
        image_status=image_status,
    )


def _display_name(context: MessageContext, services: CommandServices) -> str:
    if services.message_recorder is None:
        return services.reply_templates.render("common.user_name")
    return services.message_recorder.get_display_name(context)


def _today() -> str:
    return datetime.now().astimezone().date().isoformat()


def _is_http_url(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)
