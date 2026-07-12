import json
import re
from collections.abc import Iterable
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nyar_bot.ai.memory import (
    memory_scope_keys_from_record,
    primary_memory_scope_key_from_record,
    render_memory_records,
)
from nyar_bot.ai.memory_repository import LongTermMemoryCandidate
from nyar_bot.ai.model_api_client import (
    ChatMessage,
    ModelApiChatConfig,
    ModelApiClient,
    ModelApiError,
)
from nyar_bot.config import AiConfig


DEFAULT_MODEL_EXTRACTION_PROMPT_CHARS = 6000
DEFAULT_MODEL_EXTRACTION_MAX_CANDIDATES = 8
DEFAULT_MODEL_EXTRACTION_MAX_SUMMARY_CHARS = 1200
DEFAULT_MODEL_EXTRACTION_TEMPERATURE = 0.1
DEFAULT_MODEL_EXTRACTION_MAX_TOKENS = 700
_ALLOWED_VISIBILITIES = {"local", "private_only"}
_DEFAULT_MEMORY_EXTRACTION_TEMPLATE = """请整理以下 QQ 聊天感觉记忆。只输出 JSON，不要输出 Markdown。

JSON 格式：
{
  "summary": "对当前会话的简短摘要",
  "candidates": [
    {
      "scope_key": "只能从可用作用域中选择",
      "content": "可长期保存的事实、偏好、设定或约定",
      "category": "group_preference|user_preference|group_setting|private_note|long_term_note",
      "tags": ["短标签"],
      "visibility": "local|private_only",
      "importance": 1.0
    }
  ]
}

规则：
- 不要保存骰点结果、闲聊废话、临时命令输出。
- 不要编造未出现的信息。
- 候选只能是待审核建议，不要写入数据库。
- 最多输出 {{max_candidates}} 条候选；没有合适候选时 candidates 返回空数组。

可用作用域：
{{allowed_scope_keys}}

感觉记忆：
{{memory_records}}"""


class ModelMemoryExtractionError(Exception):
    """模型辅助记忆整理失败；后台整理会捕获后退回本地规则。"""


@dataclass(frozen=True, slots=True)
class ModelMemoryExtractionResult:
    """模型整理出的摘要和候选；候选仍需后续程序规则审核。"""

    summary: str = ""
    candidates: tuple[LongTermMemoryCandidate, ...] = ()


class ModelMemoryExtractor:
    """调用模型生成短时摘要和长时记忆候选。"""

    def __init__(
        self,
        *,
        config: AiConfig,
        client: Any = None,
        task_lock: Any = None,
    ):
        self.config = config
        self.client = client or ModelApiClient(ModelApiChatConfig.from_ai_config(config))
        self.task_lock = task_lock

    def extract(self, records: list[dict[str, Any]]) -> ModelMemoryExtractionResult:
        if not records:
            return ModelMemoryExtractionResult()

        messages = build_memory_extraction_messages(
            records,
            prompt_max_chars=self.config.memory_model_extraction_prompt_chars,
            prompt_template=self._load_prompt_template(),
            max_candidates=self.config.memory_model_extraction_max_candidates,
        )
        with self._task_guard():
            try:
                raw_reply = self.client.chat(
                    messages,
                    temperature=self.config.memory_model_extraction_temperature,
                    max_tokens=self.config.memory_model_extraction_max_tokens,
                )
            except ModelApiError as error:
                raise ModelMemoryExtractionError(str(error)) from error

        return parse_memory_extraction_reply(
            raw_reply,
            records=records,
            max_candidates=self.config.memory_model_extraction_max_candidates,
            summary_max_chars=self.config.short_term_memory_summary_max_chars,
        )

    def _task_guard(self):
        if self.task_lock is None:
            return nullcontext()
        return self.task_lock

    def _load_prompt_template(self) -> str:
        return load_memory_extraction_prompt_template(
            self.config.memory_model_extraction_prompt_path
        )


def build_memory_extraction_messages(
    records: list[dict[str, Any]],
    *,
    prompt_max_chars: int = DEFAULT_MODEL_EXTRACTION_PROMPT_CHARS,
    prompt_template: str = "",
    max_candidates: int = DEFAULT_MODEL_EXTRACTION_MAX_CANDIDATES,
) -> list[ChatMessage]:
    """构建后台记忆整理 prompt；要求模型只返回 JSON。"""
    allowed_scope_keys = _allowed_scope_keys(records)
    rendered_records = render_memory_records(
        records,
        max_chars=prompt_max_chars,
    )
    scope_text = "\n".join(f"- {scope_key}" for scope_key in allowed_scope_keys)
    user_prompt = render_memory_extraction_prompt_template(
        prompt_template or _DEFAULT_MEMORY_EXTRACTION_TEMPLATE,
        allowed_scope_keys=scope_text or "- 无",
        memory_records=rendered_records,
        max_candidates=max_candidates,
    )
    return [
        ChatMessage(
            "system",
            "你是 QQ 跑团骰娘的后台记忆整理器。你只做摘要和候选提取，只返回合法 JSON。",
        ),
        ChatMessage("user", user_prompt),
    ]


def load_memory_extraction_prompt_template(file_path: str) -> str:
    """读取模型记忆整理模板；未配置或文件缺失时使用内置模板。"""
    normalized_path = str(file_path).strip()
    if not normalized_path:
        return _DEFAULT_MEMORY_EXTRACTION_TEMPLATE

    path = Path(normalized_path)
    if not path.exists():
        return _DEFAULT_MEMORY_EXTRACTION_TEMPLATE

    try:
        content = path.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise ModelMemoryExtractionError(f"无法读取模型记忆整理提示词：{path}") from error
    return content or _DEFAULT_MEMORY_EXTRACTION_TEMPLATE


