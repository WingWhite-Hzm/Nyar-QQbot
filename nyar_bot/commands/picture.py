import random
import re
from pathlib import Path

from nyar_bot.core.action import Action
from nyar_bot.core.context import MessageContext
from nyar_bot.core.image_files import LocalImageListError, load_local_image_paths
from nyar_bot.core.services import CommandServices


PICTURE_COMMAND_PATTERN = re.compile(r"^[./]?pic(?=$|\s)\s*(.*)$", re.IGNORECASE)
DEFAULT_PICTURE_DIRECTORY = Path("asset/picture")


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
        image_path = random.choice(load_picture_paths())
    except PictureError as error:
        return [
            Action.reply_text(
                services.reply_templates.render("picture.failed", error=error)
            )
        ]

    name = services.reply_templates.render("common.user_name")
    if services.message_recorder is not None:
        name = services.message_recorder.get_reply_display_name(context)

    text = services.reply_templates.render(
        "picture.random",
        name=name,
        image_path=image_path,
        file_name=Path(image_path).name,
        image_url="",
    ).rstrip()
    return [Action.send_local_image(text, image_path)]


def load_picture_paths(directory: str | Path | None = None) -> list[str]:
    """读取 .pic 使用的本地图片目录。"""
    path = Path(directory or DEFAULT_PICTURE_DIRECTORY)
    try:
        return load_local_image_paths(path, description="图片资源目录")
    except LocalImageListError as error:
        raise PictureError(str(error)) from error
