from pathlib import Path


SUPPORTED_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}


class LocalImageListError(Exception):
    """本地图片目录无法读取或没有可用图片。"""


def load_local_image_paths(
    directory: str | Path,
    *,
    description: str,
    allow_missing: bool = False,
    allow_empty: bool = False,
) -> list[str]:
    """按文件名排序读取本地图片路径。"""
    path = Path(directory)
    if not path.exists():
        if allow_missing:
            return []
        raise LocalImageListError(f"{description}不存在：{path}")
    if not path.is_dir():
        raise LocalImageListError(f"{description}不是目录：{path}")

    try:
        image_paths = sorted(
            child
            for child in path.iterdir()
            if child.is_file() and child.suffix.lower() in SUPPORTED_IMAGE_SUFFIXES
        )
    except OSError as error:
        raise LocalImageListError(f"{description}读取失败：{path}") from error

    if not image_paths and not allow_empty:
        raise LocalImageListError(f"{description}中没有支持的图片：{path}")
    return [str(image_path) for image_path in image_paths]