def render_memory_extraction_prompt_template(
    template: str,
    *,
    allowed_scope_keys: str,
    memory_records: str,
    max_candidates: int,
) -> str:
    """渲染外部模板；使用双花括号占位，避免影响 JSON 示例。"""
    return (
        template.replace("{{allowed_scope_keys}}", allowed_scope_keys)
        .replace("{{memory_records}}", memory_records)
        .replace("{{max_candidates}}", str(max_candidates))
    )


def parse_memory_extraction_reply(
    reply: str,
    *,
    records: list[dict[str, Any]],
    max_candidates: int = DEFAULT_MODEL_EXTRACTION_MAX_CANDIDATES,
    summary_max_chars: int = DEFAULT_MODEL_EXTRACTION_MAX_SUMMARY_CHARS,
) -> ModelMemoryExtractionResult:
    """解析模型 JSON 输出，并把候选限制在当前批次允许的作用域内。"""
    data = _loads_json_object(reply)
    summary = _trim_text(str(data.get("summary", "")), summary_max_chars)
    raw_candidates = data.get("candidates", [])
    if not isinstance(raw_candidates, list):
        raw_candidates = []

    allowed_scope_keys = set(_allowed_scope_keys(records))
    fallback_scope_key = _fallback_scope_key(records)
    source_scope_key = fallback_scope_key
    candidates: list[LongTermMemoryCandidate] = []
    seen_keys: set[tuple[str, str]] = set()
    for index, raw_candidate in enumerate(raw_candidates[:max_candidates]):
        if not isinstance(raw_candidate, dict):
            continue
        candidate = _candidate_from_model_mapping(
            raw_candidate,
            allowed_scope_keys=allowed_scope_keys,
            fallback_scope_key=fallback_scope_key,
            source_scope_key=source_scope_key,
            source_index=index,
            records=records,
        )
        if candidate is None:
            continue
        unique_key = (candidate.scope_key, candidate.content)
        if unique_key in seen_keys:
            continue
        seen_keys.add(unique_key)
        candidates.append(candidate)

    return ModelMemoryExtractionResult(
        summary=summary,
        candidates=tuple(candidates),
    )


def _candidate_from_model_mapping(
    raw_candidate: dict[str, Any],
    *,
    allowed_scope_keys: set[str],
    fallback_scope_key: str,
    source_scope_key: str,
    source_index: int,
    records: list[dict[str, Any]],
) -> LongTermMemoryCandidate | None:
    content = str(raw_candidate.get("content", "")).strip()
    if not content:
        return None

    scope_key = str(raw_candidate.get("scope_key", "")).strip() or fallback_scope_key
    if scope_key not in allowed_scope_keys:
        return None

    visibility = str(raw_candidate.get("visibility", "local")).strip() or "local"
    if visibility not in _ALLOWED_VISIBILITIES:
        visibility = "local"
    if scope_key.startswith("private:user:"):
        visibility = "private_only"
    elif visibility == "private_only":
        visibility = "local"

    return LongTermMemoryCandidate(
        scope_key=scope_key,
        content=content,
        category=str(raw_candidate.get("category", "")).strip() or "long_term_note",
        tags=tuple(_normalize_tags(raw_candidate.get("tags", []))),
        visibility=visibility,
        importance=_normalize_importance(raw_candidate.get("importance", 1.0)),
        source_type="model_memory_extraction",
        source_key=f"model:{_records_hash(records)}:{source_index}",
        source_scope_key=source_scope_key,
    )


def _loads_json_object(reply: str) -> dict[str, Any]:
    raw_text = str(reply).strip()
    if not raw_text:
        raise ModelMemoryExtractionError("模型记忆整理返回为空")

    match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw_text, re.DOTALL)
    if match is not None:
        raw_text = match.group(1).strip()
    elif not raw_text.startswith("{"):
        start = raw_text.find("{")
        end = raw_text.rfind("}")
        if start >= 0 and end > start:
            raw_text = raw_text[start : end + 1]

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as error:
        raise ModelMemoryExtractionError("模型记忆整理返回的不是合法 JSON") from error
    if not isinstance(data, dict):
        raise ModelMemoryExtractionError("模型记忆整理 JSON 根对象必须是字典")
    return data


def _allowed_scope_keys(records: list[dict[str, Any]]) -> tuple[str, ...]:
    keys: list[str] = []
    for record in records:
        keys.extend(memory_scope_keys_from_record(record))
    return _unique_texts(keys)


def _fallback_scope_key(records: list[dict[str, Any]]) -> str:
    for record in records:
        scope_key = primary_memory_scope_key_from_record(record)
        if scope_key:
            return scope_key
    keys = _allowed_scope_keys(records)
    return keys[0] if keys else ""


def _normalize_tags(value: Any) -> list[str]:
    if isinstance(value, str):
        raw_tags: Iterable[Any] = value.replace(",", "|").split("|")
    elif isinstance(value, list | tuple | set):
        raw_tags = value
    else:
        raw_tags = []
    return _unique_texts(str(tag).strip() for tag in raw_tags if str(tag).strip())


def _normalize_importance(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 1.0
    return min(max(0.0, float(value)), 5.0)


def _trim_text(value: str, max_chars: int) -> str:
    text = value.strip()
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    return text[:max_chars].rstrip()


def _records_hash(records: list[dict[str, Any]]) -> str:
    payload = json.dumps(records, ensure_ascii=False, sort_keys=True)
    # 这里避免额外依赖，短哈希只用于候选来源去重。
    import hashlib

    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def _unique_texts(values: Iterable[str]) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized_value = str(value).strip()
        if not normalized_value or normalized_value in seen:
            continue
        result.append(normalized_value)
        seen.add(normalized_value)
    return tuple(result)
