"""Exercise P1 decisions and durable replay with synthetic messages, without QQ."""
from __future__ import annotations

import argparse
import json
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

from nyar_bot.ai.dsh_gateway_client import DshGatewayClient, DshGatewayClientConfig
from nyar_bot.ai.reply_decision import decision_snapshot_id
from nyar_bot.ai.decision_window import split_messages
from services.dsh_gateway.api import create_app
from services.dsh_gateway.contracts import SubmitRequest
from services.dsh_gateway.settings import GatewaySettings, GatewaySettingsError
from tools.check_dsh_profile import main as check_profile
from tools.run_dsh_stack import DshStackConfigurationError, load_powershell_environment


class DecisionProbeError(RuntimeError):
    pass


CASES = (
    ("private_question", "private", (("probe-user", "助手，请帮我计算 7 加 8，告诉我结果。"),), "reply"),
    ("group_between_members", "group", (("member-a", "小乙，刚才发给你的文件收到了吗？"),
                                       ("member-b", "收到了小甲，谢谢你，这件事已经处理好了。")), "silence"),
    ("group_direct_help", "group", (("member-a", "助手，请帮我们解释一下 Python 列表和元组的主要区别。"),), "reply"),
)


def case_payload(case, *, timeout_seconds: float, complete_cycles: bool = False) -> dict:
    label, kind, messages, _expected = case
    now = datetime.now(timezone.utc)
    nonce = uuid.uuid4().hex
    scope = {"kind": kind, "scope_id": "probe-user" if kind == "private" else f"probe-{label}"}
    items = [
        {"message_id": f"{nonce}-{index}", "sender": {"sender_id": sender, "display_name": sender},
         "occurred_at": now.isoformat(), "text": text}
        for index, (sender, text) in enumerate(messages)
    ]
    anchor = items[-1]
    groups = split_messages(items)
    data = SubmitRequest.model_validate({
        "bot_id": "nyar-decision-probe", "event_id": nonce, "idempotency_key": nonce,
        "scope": scope, "sender": anchor["sender"], "source_message_id": anchor["message_id"],
        "occurred_at": now, "deadline_at": now + timedelta(seconds=timeout_seconds + 10),
        "trigger": "window_batch", "batch_id": nonce, "text": anchor["text"], "window_messages": groups[-1],
    }).model_dump(mode="json")
    data["decision_options"] = {
        "capability": "context_decision_v1",
        "cycle": {"bot_id": data["bot_id"], "scope": scope, "cycle_id": nonce,
                  "snapshot_id": decision_snapshot_id(bot_id=data["bot_id"], scope=scope,
                      state_revision=1, messages=items),
                  "state_revision": 1, "message_count": len(items)},
        "policy": {"policy_version": "private_active_v1" if kind == "private" else "group_restrained_v1",
                   "prompt_version": "decision_prompt_v2" if complete_cycles else "decision_prompt_v1"},
    }
    if complete_cycles:
        data["read_segments"] = [{"messages": group} for group in groups[:-1]]
        data["history"] = []
    return data


