from nyar_bot.prompt_resources import read_prompt
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class ConfigError(Exception):
    """配置文件缺失或内容不合法。"""


@dataclass(frozen=True, slots=True)
class AiConfig:
    """AI 调用配置；默认关闭，避免模型服务异常时影响骰娘主功能。"""

    enabled: bool = False
    backend: str = "llama_cpp"
    dsh_gateway_url: str = "http://127.0.0.1:8765"
    dsh_gateway_token_env: str = "NYAR_DSH_GATEWAY_TOKEN"
    dsh_bot_id: str = "nyar-qqbot"
    dsh_poll_interval_seconds: float = 0.25
    dsh_http_timeout_seconds: float = 10.0
    dsh_delivery_outbox_path: str = "data/dsh_bot/delivery.sqlite3"
    dsh_delivery_retry_seconds: float = 5.0
    window_reply_enabled: bool = False
    window_reply_scope_keys: tuple[str, ...] = ()
    window_reply_interval_seconds: float = 30.0
    window_reply_store_path: str = "data/dsh_bot/reply_windows.sqlite3"
    context_decision_enabled: bool = False
    context_decision_scope_keys: tuple[str, ...] = ()
    base_url: str = "http://127.0.0.1:8080/v1"
    model: str = "qwen3-8b-q4_k_m"
    api_key: str = ""
    api_key_env: str = ""
    api_key_header: str = "Authorization"
    api_key_prefix: str = "Bearer"
    check_models: bool = True
    timeout_seconds: float = 300.0
    temperature: float = 0.7
    max_tokens: int = 512
    top_p: float | None = 0.95
    top_k: int | None = 40
    min_p: float | None = 0.05
    repeat_penalty: float | None = 1.05
    prompt_context_safety_tokens: int = 768
    prompt_chars_per_token: int = 2
    prompt_memory_min_chars: int = 1200
    # 仅保留用于旧配置迁移与显式本地启动器；main.py 不再执行它。
    auto_start_server: bool = False
    server_path: str = "llama.cpp/llama-server.exe"
    model_path: str = "E:/Model/Qwen3-8B-GGUF/Qwen3-8B-Q4_K_M.gguf"
    ctx_size: int = 4096
    gpu_layers: int = 99
    reasoning: str = "off"
    reasoning_format: str = "none"
    server_startup_timeout_seconds: float = 180.0
    server_probe_timeout_seconds: float = 2.0
    server_log_path: str = "data/logs/llama-server.log"
    system_prompt_path: str = "resources/prompts/default_system.md"
    system_prompt: str = read_prompt("legacy_system_fallback.md")
    static_memory_path: str = "resources/prompts/static_memory.md"
    chat_state_path: str = "data/ai_chat/state.json"
    trigger_keywords: tuple[str, ...] = ("奈亚子",)
    proactive_reply_enabled: bool = True
    proactive_reply_interval_seconds: float = 300.0
    proactive_reply_prompt: str = read_prompt("proactive_reply.md")
    sensory_memory_path: str = "data/ai_memory/sensory_memory.json"
    sensory_memory_max_entries: int = 120
    sensory_memory_max_chars: int = 20000
    sensory_memory_prompt_entries: int = 30
    memory_collect_only_when_chat_enabled: bool = True
    short_term_memory_path: str = "data/ai_memory/short_term_memory.json"
    short_term_memory_max_entries: int = 80
    short_term_memory_max_chars: int = 16000
    short_term_memory_prompt_entries: int = 24
    short_term_memory_prompt_recent_entries: int = 4
    short_term_memory_compact_recent_entries: int = 12
    short_term_memory_summary_max_chars: int = 1200
    rolling_memory_backend: str = "json"
    long_term_memory_backend: str = "json"
    long_term_memory_path: str = "data/ai_memory/long_term_memory.json"
    long_term_memory_prompt_entries: int = 6
    long_term_memory_prompt_chars: int = 0
    long_term_memory_candidate_enabled: bool = True
    long_term_memory_candidate_path: str = "data/ai_memory/long_term_candidates.json"
    long_term_memory_auto_review_enabled: bool = False
    long_term_memory_review_batch_entries: int = 20
    long_term_memory_compaction_enabled: bool = False
    long_term_memory_compaction_max_entries_per_scope: int = 80
    long_term_memory_compaction_max_chars_per_scope: int = 12000
    long_term_memory_compaction_batch_scopes: int = 8
    memory_sqlite_path: str = "data/ai_memory/memory.sqlite3"
    memory_sqlite_timeout_seconds: float = 5.0
    rag_enabled: bool = False
    rag_allow_external_api: bool = False
    rag_proactive_enabled: bool = False
    rag_activation_mode: str = "off"
    rag_shadow_log_path: str = "data/logs/rag-shadow.jsonl"
    rag_retrieval_mode: str = "lexical"
    rag_memory_enabled: bool = False
    rag_index_path: str = "data/ai_retrieval/index.sqlite3"
    rag_sqlite_timeout_seconds: float = 5.0
    rag_embedding_model: str = "BAAI/bge-small-zh-v1.5"
    rag_embedding_dimension: int = 512
    rag_embedding_cache_path: str = "data/ai_retrieval/model_cache"
    rag_embedding_local_files_only: bool = True
    rag_embedding_threads: int = 2
    rag_embedding_batch_size: int = 32
    rag_rrf_k: int = 60
    rag_vector_max_distance: float = 0.55
    rag_prompt_entries: int = 4
    rag_prompt_chars: int = 0
    rag_max_file_bytes: int = 20 * 1024 * 1024
    rag_max_document_chars: int = 2_000_000
    rag_max_pdf_pages: int = 300
    rag_max_pdf_stream_bytes: int = 16 * 1024 * 1024
    rag_chunk_chars: int = 1200
    rag_chunk_overlap_chars: int = 150
    memory_maintenance_enabled: bool = True
    memory_maintenance_state_backend: str = "json"
    memory_maintenance_state_path: str = "data/ai_memory/maintenance_state.json"
    memory_maintenance_interval_seconds: float = 120.0
    memory_maintenance_idle_seconds: float = 60.0
    memory_maintenance_batch_entries: int = 30
    memory_maintenance_min_entries: int = 3
    memory_model_extraction_enabled: bool = False
    memory_model_extraction_prompt_path: str = "resources/prompts/memory_extraction.md"
    memory_model_extraction_prompt_chars: int = 6000
    memory_model_extraction_max_candidates: int = 8
    memory_model_extraction_temperature: float = 0.1
    memory_model_extraction_max_tokens: int = 700
    strip_reasoning: bool = True

    def __post_init__(self) -> None:
        if self.context_decision_enabled:
            if not self.window_reply_enabled or not self.context_decision_scope_keys:
                raise ConfigError("上下文决策需要消息窗口和显式聊天域名单")
            if not set(self.context_decision_scope_keys) <= set(self.window_reply_scope_keys):
                raise ConfigError("上下文决策名单必须包含在消息窗口名单中")
        if not math.isfinite(self.window_reply_interval_seconds) or self.window_reply_interval_seconds <= 0:
            raise ConfigError("window_reply_interval_seconds 必须是有限正数")
        for scope in self.window_reply_scope_keys:
            if not ((scope.startswith("group:") and scope[6:]) or
                    (scope.startswith("private:user:") and scope[13:])):
                raise ConfigError("window_reply_scope_keys 必须使用 group:<id> 或 private:user:<id>")
        if self.window_reply_enabled:
            if self.backend != "dsh" or not self.window_reply_scope_keys:
                raise ConfigError("消息窗口需要 DSH 后端和非空聊天域名单")
            if not math.isfinite(self.timeout_seconds) or self.window_reply_interval_seconds >= self.timeout_seconds:
                raise ConfigError("消息窗口检查间隔必须小于 timeout_seconds")
            path = Path(self.window_reply_store_path).expanduser().resolve()
            if path in {Path(p).expanduser().resolve() for p in
                        (self.dsh_delivery_outbox_path, self.memory_sqlite_path, self.rag_index_path)}:
                raise ConfigError("消息窗口数据库必须独立于投递、记忆和检索数据库")


