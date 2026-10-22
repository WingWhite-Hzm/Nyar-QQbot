from __future__ import annotations

import argparse
import json
import os
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import closing, nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Mapping, Sequence


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


from nyar_bot.ai.dsh_gateway_client import (
    DshGatewayClientConfig,
    DshGatewayConfigurationError,
)
from nyar_bot.config import ConfigError, load_ai_config
from nyar_bot.ai.llama_server import (
    LlamaServerError, LlamaServerManager, parse_base_url_host_port,
)
from nyar_bot.process_job import (
    NullProcessJob,
    ProcessContainmentError,
    ProcessJob,
    create_process_job,
)
from services.dsh_gateway.settings import GatewaySettings, GatewaySettingsError
from tools.check_dsh_deployment import DeploymentCheckError, validate_deployment


_ENV_ASSIGNMENT = re.compile(
    r"^\s*\$env:([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([\"'])(.*)\2\s*(?:#.*)?$"
)
_GATEWAY_TOKEN_ENV = "NYAR_DSH_GATEWAY_TOKEN"


class DshStackError(RuntimeError):
    """The supervised DSH stack cannot start or continue safely."""


class DshStackConfigurationError(DshStackError):
    """The supervisor configuration is invalid."""


class DshStackStartupError(DshStackError):
    """A supervised child failed before the stack became ready."""


class DshStackRuntimeError(DshStackError):
    """A supervised child exhausted its runtime recovery policy."""


def load_powershell_environment(path: str | Path) -> dict[str, str]:
    """Read literal ``$env:NAME = "value"`` assignments without executing them."""
    source = Path(path)
    try:
        lines = source.read_text(encoding="utf-8-sig").splitlines()
    except OSError as error:
        raise DshStackConfigurationError(
            f"environment file could not be read: {source}"
        ) from error

    values: dict[str, str] = {}
    for line_number, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _ENV_ASSIGNMENT.fullmatch(line)
        if match is None:
            raise DshStackConfigurationError(
                f"unsupported environment assignment at {source}:{line_number}"
            )
        name, _quote, value = match.groups()
        values[name] = value
    return values


def build_child_environments(
    parent: Mapping[str, str],
    gateway_overrides: Mapping[str, str],
    bot_overrides: Mapping[str, str],
    *,
    bot_token_env: str = _GATEWAY_TOKEN_ENV,
) -> tuple[dict[str, str], dict[str, str]]:
    """Build child environments while keeping the model credential out of QQBot."""
    gateway_environment = dict(parent)
    gateway_environment.update(gateway_overrides)

    gateway_token = gateway_environment.get(_GATEWAY_TOKEN_ENV, "").strip()
    if len(gateway_token) < 32:
        raise DshStackConfigurationError("gateway token is missing or too short")

    credential_name = gateway_environment.get(
        "NYAR_DSH_CREDENTIAL_ENV",
        "QWEN_API_KEY",
    ).strip()
    if not credential_name:
        raise DshStackConfigurationError("gateway credential environment name is empty")
    if credential_name == bot_token_env:
        raise DshStackConfigurationError(
            "gateway model credential cannot share the QQBot token environment name"
        )

    configured_bot_token = bot_overrides.get(bot_token_env, "").strip()
    if configured_bot_token and configured_bot_token != gateway_token:
        raise DshStackConfigurationError("gateway and QQBot tokens do not match")
    if credential_name in bot_overrides:
        raise DshStackConfigurationError(
            "QQBot environment must not contain the gateway model credential"
        )

    gateway_only_names = set(gateway_overrides) - {_GATEWAY_TOKEN_ENV}
    bot_environment = dict(parent)
    for name in tuple(bot_environment):
        if (
            name.startswith("NYAR_DSH_")
            or name == credential_name
            or name in gateway_only_names
        ):
            bot_environment.pop(name, None)

    for name, value in bot_overrides.items():
        if (
            name != bot_token_env
            and (name.startswith("NYAR_DSH_") or name in gateway_only_names)
        ):
            raise DshStackConfigurationError(
                f"QQBot environment contains gateway-only setting: {name}"
            )
        bot_environment[name] = value
    bot_environment[bot_token_env] = gateway_token
    if bot_token_env != _GATEWAY_TOKEN_ENV:
        bot_environment.pop(_GATEWAY_TOKEN_ENV, None)

    return gateway_environment, bot_environment


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file_pointer, code, message, headers, new_url):
        return None


