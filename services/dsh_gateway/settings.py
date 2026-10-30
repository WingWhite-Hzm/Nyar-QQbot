from __future__ import annotations

from nyar_bot.prompt_resources import read_prompt

import ipaddress
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping


class GatewaySettingsError(ValueError):
    """The gateway cannot start because required settings are unsafe or missing."""


DEFAULT_SYSTEM_PROMPT = read_prompt("dsh_system.md")


def _positive_int(value: str, name: str) -> int:
    try:
        parsed = int(value)
    except ValueError as error:
        raise GatewaySettingsError(f"{name} must be an integer") from error
    if parsed <= 0:
        raise GatewaySettingsError(f"{name} must be positive")
    return parsed


def _positive_float(value: str, name: str) -> float:
    try:
        parsed = float(value)
    except ValueError as error:
        raise GatewaySettingsError(f"{name} must be a number") from error
    if parsed <= 0:
        raise GatewaySettingsError(f"{name} must be positive")
    return parsed


def _boolean(value: str, name: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise GatewaySettingsError(f"{name} must be a boolean")


def _is_loopback_host(value: str) -> bool:
    if value.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class GatewaySettings:
    auth_token: str = field(repr=False)
    dsh_home: Path = field(repr=False)
    workspace_root: Path = field(repr=False)
    database_path: Path = field(repr=False)
    profile_patch: Path = field(repr=False)
    provider: str
    model: str
    credential_env: str
    credential_value: str = field(repr=False)
    dsh_bin: Path | None = field(default=None, repr=False)
    environment: str = "development"
    instance_id: str = ""
    debug: bool = False
    system_prompt: str = field(default=DEFAULT_SYSTEM_PROMPT, repr=False)
    host: str = "127.0.0.1"
    port: int = 8765
    queue_capacity: int = 32
    max_tokens: int = 4096
    initialize_timeout_seconds: float = 30.0
    request_timeout_seconds: float = 300.0
    shutdown_timeout_seconds: float = 5.0
    runner_retry_seconds: float = 5.0

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        project_root: Path | None = None,
    ) -> "GatewaySettings":
        values = os.environ if environ is None else environ
        root = (project_root or Path.cwd()).resolve()

        def required(name: str) -> str:
            value = values.get(name, "").strip()
            if not value:
                raise GatewaySettingsError(f"missing required environment variable: {name}")
            return value

        credential_env = values.get("NYAR_DSH_CREDENTIAL_ENV", "QWEN_API_KEY").strip()
        if not credential_env:
            raise GatewaySettingsError("NYAR_DSH_CREDENTIAL_ENV cannot be empty")

        system_prompt = values.get("NYAR_DSH_SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT).strip()
        if values.get("NYAR_DSH_SYSTEM_PROMPT_PATH", "").strip():
            path = Path(values["NYAR_DSH_SYSTEM_PROMPT_PATH"]).expanduser()
            if not path.is_absolute():
                path = root / path
            try:
                system_prompt = path.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeError):
                raise GatewaySettingsError("cannot read NYAR_DSH_SYSTEM_PROMPT_PATH") from None

        settings = cls(
            auth_token=required("NYAR_DSH_GATEWAY_TOKEN"),
            dsh_home=Path(required("NYAR_DSH_HOME")),
            workspace_root=Path(
                values.get("NYAR_DSH_WORKSPACE", str(root / "data" / "dsh_gateway_workspace"))
            ),
            database_path=Path(
                values.get(
                    "NYAR_DSH_DATABASE_PATH",
                    str(root / "data" / "dsh_gateway" / "gateway.sqlite3"),
                )
            ),
            profile_patch=Path(
                values.get(
                    "NYAR_DSH_PATCH",
                    str(root / "services" / "dsh_gateway" / "profile" / "nyar-chat.patch.yml"),
                )
            ),
            provider=required("NYAR_DSH_PROVIDER"),
            model=required("NYAR_DSH_MODEL"),
            credential_env=credential_env,
            credential_value=required(credential_env),
            dsh_bin=(
                Path(values["NYAR_DSH_BIN"].strip())
                if values.get("NYAR_DSH_BIN", "").strip() else None
            ),
            environment=values.get("NYAR_DSH_ENVIRONMENT", "development").strip(),
            instance_id=values.get("NYAR_DSH_INSTANCE_ID", "").strip(),
            debug=_boolean(values.get("NYAR_DSH_DEBUG", "false"), "NYAR_DSH_DEBUG"),
            system_prompt=system_prompt,
            host=values.get("NYAR_DSH_HOST", "127.0.0.1").strip(),
            port=_positive_int(values.get("NYAR_DSH_PORT", "8765"), "NYAR_DSH_PORT"),
            queue_capacity=_positive_int(
                values.get("NYAR_DSH_QUEUE_CAPACITY", "32"),
                "NYAR_DSH_QUEUE_CAPACITY",
            ),
            max_tokens=_positive_int(
                values.get("NYAR_DSH_MAX_TOKENS", "4096"),
                "NYAR_DSH_MAX_TOKENS",
            ),
            initialize_timeout_seconds=_positive_float(
                values.get("NYAR_DSH_INITIALIZE_TIMEOUT_SECONDS", "30"),
                "NYAR_DSH_INITIALIZE_TIMEOUT_SECONDS",
            ),
            request_timeout_seconds=_positive_float(
                values.get("NYAR_DSH_REQUEST_TIMEOUT_SECONDS", "300"),
                "NYAR_DSH_REQUEST_TIMEOUT_SECONDS",
            ),
            shutdown_timeout_seconds=_positive_float(
                values.get("NYAR_DSH_SHUTDOWN_TIMEOUT_SECONDS", "5"),
                "NYAR_DSH_SHUTDOWN_TIMEOUT_SECONDS",
            ),
            runner_retry_seconds=_positive_float(
                values.get("NYAR_DSH_RUNNER_RETRY_SECONDS", "5"),
                "NYAR_DSH_RUNNER_RETRY_SECONDS",
            ),
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        if len(self.auth_token) < 32:
            raise GatewaySettingsError("NYAR_DSH_GATEWAY_TOKEN must contain at least 32 characters")
        if not self.environment:
            raise GatewaySettingsError("NYAR_DSH_ENVIRONMENT cannot be empty")
        if self.instance_id and (
            len(self.instance_id) > 128
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]*", self.instance_id) is None
        ):
            raise GatewaySettingsError(
                "NYAR_DSH_INSTANCE_ID must be a safe identifier"
            )
        if not self.provider:
            raise GatewaySettingsError("NYAR_DSH_PROVIDER cannot be empty")
        if not self.model:
            raise GatewaySettingsError("NYAR_DSH_MODEL cannot be empty")
        if not self.credential_env:
            raise GatewaySettingsError("NYAR_DSH_CREDENTIAL_ENV cannot be empty")
        if not self.credential_value:
            raise GatewaySettingsError(f"{self.credential_env} cannot be empty")
        if not self.system_prompt:
            raise GatewaySettingsError("NYAR_DSH_SYSTEM_PROMPT cannot be empty")
        if not self.host:
            raise GatewaySettingsError("NYAR_DSH_HOST cannot be empty")
        if not _is_loopback_host(self.host):
            raise GatewaySettingsError(
                "NYAR_DSH_HOST must use localhost or a loopback IP"
            )
        if self.port > 65535:
            raise GatewaySettingsError("NYAR_DSH_PORT must be at most 65535")
        for name, value in (
            ("queue_capacity", self.queue_capacity),
            ("max_tokens", self.max_tokens),
            ("initialize_timeout_seconds", self.initialize_timeout_seconds),
            ("request_timeout_seconds", self.request_timeout_seconds),
            ("shutdown_timeout_seconds", self.shutdown_timeout_seconds),
            ("runner_retry_seconds", self.runner_retry_seconds),
        ):
            if value <= 0:
                raise GatewaySettingsError(f"{name} must be positive")
        if not self.dsh_home.expanduser().resolve().is_dir():
            raise GatewaySettingsError(f"DSH home does not exist: {self.dsh_home}")
        if not self.profile_patch.expanduser().resolve().is_file():
            raise GatewaySettingsError(f"DSH profile patch does not exist: {self.profile_patch}")
        if self.dsh_bin is not None and (
            not self.dsh_bin.is_absolute() or not self.dsh_bin.is_file()
        ):
            raise GatewaySettingsError("NYAR_DSH_BIN must name an existing absolute CLI path")

    def prepare_runtime_directories(self) -> None:
        self.workspace_root.expanduser().resolve().mkdir(parents=True, exist_ok=True)
        self.database_path.expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