@dataclass(frozen=True, slots=True)
class AppConfig:
    """机器人启动所需的配置。"""

    appid: str
    secret: str
    admin_openid: str
    qq_http_timeout_seconds: int
    ai: AiConfig


def _load_json_object(file_path: str | Path) -> dict[str, Any]:
    """读取 JSON 对象，并把底层异常转换为易理解的配置错误。"""
    path = Path(file_path)

    if not path.exists():
        raise ConfigError(f"配置文件不存在：{path}")

    try:
        with path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except json.JSONDecodeError as error:
        raise ConfigError(f"配置文件格式错误：{path}：{error}") from error
    except OSError as error:
        raise ConfigError(f"无法读取配置文件：{path}：{error}") from error

    if not isinstance(data, dict):
        raise ConfigError(f"配置文件根对象必须是字典：{path}")

    return data


def _required_string(data: dict[str, Any], field_name: str, source: str | Path) -> str:
    """读取必填字符串，并拒绝空值和其他数据类型。"""
    value = data.get(field_name)

    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"配置文件缺少有效字段：{source} -> {field_name}")

    return value.strip()


def _optional_bool(
    data: dict[str, Any],
    field_name: str,
    default: bool,
    source: str | Path,
) -> bool:
    value = data.get(field_name, default)
    if not isinstance(value, bool):
        raise ConfigError(f"配置字段必须是布尔值：{source} -> {field_name}")
    return value