def probe_gateway_ready(base_url: str, timeout_seconds: float) -> str:
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler(),
    )
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/health/ready",
        method="GET",
    )
    try:
        with opener.open(request, timeout=timeout_seconds) as response:
            payload = json.loads(response.read(4097))
            if (
                response.status != 200
                or not isinstance(payload, dict)
                or payload.get("status") != "ready"
                or not isinstance(payload.get("instance_id", ""), str)
            ):
                raise DshStackStartupError("gateway readiness check failed")
            return payload.get("instance_id", "")
    except DshStackStartupError:
        raise
    except (
        OSError,
        UnicodeError,
        urllib.error.URLError,
        json.JSONDecodeError,
        ValueError,
    ) as error:
        raise DshStackStartupError("gateway readiness check failed") from error


def gateway_endpoint_occupied(base_url: str, timeout_seconds: float = 0.25) -> bool:
    """Return whether a process already accepts TCP connections at the endpoint."""
    try:
        parsed = urllib.parse.urlsplit(base_url)
        if not parsed.hostname:
            raise ValueError("missing gateway host")
        port = parsed.port or 80
    except ValueError as error:
        raise DshStackConfigurationError("gateway endpoint is invalid") from error

    try:
        with closing(
            socket.create_connection((parsed.hostname, port), timeout=timeout_seconds)
        ):
            return True
    except OSError:
        return False


def verify_existing_gateway(base_url: str, token: str) -> None:
    """Check readiness and authentication without creating a model request."""
    probe_gateway_ready(base_url, 2.0)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirectHandler(),
    )
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/v1/requests/startup-probe-{uuid.uuid4().hex}",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with opener.open(request, timeout=2.0):
            pass
    except urllib.error.HTTPError as error:
        with error:
            try:
                payload = json.loads(error.read(4097))
            except (ValueError, UnicodeError):
                payload = {}
            if error.code == 404 and isinstance(payload, dict) and payload.get("code") == "not_found":
                return
    except (OSError, ValueError):
        pass
    raise DshStackStartupError("existing gateway authentication check failed")


def pending_gateway_request_count(database_path: str | Path) -> int:
    """Read only the aggregate count needed for graceful supervised shutdown."""
    path = Path(database_path).expanduser().resolve()
    uri = f"{path.as_uri()}?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=1.0)) as connection:
            row = connection.execute(
                """
                SELECT COUNT(*)
                FROM dsh_gateway_requests
                WHERE status IN ('queued', 'running')
                """
            ).fetchone()
    except sqlite3.Error as error:
        raise DshStackRuntimeError(
            "gateway pending request count could not be read"
        ) from error
    return int(row[0]) if row is not None else 0


@dataclass(frozen=True, slots=True)
class DshStackConfig:
    project_root: Path
    gateway_command: tuple[str, ...]
    bot_command: tuple[str, ...]
    gateway_environment: Mapping[str, str] = field(repr=False)
    bot_environment: Mapping[str, str] = field(repr=False)
    gateway_base_url: str
    gateway_database_path: Path
    gateway_log_path: Path
    bot_log_path: Path
    gateway_instance_id: str = ""
    startup_timeout_seconds: float = 90.0
    shutdown_timeout_seconds: float = 10.0
    poll_interval_seconds: float = 0.25
    gateway_restart_limit: int = 3
    gateway_restart_backoff_seconds: float = 2.0
    drain_timeout_seconds: float = 30.0
    reuse_existing_gateway: bool = False

    def validate(self) -> None:
        if not self.gateway_command or not self.bot_command:
            raise DshStackConfigurationError("child command cannot be empty")
        for name, value in (
            ("startup timeout", self.startup_timeout_seconds),
            ("shutdown timeout", self.shutdown_timeout_seconds),
            ("poll interval", self.poll_interval_seconds),
            ("gateway restart backoff", self.gateway_restart_backoff_seconds),
        ):
            if value <= 0:
                raise DshStackConfigurationError(f"{name} must be positive")
        if self.gateway_restart_limit < 0:
            raise DshStackConfigurationError("gateway restart limit cannot be negative")
        if self.drain_timeout_seconds < 0:
            raise DshStackConfigurationError("drain timeout cannot be negative")


