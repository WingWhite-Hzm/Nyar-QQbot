import argparse
import asyncio
import os
import socket
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import uvicorn

from nyar_bot.ai.dsh_gateway_client import DshGatewayClient, DshGatewayClientConfig
from nyar_bot.core.context import MessageContext
from services.dsh_gateway.api import create_app
from services.dsh_gateway.runner import RunnerResult
from services.dsh_gateway.settings import GatewaySettings


class SmokeRunner:
    @property
    def ready(self) -> bool:
        return True

    def start(self) -> None:
        pass

    def run(self, prompt: str, *, session_id: str) -> RunnerResult:
        if "QQBOT_CLIENT_SAFE_OK" not in prompt:
            raise RuntimeError("QQBot client smoke prompt was not preserved")
        if not session_id.startswith("nyar-smoke-private-"):
            raise RuntimeError("QQBot client smoke scope was not isolated")
        return RunnerResult(text="QQBOT_CLIENT_SAFE_OK", finish_reason="completed")

    def cancel_current(self) -> None:
        pass

    def close(self) -> None:
        pass


def _reserve_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _wait_until_started(server: uvicorn.Server, thread: threading.Thread) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if server.started:
            return
        if not thread.is_alive():
            break
        time.sleep(0.05)
    raise RuntimeError("DSH gateway HTTP server did not start")


async def _exercise_client(port: int, token_env: str) -> None:
    client = DshGatewayClient(
        DshGatewayClientConfig(
            base_url=f"http://127.0.0.1:{port}",
            token_env=token_env,
            bot_id="nyar-qqbot-smoke",
            poll_interval_seconds=0.05,
            http_timeout_seconds=2,
            request_timeout_seconds=10,
        )
    )
    message_id = f"message-{uuid.uuid4().hex}"
    context = MessageContext(
        chat_type="private",
        event_type="c2c_message_create",
        chat_id="smoke-user",
        private_id="smoke-user",
        user_id="smoke-user",
        content="请只回复 QQBOT_CLIENT_SAFE_OK",
        clean_content="请只回复 QQBOT_CLIENT_SAFE_OK",
        message_id=message_id,
        timestamp="",
    )
    reply = await client.generate_reply(context, display_name="测试用户")
    if reply.text != "QQBOT_CLIENT_SAFE_OK":
        raise RuntimeError("DSH gateway returned an unexpected QQBot client reply")
    if reply.reply_to_message_id != message_id:
        raise RuntimeError("DSH gateway changed the QQ reply target")

    await client.record_delivery(
        reply.action_id,
        status="sent",
        platform_message_id=f"delivery-{uuid.uuid4().hex}",
    )
    print("status=succeeded")
    print(f"reply={reply.text}")
    print("delivery=sent")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Exercise the QQBot DSH client against a real loopback HTTP gateway."
    )
    parser.add_argument(
        "--dsh-home",
        type=Path,
        default=PROJECT_ROOT / "data" / "dsh_sdk_home",
    )
    args = parser.parse_args()

    token_env = "NYAR_DSH_GATEWAY_SMOKE_TOKEN"
    token = "qqbot-client-smoke-" + uuid.uuid4().hex
    previous_token = os.environ.get(token_env)
    port = _reserve_loopback_port()
    try:
        os.environ[token_env] = token
        with tempfile.TemporaryDirectory(prefix="nyar-dsh-qqbot-smoke-") as temp_dir:
            temp_root = Path(temp_dir)
            settings = GatewaySettings(
                auth_token=token,
                dsh_home=args.dsh_home.resolve(),
                workspace_root=temp_root / "workspace",
                database_path=temp_root / "gateway.sqlite3",
                profile_patch=(
                    PROJECT_ROOT
                    / "services"
                    / "dsh_gateway"
                    / "profile"
                    / "nyar-chat.patch.yml"
                ).resolve(),
                provider="smoke",
                model="smoke",
                credential_env="SMOKE_API_KEY",
                credential_value="local",
                environment="smoke",
                request_timeout_seconds=10,
                runner_retry_seconds=0.05,
            )
            app = create_app(settings, runner=SmokeRunner())
            server = uvicorn.Server(
                uvicorn.Config(
                    app,
                    host="127.0.0.1",
                    port=port,
                    log_level="warning",
                    access_log=False,
                )
            )
            server_thread = threading.Thread(
                target=server.run,
                name="dsh-qqbot-smoke-http",
                daemon=True,
            )
            try:
                server_thread.start()
                _wait_until_started(server, server_thread)
                asyncio.run(_exercise_client(port, token_env))
            finally:
                server.should_exit = True
                server_thread.join(timeout=10)
                if server_thread.is_alive():
                    raise RuntimeError("DSH gateway HTTP server did not stop")
    finally:
        if previous_token is None:
            os.environ.pop(token_env, None)
        else:
            os.environ[token_env] = previous_token
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, OSError, TimeoutError) as error:
        print(f"QQBot DSH client smoke failed: {error}", file=sys.stderr)
        raise SystemExit(1) from error