def _optional_string(
    data: dict[str, Any],
    field_name: str,
    default: str,
    source: str | Path,
    *,
    allow_empty: bool = False,
) -> str:
    value = data.get(field_name, default)
    if not isinstance(value, str):
        raise ConfigError(f"配置字段必须是字符串：{source} -> {field_name}")

    normalized_value = value.strip()
    if not normalized_value and not allow_empty:
        raise ConfigError(f"配置字段不能为空：{source} -> {field_name}")
    return normalized_value


def _optional_string_tuple(
    data: dict[str, Any],
    field_name: str,
    default: tuple[str, ...],
    source: str | Path,
    *,
    allow_empty: bool = False,
) -> tuple[str, ...]:
    value = data.get(field_name, default)
    if isinstance(value, str):
        raw_items = [value]
    elif isinstance(value, list | tuple):
        raw_items = value
    else:
        raise ConfigError(f"配置字段必须是字符串列表：{source} -> {field_name}")

    normalized_items: list[str] = []
    for item in raw_items:
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(f"配置字段必须是非空字符串列表：{source} -> {field_name}")
        normalized_items.append(item.strip())

    if not normalized_items and not allow_empty:
        raise ConfigError(f"配置字段不能为空列表：{source} -> {field_name}")
    return tuple(normalized_items)


def _optional_positive_int(
    data: dict[str, Any],
    field_name: str,
    default: int,
    source: str | Path,
) -> int:
    value = data.get(field_name, default)
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ConfigError(f"配置字段必须是正整数：{source} -> {field_name}")
    return value


def _optional_non_negative_int(
    data: dict[str, Any],
    field_name: str,
    default: int,
    source: str | Path,
) -> int:
    value = data.get(field_name, default)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ConfigError(f"配置字段必须是非负整数：{source} -> {field_name}")
    return value


def _optional_positive_number(
    data: dict[str, Any],
    field_name: str,
    default: float,
    source: str | Path,
) -> float:
    value = data.get(field_name, default)
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise ConfigError(f"配置字段必须是正数：{source} -> {field_name}")
    return float(value)


def _optional_temperature(
    data: dict[str, Any],
    field_name: str,
    default: float,
    source: str | Path,
) -> float:
    value = data.get(field_name, default)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(f"配置字段必须是数字：{source} -> {field_name}")

    temperature = float(value)
    if temperature < 0 or temperature > 2:
        raise ConfigError(f"AI temperature 建议在 0 到 2 之间：{source} -> {field_name}")
    return temperature


def _optional_cosine_distance(
    data: dict[str, Any],
    field_name: str,
    default: float,
    source: str | Path,
) -> float:
    value = data.get(field_name, default)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(f"配置字段必须是数字：{source} -> {field_name}")
    distance = float(value)
    if distance <= 0 or distance > 2:
        raise ConfigError(
            f"余弦距离阈值必须大于 0 且不超过 2：{source} -> {field_name}"
        )
    return distance