class DshStackSupervisor:
    """Supervise gateway and QQBot as isolated child processes."""

    def __init__(
        self,
        config: DshStackConfig,
        *,
        popen_factory: Callable[..., subprocess.Popen] = subprocess.Popen,
        ready_probe: Callable[[str, float], str | None] = probe_gateway_ready,
        endpoint_occupied: Callable[[str], bool] | None = None,
        existing_gateway_probe: Callable[[str, str], None] = verify_existing_gateway,
        pending_counter: Callable[[str | Path], int] = pending_gateway_request_count,
        process_job: ProcessJob | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        config.validate()
        self.config = config
        self.popen_factory = popen_factory
        self.ready_probe = ready_probe
        self.existing_gateway_probe = existing_gateway_probe
        if endpoint_occupied is not None:
            self.endpoint_occupied = endpoint_occupied
        elif popen_factory is subprocess.Popen:
            self.endpoint_occupied = gateway_endpoint_occupied
        else:
            self.endpoint_occupied = lambda _base_url: False
        self.pending_counter = pending_counter
        self.monotonic = monotonic
        self.sleep = sleep
        if process_job is not None:
            self.process_job = process_job
        elif popen_factory is subprocess.Popen:
            self.process_job = create_process_job()
        else:
            self.process_job = NullProcessJob()
        self.gateway_process: subprocess.Popen | None = None
        self.bot_process: subprocess.Popen | None = None
        self._gateway_log = None
        self._bot_log = None
        self._bot_log_start = 0

    def run(self) -> int:
        """Run until QQBot exits; always stop QQBot before the gateway."""
        try:
            reuse_gateway = self.endpoint_occupied(self.config.gateway_base_url)
            if reuse_gateway:
                if not self.config.reuse_existing_gateway:
                    raise DshStackStartupError("gateway endpoint is already occupied")
                self.existing_gateway_probe(
                    self.config.gateway_base_url,
                    self.config.gateway_environment[_GATEWAY_TOKEN_ENV],
                )
                print("DSH gateway: reusing external service (not owned)", flush=True)
            self._open_logs()
            if not reuse_gateway:
                self.gateway_process = self._spawn(
                    self.config.gateway_command,
                    self.config.gateway_environment,
                    self._gateway_log,
                )
                self._wait_for_gateway(self.gateway_process)
            self.bot_process = self._spawn(
                self.config.bot_command,
                self.config.bot_environment,
                self._bot_log,
            )

            restart_count = 0
            while True:
                bot_status = self.bot_process.poll()
                if bot_status is not None:
                    if bot_status != 0:
                        self._report_bot_exit(int(bot_status))
                    return int(bot_status)

                # An external gateway is never terminated or replaced by this launcher.
                gateway_status = (
                    self.gateway_process.poll() if self.gateway_process is not None else None
                )
                if gateway_status is not None:
                    restart_count += 1
                    if restart_count > self.config.gateway_restart_limit:
                        raise DshStackRuntimeError(
                            "gateway restart limit was exhausted"
                        )
                    self.sleep(
                        self.config.gateway_restart_backoff_seconds * restart_count
                    )
                    self.gateway_process = self._spawn(
                        self.config.gateway_command,
                        self.config.gateway_environment,
                        self._gateway_log,
                    )
                    self._wait_for_gateway(self.gateway_process)

                self.sleep(self.config.poll_interval_seconds)
        finally:
            try:
                self._stop_process(self.bot_process)
            finally:
                try:
                    self._wait_for_gateway_drain()
                finally:
                    try:
                        self._stop_process(self.gateway_process)
                    finally:
                        try:
                            self.process_job.close()
                        finally:
                            self._close_logs()

    def _open_logs(self) -> None:
        self.config.gateway_log_path.parent.mkdir(parents=True, exist_ok=True)
        self.config.bot_log_path.parent.mkdir(parents=True, exist_ok=True)
        self._gateway_log = self.config.gateway_log_path.open("a", encoding="utf-8")
        self._bot_log = self.config.bot_log_path.open("a", encoding="utf-8")
        self._bot_log_start = os.fstat(self._bot_log.fileno()).st_size

    def _report_bot_exit(self, status: int) -> None:
        # 只识别本次运行的固定错误特征，不把可能含凭据/正文的日志搬到主控制台。
        tail = b""
        try:
            with self.config.bot_log_path.open("rb") as source:
                source.seek(0, os.SEEK_END)
                end = source.tell()
                source.seek(max(self._bot_log_start, end - 65536))
                tail = source.read(65536)
        except OSError:
            pass
        if re.search(rb"[\"'](?:code|err_code)[\"']\s*:\s*(?:11298|40023002)\b", tail):
            reason = "qq_ip_not_allowlisted"
            hint = ("QQ login rejected the source IP. Add this machine's outbound public IP "
                    "to the bot IP allowlist in QQ Open Platform, then restart.")
        elif b"AuthenticationFailedError" in tail:
            reason = "qq_authentication_failed"
            hint = "QQ authentication failed. Check the platform error in the QQBot log and verify account settings."
        else:
            reason = "qqbot_process_failed"
            hint = "QQBot exited unexpectedly. Check the current run in the QQBot log."
        print(f"DSH stack failed: {reason} (QQBot exit code {status})", file=sys.stderr, flush=True)
        print(hint, file=sys.stderr, flush=True)
        print(f"QQBot log: {self.config.bot_log_path}", file=sys.stderr, flush=True)

    def _close_logs(self) -> None:
        for handle_name in ("_bot_log", "_gateway_log"):
            handle = getattr(self, handle_name)
            if handle is not None:
                handle.close()
                setattr(self, handle_name, None)

    def _spawn(
        self,
        command: Sequence[str],
        environment: Mapping[str, str],
        log_handle,
    ) -> subprocess.Popen:
        child_environment = dict(environment)
        child_environment["PYTHONIOENCODING"] = "utf-8"
        child_environment["PYTHONUNBUFFERED"] = "1"
        kwargs = {
            "cwd": str(self.config.project_root),
            "env": child_environment,
            "stdout": log_handle,
            "stderr": subprocess.STDOUT,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(
                subprocess,
                "CREATE_NEW_PROCESS_GROUP",
                0,
            )
        else:
            kwargs["start_new_session"] = True
        try:
            process = self.popen_factory(list(command), **kwargs)
        except OSError as error:
            raise DshStackStartupError("child process could not be started") from error
        try:
            self.process_job.assign(process)
        except ProcessContainmentError as error:
            process.kill()
            process.wait(timeout=self.config.shutdown_timeout_seconds)
            raise DshStackStartupError(
                "child process containment could not be established"
            ) from error
        return process

    def _wait_for_gateway(self, process: subprocess.Popen) -> None:
        deadline = self.monotonic() + self.config.startup_timeout_seconds
        while True:
            status = process.poll()
            if status is not None:
                raise DshStackStartupError(
                    f"gateway exited before readiness with status {status}"
                )

            remaining = deadline - self.monotonic()
            if remaining <= 0:
                raise DshStackStartupError("gateway readiness timed out")
            try:
                observed_instance_id = self.ready_probe(
                    self.config.gateway_base_url,
                    min(2.0, remaining),
                )
            except DshStackError:
                pass
            else:
                if (
                    self.config.gateway_instance_id
                    and observed_instance_id != self.config.gateway_instance_id
                ):
                    raise DshStackStartupError(
                        "gateway readiness belongs to another process"
                    )
                return
            self.sleep(min(self.config.poll_interval_seconds, remaining))

    def _stop_process(self, process: subprocess.Popen | None) -> None:
        if process is None or process.poll() is not None:
            return
        interrupted = False
        if os.name == "nt" and hasattr(signal, "CTRL_BREAK_EVENT"):
            try:
                process.send_signal(signal.CTRL_BREAK_EVENT)
                interrupted = True
            except (AttributeError, OSError, ValueError):
                pass
        if not interrupted:
            process.terminate()
        try:
            process.wait(timeout=self.config.shutdown_timeout_seconds)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=self.config.shutdown_timeout_seconds)

    def _wait_for_gateway_drain(self) -> bool:
        process = self.gateway_process
        timeout = self.config.drain_timeout_seconds
        if (
            self.bot_process is None
            or process is None
            or process.poll() is not None
            or timeout <= 0
        ):
            return False

        deadline = self.monotonic() + timeout
        while True:
            try:
                if self.pending_counter(self.config.gateway_database_path) == 0:
                    return True
            except (OSError, DshStackError, sqlite3.Error):
                pass

            remaining = deadline - self.monotonic()
            if remaining <= 0 or process.poll() is not None:
                return False
            self.sleep(min(self.config.poll_interval_seconds, remaining))


def _default_gateway_python(project_root: Path) -> Path:
    executable = "python.exe" if os.name == "nt" else "python"
    bin_directory = "Scripts" if os.name == "nt" else "bin"
    candidates = (
        project_root / ".venv-dsh" / bin_directory / executable,
        project_root.parent / ".venv-dsh" / bin_directory / executable,
    )
    return next((candidate for candidate in candidates if candidate.is_file()), candidates[0])


def build_stack_config(args: argparse.Namespace) -> DshStackConfig:
    ai_config = load_ai_config(args.config)
    if not ai_config.enabled or ai_config.backend != "dsh":
        raise DshStackConfigurationError("QQBot AI backend must be enabled as dsh")

    client_config = DshGatewayClientConfig.from_ai_config(ai_config)
    try:
        client_config.validate()
    except DshGatewayConfigurationError as error:
        raise DshStackConfigurationError("QQBot gateway client is invalid") from error

    gateway_overrides = load_powershell_environment(args.gateway_env)
    bot_overrides = load_powershell_environment(args.bot_env)
    gateway_environment, bot_environment = build_child_environments(
        os.environ,
        gateway_overrides,
        bot_overrides,
        bot_token_env=client_config.token_env,
    )
    gateway_instance_id = f"nyar-supervisor-{uuid.uuid4().hex}"
    gateway_environment["NYAR_DSH_INSTANCE_ID"] = gateway_instance_id
    gateway_settings = GatewaySettings.from_env(
        gateway_environment,
        project_root=PROJECT_ROOT,
    )
    parsed_gateway_url = urllib.parse.urlsplit(client_config.base_url)
    if (parsed_gateway_url.port or 80) != gateway_settings.port:
        raise DshStackConfigurationError(
            "QQBot and gateway endpoints do not match"
        )
    validate_deployment(
        ai_config,
        gateway_settings,
        bot_environment,
        project_root=PROJECT_ROOT,
        allow_debug=args.allow_debug,
        allowed_enabled_domains=args.allow_enabled_domains,
    )

    gateway_python = Path(args.gateway_python).expanduser().resolve()
    bot_python = Path(args.bot_python).expanduser().resolve()
    for name, executable in (
        ("gateway Python", gateway_python),
        ("QQBot Python", bot_python),
    ):
        if not executable.is_file():
            raise DshStackConfigurationError(f"{name} does not exist")

    return DshStackConfig(
        project_root=PROJECT_ROOT,
        gateway_command=(str(gateway_python), "-m", "services.dsh_gateway"),
        bot_command=(
            str(bot_python), str(PROJECT_ROOT / "main.py"), "--bot-only",
            "--config", str(args.config.resolve()),
            "--account", str(args.account.resolve()),
        ),
        gateway_environment=gateway_environment,
        bot_environment=bot_environment,
        gateway_base_url=client_config.base_url,
        gateway_database_path=gateway_settings.database_path.expanduser().resolve(),
        gateway_log_path=args.gateway_log.resolve(),
        bot_log_path=args.bot_log.resolve(),
        gateway_instance_id=gateway_settings.instance_id,
        startup_timeout_seconds=args.startup_timeout,
        shutdown_timeout_seconds=gateway_settings.shutdown_timeout_seconds,
        poll_interval_seconds=args.poll_interval,
        gateway_restart_limit=args.gateway_restart_limit,
        gateway_restart_backoff_seconds=args.gateway_restart_backoff,
        drain_timeout_seconds=args.drain_timeout,
        reuse_existing_gateway=args.reuse_gateway,
    )


def create_parser(*, entrypoint: bool = False) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Start and supervise the DSH gateway and QQBot together.",
    )
    parser.add_argument("--account", type=Path, default=PROJECT_ROOT / "account.json")
    parser.add_argument(
        "--bot-only", action="store_true",
        help="Start QQBot only; used by the supervisor and manual split startup.",
    )
    parser.add_argument(
        "--reuse-gateway", action=argparse.BooleanOptionalAction, default=entrypoint,
        help="Authenticate and reuse an already running gateway without owning it.",
    )
    parser.add_argument(
        "--local-model", type=Path,
        help="Explicitly manage a local GGUF model for this run (otherwise no llama.cpp lifecycle).",
    )
    parser.add_argument(
        "--check-only", action="store_true",
        help="Check configuration/runtime without starting QQBot, gateway or model.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "config.json",
    )
    parser.add_argument(
        "--gateway-env",
        type=Path,
        default=PROJECT_ROOT / "data" / "dsh_gateway" / "gateway-env.ps1",
    )
    parser.add_argument(
        "--bot-env",
        type=Path,
        default=PROJECT_ROOT / "data" / "dsh_gateway" / "bot-env.ps1",
    )
    parser.add_argument(
        "--gateway-python",
        type=Path,
        default=_default_gateway_python(PROJECT_ROOT),
    )
    parser.add_argument("--bot-python", type=Path, default=Path(sys.executable))
    parser.add_argument(
        "--gateway-log",
        type=Path,
        default=PROJECT_ROOT / "data" / "logs" / "dsh-gateway-supervised.log",
    )
    parser.add_argument(
        "--bot-log",
        type=Path,
        default=PROJECT_ROOT / "data" / "logs" / "qqbot-supervised.log",
    )
    parser.add_argument("--startup-timeout", type=float, default=90.0)
    parser.add_argument("--poll-interval", type=float, default=0.25)
    parser.add_argument("--gateway-restart-limit", type=int, default=3)
    parser.add_argument("--gateway-restart-backoff", type=float, default=2.0)
    parser.add_argument(
        "--drain-timeout",
        type=float,
        default=30.0,
        help="Seconds to let queued/running requests finish after QQBot stops.",
    )
    parser.add_argument(
        "--allow-debug",
        action="store_true",
        help="Allow NYAR_DSH_DEBUG=true for a short diagnostic session.",
    )
    parser.add_argument(
        "--allow-enabled-domains",
        type=int,
        default=None,
        help="Optionally require an exact .ai-enabled domain count; omitted means unrestricted.",
    )
    return parser