def run_probe(settings: GatewaySettings, *, runner_factory=None, complete_cycles: bool = False) -> dict:
    headers = {"Authorization": f"Bearer {settings.auth_token}"}
    saved = []
    results = []
    bot = DshGatewayClient(DshGatewayClientConfig(bot_id="nyar-decision-probe"))
    for epoch in range(2):
        app = create_app(settings, runner=runner_factory() if runner_factory else None)
        with TestClient(app) as client:
            deadline = time.monotonic() + settings.initialize_timeout_seconds + 5
            while client.get("/health/ready").status_code != 200:
                if time.monotonic() >= deadline:
                    raise DecisionProbeError("gateway readiness timed out")
                time.sleep(0.1)
            if epoch == 1:
                for data, previous in saved:
                    repeated = client.post("/v1/requests", json=data, headers=headers)
                    if repeated.status_code != 202 or repeated.json()["request_id"] != previous["request_id"]:
                        raise DecisionProbeError("repeated request changed identity")
                    restored = client.get(f"/v1/requests/{previous['request_id']}", headers=headers)
                    if restored.status_code != 200 or restored.json() != previous:
                        raise DecisionProbeError("persisted decision changed after restart")
                print("restart_query=passed repeated_submit=passed", flush=True)
                continue
            cases = CASES
            if complete_cycles:
                messages = (("probe-user", "请记住本轮起始记号 NYAR_CYCLE_7319。"),)
                messages += tuple(("probe-user", f"背景记录 {i}：这只是本轮需要读取的数据。") for i in range(1, 51))
                messages += (("probe-user", "助手，请只回复本轮第一条消息中的起始记号。"),)
                cases += (("segmented_recall", "private", messages, "reply"),)
            for case in cases:
                data = case_payload(case, timeout_seconds=settings.request_timeout_seconds, complete_cycles=complete_cycles)
                started = time.monotonic()
                accepted = client.post("/v1/requests", json=data, headers=headers)
                if accepted.status_code != 202:
                    raise DecisionProbeError("synthetic request was not accepted")
                request_id = accepted.json()["request_id"]
                deadline = started + settings.request_timeout_seconds + settings.initialize_timeout_seconds + 10
                while True:
                    response = client.get(f"/v1/requests/{request_id}", headers=headers)
                    if response.status_code != 200:
                        raise DecisionProbeError("decision polling failed")
                    view = response.json()
                    if view["status"] in {"succeeded", "failed", "cancelled", "expired"}:
                        break
                    if time.monotonic() >= deadline:
                        raise DecisionProbeError("decision polling timed out")
                    time.sleep(0.1)
                if view["status"] != "succeeded":
                    code = (view.get("error") or {}).get("code")
                    known = {"invalid_decision", "timeout", "empty_response", "dsh_failed", "dsh_unavailable"}
                    raise DecisionProbeError("model request failed: " + (code if code in known else "other"))
                parsed = bot.parse_decision_result(view, request_id=request_id,
                    cycle=data["decision_options"]["cycle"], policy=data["decision_options"]["policy"],
                    source_message_id=data["source_message_id"], deadline_at=datetime.fromisoformat(data["deadline_at"]))
                if parsed.decision.decision != case[3]:
                    raise DecisionProbeError("synthetic case chose an unexpected decision")
                if case[0] == "segmented_recall" and "NYAR_CYCLE_7319" not in (parsed.decision.reply_text or ""):
                    raise DecisionProbeError("first segment recall failed")
                record = app.state.gateway_service.store.get_request(request_id)
                result = {"case": case[0], "decision": parsed.decision.decision,
                          "reason_code": parsed.decision.reason_code, "policy_version": parsed.policy_version,
                          "prompt_version": parsed.prompt_version, "execution_sha256": record.execution.content_sha256,
                          "reading_segments": len(record.execution.reading_prompts),
                          "duration_ms": round((time.monotonic() - started) * 1000)}
                results.append(result)
                saved.append((data, view))
                print(f"case={case[0]} decision={parsed.decision.decision} protocol=passed persistence=passed", flush=True)
    return {"checked_at": datetime.now(timezone.utc).isoformat(), "provider": settings.provider,
            "model": settings.model, "cases": results, "restart_query": "passed", "repeated_submit": "passed"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway-env", type=Path, default=PROJECT_ROOT / "data/dsh_gateway/gateway-env.ps1")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--complete-cycles", action="store_true", help="Exercise P2 context and multi-segment reading.")
    args = parser.parse_args()
    values = dict(os.environ)
    values.update(load_powershell_environment(args.gateway_env))
    original = GatewaySettings.from_env(values, project_root=PROJECT_ROOT)
    with tempfile.TemporaryDirectory(prefix="nyar-decision-probe-") as temporary:
        root = Path(temporary)
        home = root / "home"
        home.mkdir()
        for relative in (Path("settings.yaml"), Path("profiles/sdk/cordis.patch.yml")):
            source = original.dsh_home / relative
            if source.is_file():
                destination = home / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, destination)
        settings = replace(original, dsh_home=home, workspace_root=root / "workspace",
            database_path=root / "gateway.sqlite3", auth_token=uuid.uuid4().hex,
            environment="decision-probe", instance_id="", debug=False)
        check_args = ["--dsh-home", str(home), "--patch", str(settings.profile_patch)]
        if settings.dsh_bin is not None:
            check_args += ["--dsh-bin", str(settings.dsh_bin)]
        check_profile(check_args)
        report = run_probe(settings, complete_cycles=args.complete_cycles)
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (GatewaySettingsError, DshStackConfigurationError, OSError, TimeoutError, RuntimeError, ValueError) as error:
        reason = str(error) if isinstance(error, DecisionProbeError) else type(error).__name__
        print(f"Decision probe failed ({reason})", file=sys.stderr)
        raise SystemExit(1) from None
