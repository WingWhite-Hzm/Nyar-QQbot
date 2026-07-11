import random
import re
from pathlib import Path

from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.services import CommandServices
from nyar_bot.core.url_list import UrlListError, load_http_url_list


PICTURE_COMMAND_PATTERN = re.compile(r"^[./]?pic(?=$|\s)\s*(.*)$", re.IGNORECASE)
DEFAULT_PICTURE_URLS_PATH = Path("resources/picture_urls.txt")


class PictureError(Exception):
    pass


def handle_picture_command(
    context: MessageContext,
    services: CommandServices,
) -> list[Action] | None:
    content = context.clean_content.strip()
    match = PICTURE_COMMAND_PATTERN.match(content)
    if not match:
        return None

    if match.group(1).strip():
        return [Action.reply_text(services.reply_templates.render("picture.usage"))]

    try:
        image_url = random.choice(load_picture_urls())
    except PictureError as error:
        return [
            Action.reply_text(
                services.reply_templates.render("picture.failed", error=error)
            )
        ]

    name = services.reply_templates.render("common.user_name")
    if services.message_recorder is not None:
        name = services.message_recorder.get_display_name(context)

    text = services.reply_templates.render(
        "picture.random",
        name=name,
        image_url=image_url,
    ).rstrip()
    return [Action.send_image(text, image_url)]


def load_picture_urls(file_path: str | Path | None = None) -> list[str]:
    """读取本地图片 URL 清单；空行和 # 注释会被忽略，重复行保留为随机权重。"""
    path = Path(file_path or DEFAULT_PICTURE_URLS_PATH)
    try:
        return load_http_url_list(path, description="图片 URL 文件")
    except UrlListError as error:
        raise PictureError(str(error)) from error