def check_runtime(config: DshStackConfig) -> None:
    settings = GatewaySettings.from_env(
        config.gateway_environment, project_root=config.project_root,
    )
    command = [
        config.gateway_command[0],
        str(config.project_root / "tools" / "check_dsh_profile.py"),
        "--dsh-home", str(settings.dsh_home),
        "--patch", str(settings.profile_patch),
    ]
    if settings.dsh_bin is not None:
        command.extend(["--dsh-bin", str(settings.dsh_bin)])
    try:
        result = subprocess.run(
            command, cwd=config.project_root, env=dict(config.gateway_environment),
            capture_output=True, timeout=90, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise DshStackStartupError("DSH runtime/profile check could not finish") from None
    if result.returncode != 0:
        # Expanded DSH configuration may contain credentials; never echo the output.
        raise DshStackStartupError("DSH runtime/profile check failed; run check_dsh_profile.py separately")


def prepare_local_model(args: argparse.Namespace):
    if args.local_model is None:
        return None
    ai = load_ai_config(args.config)
    host, _port = parse_base_url_host_port(ai.base_url)
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise DshStackConfigurationError("--local-model requires a loopback ai.base_url")
    model = args.local_model.expanduser().resolve()
    server = Path(ai.server_path)
    if not server.is_absolute():
        server = PROJECT_ROOT / server
    if not model.is_file() or not server.is_file():
        raise DshStackConfigurationError("local model or llama-server file does not exist")
    log = Path(ai.server_log_path)
    if not log.is_absolute():
        log = PROJECT_ROOT / log
    return replace(
        ai, backend="llama_cpp", auto_start_server=True,
        model_path=str(model), server_path=str(server.resolve()), server_log_path=str(log),
    )


def run_stack(args: argparse.Namespace) -> int:

    try:
        config = build_stack_config(args)
        local_model = prepare_local_model(args)
        check_runtime(config)
        print("DSH stack preflight: OK", flush=True)
        if args.check_only:
            return 0
        print(f"QQBot log: {config.bot_log_path}", flush=True)
        print(f"Gateway log (owned service): {config.gateway_log_path}", flush=True)
        with LlamaServerManager(local_model) if local_model else nullcontext():
            return DshStackSupervisor(config).run()
    except KeyboardInterrupt:
        print("DSH stack stopped by operator")
        return 130
    except (
        ConfigError,
        DeploymentCheckError,
        GatewaySettingsError,
        DshStackError,
        LlamaServerError,
        OSError,
    ) as error:
        print(f"DSH stack failed: {error}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    return run_stack(create_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