def _optional_nullable_probability(
    data: dict[str, Any],
    field_name: str,
    default: float | None,
    source: str | Path,
    *,
    allow_zero: bool = False,
) -> float | None:
    value = data.get(field_name, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(f"配置字段必须是数字或 null：{source} -> {field_name}")

    probability = float(value)
    min_value = 0 if allow_zero else 0.0
    if probability > 1 or probability < min_value or (not allow_zero and probability == 0):
        range_text = "0 到 1" if allow_zero else "大于 0 且不超过 1"
        raise ConfigError(f"AI {field_name} 必须在{range_text}之间：{source} -> {field_name}")
    return probability


def _optional_nullable_non_negative_int(
    data: dict[str, Any],
    field_name: str,
    default: int | None,
    source: str | Path,
) -> int | None:
    value = data.get(field_name, default)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ConfigError(f"配置字段必须是非负整数或 null：{source} -> {field_name}")
    return value


def _optional_nullable_positive_number(
    data: dict[str, Any],
    field_name: str,
    default: float | None,
    source: str | Path,
) -> float | None:
    value = data.get(field_name, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise ConfigError(f"配置字段必须是正数或 null：{source} -> {field_name}")
    return float(value)


def _optional_choice(
    data: dict[str, Any],
    field_name: str,
    default: str,
    choices: set[str],
    source: str | Path,
) -> str:
    value = _optional_string(data, field_name, default, source)
    if value not in choices:
        options = "、".join(sorted(choices))
        raise ConfigError(f"配置字段必须是以下值之一：{source} -> {field_name}：{options}")
    return value


def _load_ai_config(settings: dict[str, Any], source: str | Path) -> AiConfig:
    """读取可选 AI 配置；未配置时使用安全默认值。"""
    raw_ai_config = settings.get("ai", {})
    if raw_ai_config is None:
        raw_ai_config = {}
    if not isinstance(raw_ai_config, dict):
        raise ConfigError(f"配置字段必须是字典：{source} -> ai")

    defaults = AiConfig()
    backend = _optional_choice(
        raw_ai_config,
        "backend",
        defaults.backend,
        {"llama_cpp", "api", "dsh"},
        source,
    )
    # llama.cpp 支持 top_k/min_p/repeat_penalty；外部 API 默认只发送更通用的 top_p，
    # 如果某个兼容服务也支持这些字段，可以在 config.json 中显式写入数值。
    llama_sampling_default = backend == "llama_cpp"

    return AiConfig(
        enabled=_optional_bool(raw_ai_config, "enabled", defaults.enabled, source),
        backend=backend,
        dsh_gateway_url=_optional_string(
            raw_ai_config,
            "dsh_gateway_url",
            defaults.dsh_gateway_url,
            source,
        ),
        dsh_gateway_token_env=_optional_string(
            raw_ai_config,
            "dsh_gateway_token_env",
            defaults.dsh_gateway_token_env,
            source,
        ),
        dsh_bot_id=_optional_string(
            raw_ai_config,
            "dsh_bot_id",
            defaults.dsh_bot_id,
            source,
        ),
        dsh_poll_interval_seconds=_optional_positive_number(
            raw_ai_config,
            "dsh_poll_interval_seconds",
            defaults.dsh_poll_interval_seconds,
            source,
        ),
        dsh_http_timeout_seconds=_optional_positive_number(
            raw_ai_config,
            "dsh_http_timeout_seconds",
            defaults.dsh_http_timeout_seconds,
            source,
        ),
        dsh_delivery_outbox_path=_optional_string(
            raw_ai_config,
            "dsh_delivery_outbox_path",
            defaults.dsh_delivery_outbox_path,
            source,
        ),
        dsh_delivery_retry_seconds=_optional_positive_number(
            raw_ai_config,
            "dsh_delivery_retry_seconds",
            defaults.dsh_delivery_retry_seconds,
            source,
        ),
        window_reply_enabled=_optional_bool(raw_ai_config, "window_reply_enabled", False, source),
        window_reply_scope_keys=_optional_string_tuple(
            raw_ai_config, "window_reply_scope_keys", (), source, allow_empty=True),
        window_reply_interval_seconds=_optional_positive_number(
            raw_ai_config, "window_reply_interval_seconds", defaults.window_reply_interval_seconds, source),
        window_reply_store_path=_optional_string(
            raw_ai_config, "window_reply_store_path", defaults.window_reply_store_path, source),
        context_decision_enabled=_optional_bool(raw_ai_config, "context_decision_enabled", False, source),
        context_decision_scope_keys=_optional_string_tuple(
            raw_ai_config, "context_decision_scope_keys", (), source, allow_empty=True),
        base_url=_optional_string(raw_ai_config, "base_url", defaults.base_url, source),
        model=_optional_string(raw_ai_config, "model", defaults.model, source),
        api_key=_optional_string(
            raw_ai_config,
            "api_key",
            defaults.api_key,
            source,
            allow_empty=True,
        ),
        api_key_env=_optional_string(
            raw_ai_config,
            "api_key_env",
            defaults.api_key_env,
            source,
            allow_empty=True,
        ),
        api_key_header=_optional_string(
            raw_ai_config,
            "api_key_header",
            defaults.api_key_header,
            source,
        ),
        api_key_prefix=_optional_string(
            raw_ai_config,
            "api_key_prefix",
            defaults.api_key_prefix,
            source,
            allow_empty=True,
        ),
        check_models=_optional_bool(
            raw_ai_config,
            "check_models",
            defaults.check_models,
            source,
        ),
        timeout_seconds=_optional_positive_number(
            raw_ai_config,
            "timeout_seconds",
            defaults.timeout_seconds,
            source,
        ),
        temperature=_optional_temperature(
            raw_ai_config,
            "temperature",
            defaults.temperature,
            source,
        ),
        max_tokens=_optional_positive_int(
            raw_ai_config,
            "max_tokens",
            defaults.max_tokens,
            source,
        ),
        top_p=_optional_nullable_probability(
            raw_ai_config,
            "top_p",
            defaults.top_p,
            source,
        ),
        top_k=_optional_nullable_non_negative_int(
            raw_ai_config,
            "top_k",
            defaults.top_k if llama_sampling_default else None,
            source,
        ),
        min_p=_optional_nullable_probability(
            raw_ai_config,
            "min_p",
            defaults.min_p if llama_sampling_default else None,
            source,
            allow_zero=True,
        ),
        repeat_penalty=_optional_nullable_positive_number(
            raw_ai_config,
            "repeat_penalty",
            defaults.repeat_penalty if llama_sampling_default else None,
            source,
        ),
        prompt_context_safety_tokens=_optional_positive_int(
            raw_ai_config,
            "prompt_context_safety_tokens",
            defaults.prompt_context_safety_tokens,
            source,
        ),
        prompt_chars_per_token=_optional_positive_int(
            raw_ai_config,
            "prompt_chars_per_token",
            defaults.prompt_chars_per_token,
            source,
        ),
        prompt_memory_min_chars=_optional_positive_int(
            raw_ai_config,
            "prompt_memory_min_chars",
            defaults.prompt_memory_min_chars,
            source,
        ),
        auto_start_server=_optional_bool(
            raw_ai_config,
            "auto_start_server",
            defaults.auto_start_server,
            source,
        ),
        server_path=_optional_string(
            raw_ai_config,
            "server_path",
            defaults.server_path,
            source,
        ),
        model_path=_optional_string(
            raw_ai_config,
            "model_path",
            defaults.model_path,
            source,
        ),
        ctx_size=_optional_positive_int(
            raw_ai_config,
            "ctx_size",
            defaults.ctx_size,
            source,
        ),
        gpu_layers=_optional_non_negative_int(
            raw_ai_config,
            "gpu_layers",
            defaults.gpu_layers,
            source,
        ),
        reasoning=_optional_choice(
            raw_ai_config,
            "reasoning",
            defaults.reasoning,
            {"on", "off", "auto"},
            source,
        ),
        reasoning_format=_optional_choice(
            raw_ai_config,
            "reasoning_format",
            defaults.reasoning_format,
            {"none", "deepseek", "deepseek-legacy"},
            source,
        ),
        server_startup_timeout_seconds=_optional_positive_number(
            raw_ai_config,
            "server_startup_timeout_seconds",
            defaults.server_startup_timeout_seconds,
            source,
        ),
        server_probe_timeout_seconds=_optional_positive_number(
            raw_ai_config,
            "server_probe_timeout_seconds",
            defaults.server_probe_timeout_seconds,
            source,
        ),
        server_log_path=_optional_string(
            raw_ai_config,
            "server_log_path",
            defaults.server_log_path,
            source,
        ),
        system_prompt_path=_optional_string(
            raw_ai_config,
            "system_prompt_path",
            defaults.system_prompt_path,
            source,
            allow_empty=True,
        ),
        system_prompt=_optional_string(
            raw_ai_config,
            "system_prompt",
            defaults.system_prompt,
            source,
            allow_empty=True,
        ),
        static_memory_path=_optional_string(
            raw_ai_config,
            "static_memory_path",
            defaults.static_memory_path,
            source,
            allow_empty=True,
        ),
        chat_state_path=_optional_string(
            raw_ai_config,
            "chat_state_path",
            defaults.chat_state_path,
            source,
        ),
        trigger_keywords=_optional_string_tuple(
            raw_ai_config,
            "trigger_keywords",
            defaults.trigger_keywords,
            source,
        ),
        proactive_reply_enabled=_optional_bool(
            raw_ai_config,
            "proactive_reply_enabled",
            defaults.proactive_reply_enabled,
            source,
        ),
        proactive_reply_interval_seconds=_optional_positive_number(
            raw_ai_config,
            "proactive_reply_interval_seconds",
            defaults.proactive_reply_interval_seconds,
            source,
        ),
        proactive_reply_prompt=_optional_string(
            raw_ai_config,
            "proactive_reply_prompt",
            defaults.proactive_reply_prompt,
            source,
        ),
        sensory_memory_path=_optional_string(
            raw_ai_config,
            "sensory_memory_path",
            defaults.sensory_memory_path,
            source,
        ),
        sensory_memory_max_entries=_optional_positive_int(
            raw_ai_config,
            "sensory_memory_max_entries",
            defaults.sensory_memory_max_entries,
            source,
        ),
        sensory_memory_max_chars=_optional_positive_int(
            raw_ai_config,
            "sensory_memory_max_chars",
            defaults.sensory_memory_max_chars,
            source,
        ),
        sensory_memory_prompt_entries=_optional_positive_int(
            raw_ai_config,
            "sensory_memory_prompt_entries",
            defaults.sensory_memory_prompt_entries,
            source,
        ),
        memory_collect_only_when_chat_enabled=_optional_bool(
            raw_ai_config,
            "memory_collect_only_when_chat_enabled",
            defaults.memory_collect_only_when_chat_enabled,
            source,
        ),
        short_term_memory_path=_optional_string(
            raw_ai_config,
            "short_term_memory_path",
            defaults.short_term_memory_path,
            source,
        ),
        short_term_memory_max_entries=_optional_positive_int(
            raw_ai_config,
            "short_term_memory_max_entries",
            defaults.short_term_memory_max_entries,
            source,
        ),
        short_term_memory_max_chars=_optional_positive_int(
            raw_ai_config,
            "short_term_memory_max_chars",
            defaults.short_term_memory_max_chars,
            source,
        ),
        short_term_memory_prompt_entries=_optional_positive_int(
            raw_ai_config,
            "short_term_memory_prompt_entries",
            defaults.short_term_memory_prompt_entries,
            source,
        ),
        short_term_memory_prompt_recent_entries=_optional_positive_int(
            raw_ai_config,
            "short_term_memory_prompt_recent_entries",
            defaults.short_term_memory_prompt_recent_entries,
            source,
        ),
        short_term_memory_compact_recent_entries=_optional_positive_int(
            raw_ai_config,
            "short_term_memory_compact_recent_entries",
            defaults.short_term_memory_compact_recent_entries,
            source,
        ),
        short_term_memory_summary_max_chars=_optional_positive_int(
            raw_ai_config,
            "short_term_memory_summary_max_chars",
            defaults.short_term_memory_summary_max_chars,
            source,
        ),
        rolling_memory_backend=_optional_choice(
            raw_ai_config,
            "rolling_memory_backend",
            defaults.rolling_memory_backend,
            {"json", "sqlite"},
            source,
        ),
        long_term_memory_backend=_optional_choice(
            raw_ai_config,
            "long_term_memory_backend",
            defaults.long_term_memory_backend,
            {"json", "sqlite"},
            source,
        ),
        long_term_memory_path=_optional_string(
            raw_ai_config,
            "long_term_memory_path",
            defaults.long_term_memory_path,
            source,
        ),
        long_term_memory_prompt_entries=_optional_positive_int(
            raw_ai_config,
            "long_term_memory_prompt_entries",
            defaults.long_term_memory_prompt_entries,
            source,
        ),
        long_term_memory_prompt_chars=_optional_non_negative_int(
            raw_ai_config,
            "long_term_memory_prompt_chars",
            defaults.long_term_memory_prompt_chars,
            source,
        ),
        long_term_memory_candidate_enabled=_optional_bool(
            raw_ai_config,
            "long_term_memory_candidate_enabled",
            defaults.long_term_memory_candidate_enabled,
            source,
        ),
        long_term_memory_candidate_path=_optional_string(
            raw_ai_config,
            "long_term_memory_candidate_path",
            defaults.long_term_memory_candidate_path,
            source,
        ),
        long_term_memory_auto_review_enabled=_optional_bool(
            raw_ai_config,
            "long_term_memory_auto_review_enabled",
            defaults.long_term_memory_auto_review_enabled,
            source,
        ),
        long_term_memory_review_batch_entries=_optional_positive_int(
            raw_ai_config,
            "long_term_memory_review_batch_entries",
            defaults.long_term_memory_review_batch_entries,
            source,
        ),
        long_term_memory_compaction_enabled=_optional_bool(
            raw_ai_config,
            "long_term_memory_compaction_enabled",
            defaults.long_term_memory_compaction_enabled,
            source,
        ),
        long_term_memory_compaction_max_entries_per_scope=_optional_positive_int(
            raw_ai_config,
            "long_term_memory_compaction_max_entries_per_scope",
            defaults.long_term_memory_compaction_max_entries_per_scope,
            source,
        ),
        long_term_memory_compaction_max_chars_per_scope=_optional_positive_int(
            raw_ai_config,
            "long_term_memory_compaction_max_chars_per_scope",
            defaults.long_term_memory_compaction_max_chars_per_scope,
            source,
        ),
        long_term_memory_compaction_batch_scopes=_optional_positive_int(
            raw_ai_config,
            "long_term_memory_compaction_batch_scopes",
            defaults.long_term_memory_compaction_batch_scopes,
            source,
        ),
        memory_sqlite_path=_optional_string(
            raw_ai_config,
            "memory_sqlite_path",
            defaults.memory_sqlite_path,
            source,
        ),
        memory_sqlite_timeout_seconds=_optional_positive_number(
            raw_ai_config,
            "memory_sqlite_timeout_seconds",
            defaults.memory_sqlite_timeout_seconds,
            source,
        ),
        rag_enabled=_optional_bool(
            raw_ai_config,
            "rag_enabled",
            defaults.rag_enabled,
            source,
        ),
        rag_allow_external_api=_optional_bool(
            raw_ai_config,
            "rag_allow_external_api",
            defaults.rag_allow_external_api,
            source,
        ),
        rag_proactive_enabled=_optional_bool(
            raw_ai_config,
            "rag_proactive_enabled",
            defaults.rag_proactive_enabled,
            source,
        ),
        rag_activation_mode=_optional_choice(
            raw_ai_config,
            "rag_activation_mode",
            defaults.rag_activation_mode,
            {"off", "shadow", "explicit", "auto"},
            source,
        ),
        rag_shadow_log_path=_optional_string(
            raw_ai_config,
            "rag_shadow_log_path",
            defaults.rag_shadow_log_path,
            source,
        ),
        rag_retrieval_mode=_optional_choice(
            raw_ai_config,
            "rag_retrieval_mode",
            defaults.rag_retrieval_mode,
            {"lexical", "hybrid"},
            source,
        ),
        rag_memory_enabled=_optional_bool(
            raw_ai_config,
            "rag_memory_enabled",
            defaults.rag_memory_enabled,
            source,
        ),
        rag_index_path=_optional_string(
            raw_ai_config,
            "rag_index_path",
            defaults.rag_index_path,
            source,
        ),
        rag_sqlite_timeout_seconds=_optional_positive_number(
            raw_ai_config,
            "rag_sqlite_timeout_seconds",
            defaults.rag_sqlite_timeout_seconds,
            source,
        ),
        rag_embedding_model=_optional_string(
            raw_ai_config,
            "rag_embedding_model",
            defaults.rag_embedding_model,
            source,
        ),
        rag_embedding_dimension=_optional_positive_int(
            raw_ai_config,
            "rag_embedding_dimension",
            defaults.rag_embedding_dimension,
            source,
        ),
        rag_embedding_cache_path=_optional_string(
            raw_ai_config,
            "rag_embedding_cache_path",
            defaults.rag_embedding_cache_path,
            source,
        ),
        rag_embedding_local_files_only=_optional_bool(
            raw_ai_config,
            "rag_embedding_local_files_only",
            defaults.rag_embedding_local_files_only,
            source,
        ),
        rag_embedding_threads=_optional_positive_int(
            raw_ai_config,
            "rag_embedding_threads",
            defaults.rag_embedding_threads,
            source,
        ),
        rag_embedding_batch_size=_optional_positive_int(
            raw_ai_config,
            "rag_embedding_batch_size",
            defaults.rag_embedding_batch_size,
            source,
        ),
        rag_rrf_k=_optional_positive_int(
            raw_ai_config,
            "rag_rrf_k",
            defaults.rag_rrf_k,
            source,
        ),
        rag_vector_max_distance=_optional_cosine_distance(
            raw_ai_config,
            "rag_vector_max_distance",
            defaults.rag_vector_max_distance,
            source,
        ),
        rag_prompt_entries=_optional_positive_int(
            raw_ai_config,
            "rag_prompt_entries",
            defaults.rag_prompt_entries,
            source,
        ),
        rag_prompt_chars=_optional_non_negative_int(
            raw_ai_config,
            "rag_prompt_chars",
            defaults.rag_prompt_chars,
            source,
        ),
        rag_max_file_bytes=_optional_positive_int(
            raw_ai_config,
            "rag_max_file_bytes",
            defaults.rag_max_file_bytes,
            source,
        ),
        rag_max_document_chars=_optional_positive_int(
            raw_ai_config,
            "rag_max_document_chars",
            defaults.rag_max_document_chars,
            source,
        ),
        rag_max_pdf_pages=_optional_positive_int(
            raw_ai_config,
            "rag_max_pdf_pages",
            defaults.rag_max_pdf_pages,
            source,
        ),
        rag_max_pdf_stream_bytes=_optional_positive_int(
            raw_ai_config,
            "rag_max_pdf_stream_bytes",
            defaults.rag_max_pdf_stream_bytes,
            source,
        ),
        rag_chunk_chars=_optional_positive_int(
            raw_ai_config,
            "rag_chunk_chars",
            defaults.rag_chunk_chars,
            source,
        ),
        rag_chunk_overlap_chars=_optional_non_negative_int(
            raw_ai_config,
            "rag_chunk_overlap_chars",
            defaults.rag_chunk_overlap_chars,
            source,
        ),
        memory_maintenance_enabled=_optional_bool(
            raw_ai_config,
            "memory_maintenance_enabled",
            defaults.memory_maintenance_enabled,
            source,
        ),
        memory_maintenance_state_backend=_optional_choice(
            raw_ai_config,
            "memory_maintenance_state_backend",
            defaults.memory_maintenance_state_backend,
            {"json", "sqlite"},
            source,
        ),
        memory_maintenance_state_path=_optional_string(
            raw_ai_config,
            "memory_maintenance_state_path",
            defaults.memory_maintenance_state_path,
            source,
        ),
        memory_maintenance_interval_seconds=_optional_positive_number(
            raw_ai_config,
            "memory_maintenance_interval_seconds",
            defaults.memory_maintenance_interval_seconds,
            source,
        ),
        memory_maintenance_idle_seconds=_optional_positive_number(
            raw_ai_config,
            "memory_maintenance_idle_seconds",
            defaults.memory_maintenance_idle_seconds,
            source,
        ),
        memory_maintenance_batch_entries=_optional_positive_int(
            raw_ai_config,
            "memory_maintenance_batch_entries",
            defaults.memory_maintenance_batch_entries,
            source,
        ),
        memory_maintenance_min_entries=_optional_positive_int(
            raw_ai_config,
            "memory_maintenance_min_entries",
            defaults.memory_maintenance_min_entries,
            source,
        ),
        memory_model_extraction_enabled=_optional_bool(
            raw_ai_config,
            "memory_model_extraction_enabled",
            defaults.memory_model_extraction_enabled,
            source,
        ),
        memory_model_extraction_prompt_path=_optional_string(
            raw_ai_config,
            "memory_model_extraction_prompt_path",
            defaults.memory_model_extraction_prompt_path,
            source,
        ),
        memory_model_extraction_prompt_chars=_optional_positive_int(
            raw_ai_config,
            "memory_model_extraction_prompt_chars",
            defaults.memory_model_extraction_prompt_chars,
            source,
        ),
        memory_model_extraction_max_candidates=_optional_positive_int(
            raw_ai_config,
            "memory_model_extraction_max_candidates",
            defaults.memory_model_extraction_max_candidates,
            source,
        ),
        memory_model_extraction_temperature=_optional_temperature(
            raw_ai_config,
            "memory_model_extraction_temperature",
            defaults.memory_model_extraction_temperature,
            source,
        ),
        memory_model_extraction_max_tokens=_optional_positive_int(
            raw_ai_config,
            "memory_model_extraction_max_tokens",
            defaults.memory_model_extraction_max_tokens,
            source,
        ),
        strip_reasoning=_optional_bool(
            raw_ai_config,
            "strip_reasoning",
            defaults.strip_reasoning,
            source,
        ),
    )


def load_config(
    account_path: str | Path = "account.json",
    settings_path: str | Path = "config.json",
) -> AppConfig:
    """
    加载机器人配置。

    account.json 只保存 QQ 平台凭据；config.json 保存管理员等运行设置。
    两个本地文件都已被 Git 忽略，避免密钥和 OpenID 被提交。
    """
    account = _load_json_object(account_path)
    settings = _load_json_object(settings_path)

    return AppConfig(
        appid=_required_string(account, "appid", account_path),
        secret=_required_string(account, "secret", account_path),
        admin_openid=_required_string(settings, "admin_openid", settings_path),
        qq_http_timeout_seconds=_optional_positive_int(
            settings,
            "qq_http_timeout_seconds",
            30,
            settings_path,
        ),
        ai=_load_ai_config(settings, settings_path),
    )


def load_ai_config(settings_path: str | Path = "config.json") -> AiConfig:
    """只加载 AI 配置，供本地维护工具使用，避免要求提供 QQ 平台凭据。"""
    settings = _load_json_object(settings_path)
    return _load_ai_config(settings, settings_path)
