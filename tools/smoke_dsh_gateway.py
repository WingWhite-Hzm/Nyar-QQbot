import argparse
import os
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fastapi.testclient import TestClient

from nyar_bot.ai.llama_server import LlamaServerManager
from nyar_bot.config import load_ai_config
from services.dsh_gateway.api import create_app
from services.dsh_gateway.settings import GatewaySettings


def main() -> int:
    parser = argparse.ArgumentParser(description="Exercise HTTP, queue and SDK layers with a real model.")
    parser.add_argument("--settings", type=Path, default=PROJECT_ROOT / "config.json")
    parser.add_argument("--dsh-home", type=Path, default=PROJECT_ROOT / "data" / "dsh_sdk_home")
    parser.add_argument("--provider", default="qwen")
    parser.add_argument("--dsh-bin", type=Path, default=os.environ.get("NYAR_DSH_BIN") or None)
    parser.add_argument("--credential-env", default="QWEN_API_KEY")
    parser.add_argument("--local-api-key", default="local")
    args = parser.parse_args()

    ai_config = load_ai_config(args.settings)
    token = "gateway-smoke-" + uuid.uuid4().hex
    settings = GatewaySettings(
        auth_token=token,
        dsh_home=args.dsh_home.resolve(),
        workspace_root=(PROJECT_ROOT / "data" / "dsh_gateway_workspace").resolve(),
        database_path=(PROJECT_ROOT / "data" / "dsh_gateway" / "smoke.sqlite3").resolve(),
        profile_patch=(
            PROJECT_ROOT / "services" / "dsh_gateway" / "profile" / "nyar-chat.patch.yml"
        ).resolve(),
        provider=args.provider,
        dsh_bin=args.dsh_bin,
        model=ai_config.model,
        credential_env=args.credential_env,
        credential_value=args.local_api_key,
        environment="smoke",
        max_tokens=1024,
        request_timeout_seconds=ai_config.timeout_seconds,
        runner_retry_seconds=0.25,
    )
    now = datetime.now(timezone.utc)
    smoke_scope_id = f"smoke-user-{uuid.uuid4().hex}"
    payload = {
        "bot_id": "nyar-smoke",
        "event_id": f"smoke-{uuid.uuid4().hex}",
        "idempotency_key": f"nyar-smoke:{uuid.uuid4().hex}",
        "scope": {"kind": "private", "scope_id": smoke_scope_id},
        "sender": {"sender_id": smoke_scope_id, "display_name": "测试用户"},
        "source_message_id": f"message-{uuid.uuid4().hex}",
        "occurred_at": now.isoformat(),
        "deadline_at": (now + timedelta(minutes=4)).isoformat(),
        "trigger": "private_message",
        "text": "这是网关连通性测试。请只回复 GATEWAY_SAFE_OK，不要添加其他内容。",
    }
    headers = {"Authorization": f"Bearer {token}"}

    with LlamaServerManager(ai_config):
        with TestClient(create_app(settings)) as client:
            ready_deadline = time.monotonic() + ai_config.server_startup_timeout_seconds
            while time.monotonic() < ready_deadline:
                if client.get("/health/ready").status_code == 200:
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("DSH gateway did not become ready")

            accepted = client.post("/v1/requests", json=payload, headers=headers)
            accepted.raise_for_status()
            request_id = accepted.json()["request_id"]
            request_deadline = time.monotonic() + ai_config.timeout_seconds
            while time.monotonic() < request_deadline:
                response = client.get(f"/v1/requests/{request_id}", headers=headers)
                response.raise_for_status()
                result = response.json()
                if result["status"] in {"succeeded", "failed", "cancelled", "expired"}:
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("DSH gateway request did not finish")

    if result["status"] != "succeeded":
        error_code = (result.get("error") or {}).get("code", "unknown")
        raise RuntimeError(
            f"DSH gateway smoke failed with status={result['status']} error={error_code}"
        )
    reply = result["action"]["text"]
    if "GATEWAY_SAFE_OK" not in reply:
        raise RuntimeError("DSH gateway returned an unexpected reply")
    if "<think" in reply.lower():
        raise RuntimeError("DSH gateway leaked a reasoning tag")
    print(f"status={result['status']}")
    print(f"reply={reply}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, TimeoutError) as error:
        print(f"DSH gateway smoke failed: {error}", file=sys.stderr)
        raise SystemExit(1) from error
