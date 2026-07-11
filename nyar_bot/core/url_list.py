from pathlib import Path
from urllib.parse import urlparse


class UrlListError(Exception):
    """URL 清单无法读取或包含无效内容。"""


def load_http_url_list(
    file_path: str | Path,
    *,
    description: str,
    allow_missing: bool = False,
    allow_empty: bool = False,
) -> list[str]:
    """读取 HTTP URL 清单；忽略空行和注释，重复行保留为随机权重。"""
    path = Path(file_path)
    if not path.exists():
        if allow_missing:
            return []
        raise UrlListError(f"{description}不存在：{path}")

    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise UrlListError(f"{description}读取失败：{path}") from error

    urls: list[str] = []
    for line_number, line in enumerate(lines, start=1):
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise UrlListError(f"第 {line_number} 行不是有效的 HTTP 图片 URL")
        urls.append(value)

    if not urls and not allow_empty:
        raise UrlListError(f"{description}为空：{path}")
    return urls
