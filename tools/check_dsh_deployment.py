from __future__ import annotations

import argparse
import json
import os
import secrets
import sqlite3
from contextlib import closing
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


from nyar_bot.ai.dsh_gateway_client import (
    DshGatewayClientConfig,
    DshGatewayConfigurationError,
)
from nyar_bot.ai.reply_window import validate_window_schema
from nyar_bot.config import AiConfig, ConfigError, load_ai_config
from services.dsh_gateway.settings import GatewaySettings, GatewaySettingsError


class DeploymentCheckError(RuntimeError):
    """The DSH deployment is not safe to expose to a real QQ account."""

    def __init__(self, codes: list[str]):
        self.codes = tuple(codes)
        super().__init__(", ".join(codes))


@dataclass(frozen=True, slots=True)
class DeploymentCheckReport:
    checks: tuple[str, ...]


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file_pointer, code, message, headers, new_url):
        return None


def _resolve_project_path(path: str | Path, project_root: Path) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = project_root / candidate
    return candidate.resolve()


def _enabled_chat_domain_count(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise DeploymentCheckError(["bot_chat_state_invalid"]) from None
    if not isinstance(payload, dict):
        raise DeploymentCheckError(["bot_chat_state_invalid"])
    domains = payload.get("domains", {})
    if not isinstance(domains, dict):
        raise DeploymentCheckError(["bot_chat_state_invalid"])
    return sum(
        1
        for record in domains.values()
        if isinstance(record, dict) and record.get("enabled") is True
    )


def validate_deployment(
    ai_config: AiConfig,
    gateway_settings: GatewaySettings,
    environ: Mapping[str, str],
    *,
    project_root: Path,
    allow_debug: bool = False,
    allowed_enabled_domains: int | None = None,
) -> DeploymentCheckReport:
    errors: list[str] = []
    checks: list[str] = []

    if not ai_config.enabled:
        errors.append("bot_ai_disabled")
    elif ai_config.backend != "dsh":
        errors.append("bot_backend_not_dsh")
    else:
        checks.append("bot_backend=dsh")

    client_config = DshGatewayClientConfig.from_ai_config(ai_config)
    try:
        client_config.validate()
    except DshGatewayConfigurationError:
        errors.append("bot_gateway_client_invalid")
    else:
        checks.append("bot_gateway_client=safe")

    token = environ.get(client_config.token_env, "").strip()
    if len(token) < 32:
        errors.append("bot_gateway_token_missing")
    elif not secrets.compare_digest(token, gateway_settings.auth_token):
        errors.append("gateway_token_mismatch")
    else:
        checks.append("gateway_token=matched")

    try:
        parsed_url = urllib.parse.urlsplit(client_config.base_url)
        configured_port = parsed_url.port or 80
    except ValueError:
        errors.append("bot_gateway_url_invalid")
    else:
        if configured_port != gateway_settings.port:
            errors.append("gateway_port_mismatch")
        else:
            checks.append("gateway_endpoint=matched")

    if ai_config.proactive_reply_enabled:
        errors.append("proactive_reply_must_be_disabled")
    else:
        checks.append("proactive_reply=disabled")

    chat_state_path = _resolve_project_path(ai_config.chat_state_path, project_root)
    enabled_domains = _enabled_chat_domain_count(chat_state_path)
    if allowed_enabled_domains is not None and enabled_domains != allowed_enabled_domains:
        errors.append("unexpected_enabled_ai_domains")
    else:
        checks.append(f"bot_ai_enabled_domains={enabled_domains}")

    if gateway_settings.debug and not allow_debug:
        errors.append("gateway_debug_must_be_disabled")
    else:
        checks.append(
            "gateway_debug=explicitly_allowed"
            if gateway_settings.debug
            else "gateway_debug=disabled"
        )

    gateway_database = gateway_settings.database_path.expanduser().resolve()
    ai_memory_database = _resolve_project_path(
        ai_config.memory_sqlite_path,
        project_root,
    )
    bot_delivery_outbox = _resolve_project_path(
        ai_config.dsh_delivery_outbox_path,
        project_root,
    )
    if gateway_database == ai_memory_database:
        errors.append("gateway_database_overlaps_ai_memory")
    else:
        checks.append("gateway_database=isolated")
    if gateway_database == bot_delivery_outbox:
        errors.append("gateway_database_overlaps_bot_outbox")
    elif ai_memory_database == bot_delivery_outbox:
        errors.append("bot_outbox_overlaps_ai_memory")
    else:
        checks.append("bot_delivery_outbox=isolated")

    if ai_config.window_reply_enabled:
        window_database = _resolve_project_path(ai_config.window_reply_store_path, project_root)
        if window_database in {gateway_database, ai_memory_database, bot_delivery_outbox}:
            errors.append("window_database_overlaps_existing_storage")
        else:
            checks.append("window_database=isolated")
            if window_database.exists():
                try:
                    with closing(sqlite3.connect(window_database.as_uri() + "?mode=ro", uri=True)) as db:
                        db.execute("PRAGMA query_only=ON")
                        db.execute("BEGIN")
                        validate_window_schema(db)
                except (OSError, sqlite3.Error, ValueError):
                    errors.append("window_database_incompatible")
                else:
                    checks.append("window_database_schema=compatible")
        checks.append(f"window_reply_scopes={len(ai_config.window_reply_scope_keys)}")

    if (
        gateway_settings.workspace_root.expanduser().resolve()
        == gateway_settings.dsh_home.expanduser().resolve()
    ):
        errors.append("gateway_workspace_overlaps_dsh_home")
    else:
        checks.append("gateway_workspace=isolated")

    if errors:
        raise DeploymentCheckError(errors)
    return DeploymentCheckReport(checks=tuple(checks))


def probe_gateway_ready(base_url: str, *, timeout_seconds: float = 3.0) -> None:
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirectHandler(),
    )
    expected = (("health/live", "ok"), ("health/ready", "ready"))
    for path, expected_status in expected:
        request = urllib.request.Request(
            f"{base_url.rstrip('/')}/{path}",
            method="GET",
        )
        try:
            with opener.open(request, timeout=timeout_seconds) as response:
                if response.status != 200:
                    raise DeploymentCheckError([f"gateway_{path.replace('/', '_')}_failed"])
                payload = json.loads(response.read(4097))
        except DeploymentCheckError:
            raise
        except (
            OSError,
            UnicodeError,
            urllib.error.URLError,
            json.JSONDecodeError,
            ValueError,
        ):
            raise DeploymentCheckError(
                [f"gateway_{path.replace('/', '_')}_failed"]
            ) from None
        if not isinstance(payload, dict) or payload.get("status") != expected_status:
            raise DeploymentCheckError(
                [f"gateway_{path.replace('/', '_')}_failed"]
            )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate the DSH gateway and QQBot deployment boundary.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "config.json",
        help="QQBot config.json to validate.",
    )
    parser.add_argument(
        "--require-ready",
        action="store_true",
        help="Also require the configured gateway live and ready endpoints.",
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
    args = parser.parse_args()

    try:
        ai_config = load_ai_config(args.config)
        gateway_settings = GatewaySettings.from_env(project_root=PROJECT_ROOT)
        report = validate_deployment(
            ai_config,
            gateway_settings,
            os.environ,
            project_root=PROJECT_ROOT,
            allow_debug=args.allow_debug,
            allowed_enabled_domains=args.allow_enabled_domains,
        )
        if args.require_ready:
            probe_gateway_ready(ai_config.dsh_gateway_url)
    except ConfigError:
        print("DSH deployment check failed: bot_config_invalid", file=sys.stderr)
        return 1
    except GatewaySettingsError:
        print("DSH deployment check failed: gateway_settings_invalid", file=sys.stderr)
        return 1
    except DeploymentCheckError as error:
        print(
            f"DSH deployment check failed: {', '.join(error.codes)}",
            file=sys.stderr,
        )
        return 1

    for check in report.checks:
        print(f"OK {check}")
    if args.require_ready:
        print("OK gateway_health=ready")
    print("DSH deployment preflight: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
