from collections.abc import Iterable


ATTRIBUTE_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("力量", "str"),
    ("敏捷", "dex"),
    ("意志", "pow"),
    ("体质", "con"),
    ("外貌", "app"),
    ("教育", "edu"),
    ("体型", "siz"),
    ("智力", "灵感", "int"),
    ("理智", "san", "san值", "理智值"),
    ("幸运", "运气"),
    ("魔法", "mp"),
    ("体力", "hp"),
    ("信用评级", "信用", "信誉"),
    ("克苏鲁神话", "克苏鲁", "cm"),
    ("计算机使用", "计算机", "电脑"),
    ("驾驶", "汽车", "汽车驾驶"),
    ("图书馆使用", "图书馆"),
    ("开锁", "撬锁", "锁匠"),
    ("操作重型机械", "重型操作", "重型机械", "重型"),
)


ALIAS_TO_CANONICAL: dict[str, str] = {
    alias.casefold(): aliases[0]
    for aliases in ATTRIBUTE_ALIAS_GROUPS
    for alias in aliases
}
CANONICAL_TO_ALIASES: dict[str, tuple[str, ...]] = {
    aliases[0].casefold(): aliases
    for aliases in ATTRIBUTE_ALIAS_GROUPS
}


def canonical_attribute_name(name: str) -> str:
    """将 COC7 常见同义属性名归一到主名；未知属性保留原名。"""
    stripped_name = str(name).strip()
    return ALIAS_TO_CANONICAL.get(stripped_name.casefold(), stripped_name)


def canonicalize_attribute_items(
    items: Iterable[tuple[str, int]],
) -> dict[str, int]:
    """合并同义属性；同一组多次出现时以后出现的值为准。"""
    attributes: dict[str, int] = {}
    for name, value in items:
        attributes[canonical_attribute_name(name)] = int(value)
    return attributes


def find_attribute(
    attributes: dict[str, int],
    requested_name: str,
) -> tuple[str, int] | None:
    """按主名或任意同义名查找属性。"""
    requested_canonical_name = canonical_attribute_name(requested_name).casefold()
    for saved_name, value in attributes.items():
        saved_canonical_name = canonical_attribute_name(saved_name).casefold()
        if saved_canonical_name == requested_canonical_name:
            return canonical_attribute_name(saved_name), int(value)
    return None


def build_attribute_lookup(attributes: dict[str, int]) -> dict[str, tuple[str, int]]:
    """为骰点表达式构建包含同义名的属性查找表。"""
    lookup: dict[str, tuple[str, int]] = {}
    for saved_name, value in attributes.items():
        canonical_name = canonical_attribute_name(saved_name)
        aliases = CANONICAL_TO_ALIASES.get(canonical_name.casefold(), (canonical_name,))
        for alias in aliases:
            lookup[alias.casefold()] = (canonical_name, int(value))
        lookup[str(saved_name).strip().casefold()] = (canonical_name, int(value))
    return lookup
