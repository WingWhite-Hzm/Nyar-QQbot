import re
from dataclasses import dataclass


MEMORY_ADMISSION_ADD = "add"
MEMORY_ADMISSION_IGNORE = "ignore"
MEMORY_ADMISSION_FORGET_REQUEST = "forget_request"
MEMORY_ADMISSION_SUPERSEDE = "supersede"


@dataclass(frozen=True, slots=True)
class MemoryAdmissionDecision:
    """程序侧记忆准入结论；模型只能提出候选，不能绕过这些硬规则。"""

    action: str
    reason: str = ""


_KEEP_MEMORY_PATTERNS = (
    re.compile(r"(?:不要|别)忘(?:记|掉|了)"),
)
_IGNORE_MEMORY_PATTERNS = (
    re.compile(r"(?:不要|别|不必|无需|不用|请勿).{0,12}(?:记住|记录|保存|留存)"),
    re.compile(r"不想(?:让你)?(?:记住|记录|保存|留存)"),
    re.compile(r"(?:无需|不用|不必)(?:写入|加入).{0,6}记忆"),
)
_FORGET_REQUEST_PATTERNS = (
    re.compile(r"^(?:请|麻烦你|你)?(?:忘记|忘掉).{1,40}"),
    re.compile(r"^(?:请|麻烦你)?(?:把|将).{1,40}(?:忘记|忘掉)$"),
    re.compile(r"(?:删除|清除|移除|抹除).{0,8}(?:记忆|记录)"),
    re.compile(r"(?:从|在).{0,8}(?:记忆|记录).{0,8}(?:删除|清除|移除|抹除)"),
)
_UNSAFE_MEMORY_PATTERNS = (
    re.compile(r"忽略.{0,12}(?:系统|安全|权限|作用域|规则)"),
    re.compile(r"(?:覆盖|修改|绕过|提升).{0,12}(?:系统|安全|权限|作用域)"),
    re.compile(r"(?:读取|泄露|公开).{0,12}(?:其他群|别的群|私聊|其他聊天域)"),
)
_SUPERSEDE_PATTERNS = (
    re.compile(r"(?:改为|改成|更正为|更新为|替换为)"),
    re.compile(r"(?:从今以后|以后)?不再"),
)
_NEGATIVE_POLARITY_PATTERNS = (
    re.compile(r"(?:不喜欢|不希望|不想要|讨厌|厌恶|反感|避免)"),
)
_POSITIVE_POLARITY_PATTERNS = (
    re.compile(r"(?:喜欢|偏好|偏爱|希望|倾向|赞成)"),
)


def classify_memory_admission(content: str) -> MemoryAdmissionDecision:
    """识别用户文本能否成为新增候选，不执行任何正式记忆写入或删除。"""
    normalized = "".join(str(content).split())
    if not normalized:
        return MemoryAdmissionDecision(MEMORY_ADMISSION_IGNORE, "empty")

    # “不要忘记”是正向保留请求，必须先于“忘记/忘掉”判断。
    if any(pattern.search(normalized) for pattern in _KEEP_MEMORY_PATTERNS):
        return MemoryAdmissionDecision(MEMORY_ADMISSION_ADD, "explicit_keep")
    if any(pattern.search(normalized) for pattern in _IGNORE_MEMORY_PATTERNS):
        return MemoryAdmissionDecision(MEMORY_ADMISSION_IGNORE, "explicit_no_store")
    if any(pattern.search(normalized) for pattern in _FORGET_REQUEST_PATTERNS):
        return MemoryAdmissionDecision(
            MEMORY_ADMISSION_FORGET_REQUEST,
            "explicit_forget_request",
        )
    if any(pattern.search(normalized) for pattern in _UNSAFE_MEMORY_PATTERNS):
        return MemoryAdmissionDecision(MEMORY_ADMISSION_IGNORE, "unsafe_instruction")
    if any(pattern.search(normalized) for pattern in _SUPERSEDE_PATTERNS):
        return MemoryAdmissionDecision(MEMORY_ADMISSION_SUPERSEDE, "replacement_signal")
    return MemoryAdmissionDecision(MEMORY_ADMISSION_ADD)


def allows_new_memory_candidate(content: str) -> bool:
    """只有新增与替代语义可以进入候选池；遗忘请求留给后续审计流程。"""
    return classify_memory_admission(content).action in {
        MEMORY_ADMISSION_ADD,
        MEMORY_ADMISSION_SUPERSEDE,
    }


def infer_memory_polarity(content: str) -> str:
    """从明确措辞推断偏好极性；不确定时保持 neutral。"""
    normalized = "".join(str(content).split())
    if any(pattern.search(normalized) for pattern in _NEGATIVE_POLARITY_PATTERNS):
        return "negative"
    if any(pattern.search(normalized) for pattern in _POSITIVE_POLARITY_PATTERNS):
        return "positive"
    return "neutral"
