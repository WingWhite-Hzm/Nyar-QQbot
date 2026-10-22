"""Verify scoped conversations across gateway/SDK restarts without connecting QQ."""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
import time
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fastapi.testclient import TestClient

from services.dsh_gateway.api import create_app
from services.dsh_gateway.settings import GatewaySettings, GatewaySettingsError
from tools.check_dsh_profile import main as check_profile
from tools.run_dsh_stack import DshStackConfigurationError, load_powershell_environment


class RecoveryProbeError(RuntimeError):
    pass


def run_probe(settings: GatewaySettings) -> int:
    """Use synthetic private/group scopes and compare their actual stored IDs."""
    headers = {"Authorization": f"Bearer {settings.auth_token}"}
    scopes = (("private", "probe-a"), ("group", "probe-a"), ("group", "probe-b"))
    markers = {scope: "NYAR_" + uuid.uuid4().hex[:12].upper() for scope in scopes}
    session_ids: dict[tuple[str, str], str] = {}
    turns = 0

    for epoch in range(2):
        app = create_app(settings)
        with TestClient(app) as client:
            deadline = time.monotonic() + settings.initialize_timeout_seconds + 5
            while client.get("/health/ready").status_code != 200:
                if time.monotonic() >= deadline:
                    raise RecoveryProbeError("gateway readiness timed out")
                time.sleep(0.1)

            # Interleave domains, then recall without supplying any marker.
            for scope in (*scopes, *reversed(scopes)):
                first = epoch == 0 and scope not in session_ids
                text = (
                    f"Remember the secret marker {markers[scope]}. Reply only READY. /no_think"
                    if first else
                    "Reply only the secret marker I asked you to remember. /no_think"
                )
                now = datetime.now(timezone.utc)
                nonce = uuid.uuid4().hex
                payload = {
                    "bot_id": "nyar-recovery-probe",
                    "event_id": nonce,
                    "idempotency_key": nonce,
                    "scope": {"kind": scope[0], "scope_id": scope[1]},
                    "sender": {"sender_id": "probe-user", "display_name": "Probe"},
                    "source_message_id": nonce,
                    "occurred_at": now.isoformat(),
                    "deadline_at": (
                        now + timedelta(seconds=settings.request_timeout_seconds + 10)
                    ).isoformat(),
                    "trigger": "private_message" if scope[0] == "private" else "group_keyword",
                    "text": text,
                }
                accepted = client.post("/v1/requests", json=payload, headers=headers)
                if accepted.status_code != 202:
                    raise RecoveryProbeError("request was not accepted")
                request_id = accepted.json()["request_id"]
                deadline = time.monotonic() + settings.request_timeout_seconds + 10
                while True:
                    response = client.get(f"/v1/requests/{request_id}", headers=headers)
                    if response.status_code != 200:
                        raise RecoveryProbeError("request polling failed")
                    result = response.json()
                    if result["status"] in {"succeeded", "failed", "cancelled", "expired"}:
                        break
                    if time.monotonic() >= deadline:
                        raise RecoveryProbeError("request polling timed out")
                    time.sleep(0.1)
                if result["status"] != "succeeded":
                    # Fixed output only; exception details and model content stay private.
                    raise RecoveryProbeError("model turn did not succeed")
                expected = "READY" if first else markers[scope]
                if result["action"]["text"].strip() != expected:
                    raise RecoveryProbeError("scoped context recall failed")
                stored_id = app.state.gateway_service.store.get_request(request_id).session_id
                if scope in session_ids and session_ids[scope] != stored_id:
                    raise RecoveryProbeError("same scope changed session identity")
                session_ids[scope] = stored_id
                if len(set(session_ids.values())) != len(session_ids):
                    raise RecoveryProbeError("different scopes shared a session")
                turns += 1
                print(
                    f"epoch={epoch + 1} turn={turns} scope_kind={scope[0]} "
                    "reply=OK session_identity=OK",
                    flush=True,
                )
        # TestClient shutdown stops the worker and closes its DSH subprocess.
        print(f"epoch={epoch + 1} gateway_stopped=OK", flush=True)
    print(f"turns={turns} scopes={len(scopes)} restart_recall=OK")
    return turns


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--gateway-env", type=Path,
        default=PROJECT_ROOT / "data" / "dsh_gateway" / "gateway-env.ps1",
    )
    args = parser.parse_args()
    values = dict(os.environ)
    values.update(load_powershell_environment(args.gateway_env))
    original = GatewaySettings.from_env(values, project_root=PROJECT_ROOT)
    # Copy settings/overrides for the selected provider, never existing sessions.
    # The safety overlay and version gate still run against the resulting profile.
    with tempfile.TemporaryDirectory(prefix="nyar-session-recovery-") as temp:
        root = Path(temp)
        home = root / "home"
        home.mkdir()
        provider_settings = original.dsh_home / "settings.yaml"
        if provider_settings.is_file():
            shutil.copyfile(provider_settings, home / "settings.yaml")
        profile_patch = original.dsh_home / "profiles" / "sdk" / "cordis.patch.yml"
        if profile_patch.is_file():
            target = home / "profiles" / "sdk" / "cordis.patch.yml"
            target.parent.mkdir(parents=True)
            shutil.copyfile(profile_patch, target)
        settings = replace(
            original,
            auth_token=uuid.uuid4().hex,
            dsh_home=home,
            workspace_root=root / "workspace",
            database_path=root / "gateway.sqlite3",
            environment="recovery-probe",
            instance_id="",
            debug=False,
            system_prompt="Follow the user's exact response format. Do not use tools.",
        )
        # Fail closed on version or safety-overlay mismatch before any model call.
        check_args = [
            "--dsh-home", str(home), "--patch", str(settings.profile_patch),
        ]
        if settings.dsh_bin is not None:
            check_args += ["--dsh-bin", str(settings.dsh_bin)]
        check_profile(check_args)
        run_probe(settings)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (
        RecoveryProbeError, GatewaySettingsError, DshStackConfigurationError,
        OSError, TimeoutError, RuntimeError,
    ) as error:
        # Only our fixed diagnostic messages are safe to print, not SDK errors.
        reason = str(error) if isinstance(error, RecoveryProbeError) else type(error).__name__
        print(f"Session recovery probe failed ({reason})", file=sys.stderr)
        raise SystemExit(1) from None
