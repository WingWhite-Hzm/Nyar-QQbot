from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from nyar_bot.config import AiConfig
from nyar_bot.ai.reply_window import WindowBatch
from nyar_bot.ai.reply_decision import (
    CONTEXT_DECISION_CAPABILITY, DecisionProtocolError, ReplyDecision,
)
from nyar_bot.core.context import MessageContext


_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")
_ENV_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PENDING_STATUSES = {"queued", "running"}
_DELIVERY_STATUSES = {"sent", "failed", "expired", "uncertain"}
_MAX_RESPONSE_BYTES = 1024 * 1024


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file_pointer, code, message, headers, new_url):
        return None


class DshGatewayError(RuntimeError):
    """Base class for safe, user-presentable gateway client failures."""


class DshGatewayConfigurationError(DshGatewayError):
    pass


class DshGatewayUnavailableError(DshGatewayError):
    pass


class DshGatewayTimeoutError(DshGatewayError):
    pass


class DshGatewayProtocolError(DshGatewayError):
    pass


class DshGatewayRequestError(DshGatewayError):
    def __init__(self, code: str, *, retryable: bool = False):
        self.code = code
        self.retryable = retryable
        super().__init__(f"DSH gateway request failed ({code})")


@dataclass(frozen=True, slots=True)
class DshGatewayClientConfig:
    base_url: str = "http://127.0.0.1:8765"
    token_env: str = "NYAR_DSH_GATEWAY_TOKEN"
    bot_id: str = "nyar-qqbot"
    poll_interval_seconds: float = 0.25
    http_timeout_seconds: float = 10.0
    request_timeout_seconds: float = 300.0

    @classmethod
    def from_ai_config(cls, config: AiConfig) -> "DshGatewayClientConfig":
        return cls(
            base_url=config.dsh_gateway_url,
            token_env=config.dsh_gateway_token_env,
            bot_id=config.dsh_bot_id,
            poll_interval_seconds=config.dsh_poll_interval_seconds,
            http_timeout_seconds=config.dsh_http_timeout_seconds,
            request_timeout_seconds=config.timeout_seconds,
        )

    def validate(self) -> None:
        parsed = urllib.parse.urlsplit(self.base_url)
        if parsed.scheme != "http" or not parsed.hostname:
            raise DshGatewayConfigurationError(
                "DSH gateway URL must be an HTTP loopback address"
            )
        if parsed.username is not None or parsed.password is not None:
            raise DshGatewayConfigurationError(
                "DSH gateway URL must not contain credentials"
            )
        if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            raise DshGatewayConfigurationError(
                "DSH gateway URL must not contain a path, query or fragment"
            )
        if not _is_loopback_host(parsed.hostname):
            raise DshGatewayConfigurationError(
                "DSH gateway URL must use localhost or a loopback IP"
            )
        if not _ENV_NAME_PATTERN.fullmatch(self.token_env):
            raise DshGatewayConfigurationError(
                "DSH gateway token environment name is invalid"
            )
        if not _ID_PATTERN.fullmatch(self.bot_id) or len(self.bot_id) > 128:
            raise DshGatewayConfigurationError("DSH bot ID is invalid")
        for name, value in (
            ("poll interval", self.poll_interval_seconds),
            ("HTTP timeout", self.http_timeout_seconds),
            ("request timeout", self.request_timeout_seconds),
        ):
            if value <= 0:
                raise DshGatewayConfigurationError(f"DSH {name} must be positive")

    def auth_token(self) -> str:
        token = os.getenv(self.token_env, "").strip()
        if len(token) < 32:
            raise DshGatewayConfigurationError(
                f"DSH gateway token is missing or too short in {self.token_env}"
            )
        return token

    def endpoint(self, path: str) -> str:
        return f"{self.base_url.rstrip('/')}/{path.lstrip('/')}"


@dataclass(frozen=True, slots=True)
class DshGatewayReply:
    request_id: str
    action_id: str
    text: str
    reply_to_message_id: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class DshGatewayDecision:
    """三期已持久化的有效决策；reply 为空仅表示合法沉默。"""
    request_id: str
    cycle_id: str
    snapshot_id: str
    policy_version: str
    prompt_version: str
    decided_at: datetime
    decision: ReplyDecision
    reply: DshGatewayReply | None


class DshGatewayClient:
    """Submit and poll the local DSH gateway without importing gateway runtime code."""

    def __init__(self, config: DshGatewayClientConfig):
        config.validate()
        self.config = config
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _NoRedirectHandler(),
        )

    @classmethod
    def from_ai_config(cls, config: AiConfig) -> "DshGatewayClient":
        return cls(DshGatewayClientConfig.from_ai_config(config))

    async def generate_reply(
        self,
        context: MessageContext,
        *,
        display_name: str = "",
    ) -> DshGatewayReply:
        self.config.auth_token()
        payload = self._submit_payload(context, display_name=display_name)
        return await self._generate_payload(payload, source_message_id=context.message_id)

    def parse_decision_result(
        self, view: dict, *, request_id: str, cycle: dict, policy: dict,
        source_message_id: str, deadline_at: datetime,
    ) -> DshGatewayDecision:
        """校验三期查询结果；Bot 调度尚未接入提交/轮询，不影响二期路径。"""
        expected_fields = {
            "protocol_version", "capability", "request_id", "status", "created_at", "updated_at",
            "cycle", "policy", "decision", "action", "error",
        }
        try:
            if (not isinstance(view, dict) or set(view) != expected_fields or
                    view["protocol_version"] != "1.0" or
                    view["capability"] != CONTEXT_DECISION_CAPABILITY or
                    view["request_id"] != request_id or view["status"] != "succeeded" or
                    view["error"] is not None or cycle["bot_id"] != self.config.bot_id):
                raise DecisionProtocolError("invalid decision response")
            # 用 JSON 精确比较类型，避免 True 与整数 1 相等而混过版本/数量校验。
            for field, expected in (("cycle", cycle), ("policy", policy)):
                if json.dumps(view[field], sort_keys=True, allow_nan=False) != json.dumps(expected, sort_keys=True, allow_nan=False):
                    raise DecisionProtocolError("decision correlation changed")
            created = _aware_datetime(view["created_at"], "created_at")
            decided = _aware_datetime(view["updated_at"], "updated_at")
            if decided < created:
                raise DecisionProtocolError("invalid decision timestamps")
            decision = ReplyDecision.from_payload(view["decision"])
            action = view["action"]
            reply = None
            if decision.decision == "silence":
                if action is not None:
                    raise DecisionProtocolError("silence cannot contain an action")
            else:
                if (not isinstance(action, dict) or set(action) != {
                    "action_id", "kind", "text", "reply_to_message_id", "expires_at",
                } or action["kind"] != "reply" or action["text"] != decision.reply_text or
                        action["reply_to_message_id"] != source_message_id):
                    raise DecisionProtocolError("invalid decision reply action")
                action_id = _required_string(action, "action_id")
                if len(action_id) > 128 or not _ID_PATTERN.fullmatch(action_id):
                    raise DecisionProtocolError("invalid decision action ID")
                expires = _aware_datetime(action["expires_at"], "expires_at")
                if expires > deadline_at:
                    raise DecisionProtocolError("decision extended the original deadline")
                # 恢复查询可能发生在过期后；先保留有效决策与已读事实，由发送层阻止过期投递。
                reply = DshGatewayReply(request_id, action_id, decision.reply_text, source_message_id, expires)
            return DshGatewayDecision(
                request_id, cycle["cycle_id"], cycle["snapshot_id"], policy["policy_version"],
                policy["prompt_version"], decided, decision, reply,
            )
        except (ValueError, TypeError, KeyError, RecursionError, DshGatewayProtocolError):
            raise DshGatewayProtocolError("DSH gateway returned an invalid decision result") from None

    async def generate_window_reply(self, batch: WindowBatch) -> DshGatewayReply:
        """提交已持久化的不可变批次，回复目标仍绑定批次内真实消息。"""
        capabilities = await self._request("GET", "/v1/capabilities")
        if "window_batch_v1" not in capabilities.get("capabilities", []):
            raise DshGatewayProtocolError("DSH gateway does not support message windows")
        payload = self._submit_payload(batch.context, display_name="")
        anchor = next(message for message in batch.messages
                      if message["message_id"] == batch.context.message_id)
        payload.update({
            "event_id": batch.batch_id,
            "idempotency_key": f"window:{batch.batch_id}",
            "batch_id": batch.batch_id,
            "window_messages": list(batch.messages),
            "sender": anchor["sender"],
            "occurred_at": anchor["occurred_at"],
            "deadline_at": datetime.fromtimestamp(batch.deadline_at, timezone.utc).isoformat(),
            "trigger": "window_keyword" if batch.urgent else "window_batch",
        })
        if batch.deadline_at <= time.time():
            raise DshGatewayTimeoutError("message window expired before submission")
        return await self._generate_payload(payload, source_message_id=batch.context.message_id)

    async def submit_decision(self, payload: dict) -> str:
        capabilities = await self._request("GET", "/v1/capabilities")
        if "context_decision_segments_v1" not in capabilities.get("capabilities", []):
            raise DshGatewayProtocolError("DSH gateway does not support complete decision cycles")
        accepted = await self._request("POST", "/v1/requests", payload)
        request_id = _required_string(accepted, "request_id")
        if len(request_id) > 128 or not _ID_PATTERN.fullmatch(request_id):
            raise DshGatewayProtocolError("invalid decision request ID")
        return request_id

    async def poll_decision(self, payload: dict, request_id: str) -> dict:
        # A transport timeout leaves a durable cycle to query again, never a new generation.
        deadline = time.monotonic() + self.config.request_timeout_seconds
        options = payload["decision_options"]
        while True:
            view = await self._request("GET", "/v1/requests/" + urllib.parse.quote(request_id, safe=""))
            if (view.get("request_id") != request_id or view.get("capability") != CONTEXT_DECISION_CAPABILITY
                    or any(json.dumps(view.get(k), sort_keys=True) != json.dumps(options[k], sort_keys=True)
                           for k in ("cycle", "policy"))):
                raise DshGatewayProtocolError("decision response correlation changed")
            status = view.get("status")
            if status == "succeeded":
                self.parse_decision_result(view, request_id=request_id, cycle=options["cycle"], policy=options["policy"],
                    source_message_id=payload["source_message_id"], deadline_at=_aware_datetime(payload["deadline_at"], "deadline_at"))
                return view
            if status in {"failed", "expired", "cancelled"}:
                if view.get("decision") is not None or view.get("action") is not None:
                    raise DshGatewayProtocolError("unsuccessful decision contains an outcome")
                return view
            if status not in _PENDING_STATUSES:
                raise DshGatewayProtocolError("unknown decision status")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DshGatewayTimeoutError("decision is still pending")
            await asyncio.sleep(min(self.config.poll_interval_seconds, remaining))

    async def _generate_payload(self, payload: dict, *, source_message_id: str) -> DshGatewayReply:
        deadline = time.monotonic() + self.config.request_timeout_seconds
        accepted = await self._request("POST", "/v1/requests", payload)
        request_id = _required_string(accepted, "request_id")
        if len(request_id) > 128 or not _ID_PATTERN.fullmatch(request_id):
            raise DshGatewayProtocolError("DSH gateway returned an invalid request ID")

        try:
            return await self._poll_reply(
                request_id,
                source_message_id=source_message_id,
                deadline=deadline,
            )
        except asyncio.CancelledError:
            with suppress(DshGatewayError):
                await asyncio.shield(self.cancel_request(request_id))
            raise
        except DshGatewayTimeoutError:
            with suppress(DshGatewayError):
                await asyncio.shield(self.cancel_request(request_id))
            raise

    async def cancel_request(self, request_id: str) -> dict[str, Any]:
        encoded_id = urllib.parse.quote(request_id, safe="")
        return await self._request("POST", f"/v1/requests/{encoded_id}/cancel")

    async def reset_session(self, context: MessageContext) -> int:
        scope_id = (
            context.group_id or context.chat_id
            if context.is_group_chat()
            else context.private_id or context.user_id or context.chat_id
        ).strip()
        if not scope_id or len(scope_id) > 256:
            raise DshGatewayProtocolError("QQ chat scope ID is missing or too long")
        result = await self._request(
            "POST",
            "/v1/sessions/reset",
            {
                "bot_id": self.config.bot_id,
                "scope": {"kind": context.chat_type, "scope_id": scope_id},
            },
        )
        generation = result.get("generation")
        if isinstance(generation, bool) or not isinstance(generation, int):
            raise DshGatewayProtocolError(
                "DSH gateway returned an invalid session generation"
            )
        if generation < 1:
            raise DshGatewayProtocolError(
                "DSH gateway returned an invalid session generation"
            )
        _aware_datetime(result.get("reset_at"), "reset_at")
        return generation

    async def record_delivery(
        self,
        action_id: str,
        *,
        status: str,
        platform_message_id: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        if status not in _DELIVERY_STATUSES:
            raise DshGatewayProtocolError("invalid DSH delivery status")
        if status != "sent" and not str(error_code or "").strip():
            raise DshGatewayProtocolError("non-sent DSH delivery requires an error code")
        payload = {
            "action_id": action_id,
            "status": status,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "platform_message_id": platform_message_id,
            "error_code": error_code,
            "error_message": error_message,
        }
        encoded_id = urllib.parse.quote(action_id, safe="")
        receipt = await self._request(
            "POST",
            f"/v1/deliveries/{encoded_id}/receipt",
            payload,
        )
        if receipt.get("action_id") != action_id or receipt.get("status") != status:
            raise DshGatewayProtocolError("DSH gateway returned an invalid delivery receipt")

    async def _poll_reply(
        self,
        request_id: str,
        *,
        source_message_id: str,
        deadline: float,
    ) -> DshGatewayReply:
        encoded_id = urllib.parse.quote(request_id, safe="")
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DshGatewayTimeoutError("DSH gateway request timed out")

            view = await self._request("GET", f"/v1/requests/{encoded_id}")
            status = str(view.get("status", ""))
            if status in _PENDING_STATUSES:
                await asyncio.sleep(min(self.config.poll_interval_seconds, remaining))
                continue
            if status == "succeeded":
                return self._parse_reply(
                    view,
                    request_id=request_id,
                    source_message_id=source_message_id,
                )
            if status == "failed":
                error = view.get("error")
                if not isinstance(error, dict):
                    raise DshGatewayProtocolError(
                        "DSH gateway failed without an error object"
                    )
                raise DshGatewayRequestError(
                    _safe_error_code(error.get("code")),
                    retryable=bool(error.get("retryable", False)),
                )
            if status == "expired":
                raise DshGatewayTimeoutError("DSH gateway request expired")
            if status == "cancelled":
                raise DshGatewayRequestError("cancelled", retryable=True)
            raise DshGatewayProtocolError("DSH gateway returned an unknown request status")

    def _parse_reply(
        self,
        view: dict[str, Any],
        *,
        request_id: str,
        source_message_id: str,
    ) -> DshGatewayReply:
        action = view.get("action")
        if not isinstance(action, dict) or action.get("kind") != "reply":
            raise DshGatewayProtocolError("DSH gateway returned an invalid reply action")
        reply_target = _required_string(action, "reply_to_message_id")
        if reply_target != source_message_id:
            raise DshGatewayProtocolError("DSH gateway changed the reply target")
        text = _required_string(action, "text").strip()
        if not text or len(text) > 12000:
            raise DshGatewayProtocolError("DSH gateway returned invalid reply text")
        action_id = _required_string(action, "action_id")
        if len(action_id) > 128 or not _ID_PATTERN.fullmatch(action_id):
            raise DshGatewayProtocolError("DSH gateway returned an invalid action ID")
        expires_at = _aware_datetime(action.get("expires_at"), "expires_at")
        if expires_at <= datetime.now(timezone.utc):
            raise DshGatewayTimeoutError("DSH gateway reply expired before delivery")
        return DshGatewayReply(
            request_id=request_id,
            action_id=action_id,
            text=text,
            reply_to_message_id=reply_target,
            expires_at=expires_at,
        )

    def _submit_payload(
        self,
        context: MessageContext,
        *,
        display_name: str,
    ) -> dict[str, Any]:
        message_id = context.message_id.strip()
        if not message_id or len(message_id) > 256:
            raise DshGatewayProtocolError("QQ message ID is missing or too long")
        text = context.clean_content.strip()
        if not text or len(text) > 12000:
            raise DshGatewayProtocolError("QQ message text is empty or too long")

        scope_id = (
            context.group_id or context.chat_id
            if context.is_group_chat()
            else context.private_id or context.user_id or context.chat_id
        ).strip()
        sender_id = (context.user_id or context.private_id or context.chat_id).strip()
        if not scope_id or len(scope_id) > 256:
            raise DshGatewayProtocolError("QQ chat scope ID is missing or too long")
        if not sender_id or len(sender_id) > 256:
            raise DshGatewayProtocolError("QQ sender ID is missing or too long")

        occurred_at = _context_timestamp(
            context.timestamp,
            fallback=datetime.now(timezone.utc),
        )
        digest = hashlib.sha256(
            f"{self.config.bot_id}\x1f{context.event_type}\x1f{message_id}".encode("utf-8")
        ).hexdigest()
        trigger = _trigger_for(context)
        normalized_display_name = display_name.strip()[:128] or None
        return {
            "bot_id": self.config.bot_id,
            "event_id": message_id,
            "idempotency_key": f"qq:{digest}",
            "scope": {"kind": context.chat_type, "scope_id": scope_id},
            "sender": {
                "sender_id": sender_id,
                "display_name": normalized_display_name,
            },
            "source_message_id": message_id,
            "occurred_at": occurred_at.isoformat(),
            "deadline_at": (
                occurred_at + timedelta(seconds=self.config.request_timeout_seconds)
            ).isoformat(),
            "trigger": trigger,
            "text": text,
        }

    async def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        token = self.config.auth_token()
        return await asyncio.to_thread(
            self._request_json,
            method,
            path,
            payload,
            token,
        )

    def _request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        token: str,
    ) -> dict[str, Any]:
        body = None
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
        }
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.config.endpoint(path),
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with self._opener.open(
                request,
                timeout=self.config.http_timeout_seconds,
            ) as response:
                raw_body_bytes = response.read(_MAX_RESPONSE_BYTES + 1)
                if len(raw_body_bytes) > _MAX_RESPONSE_BYTES:
                    raise DshGatewayProtocolError(
                        "DSH gateway response exceeded the size limit"
                    )
                raw_body = raw_body_bytes.decode("utf-8", errors="replace")
        except urllib.error.HTTPError as error:
            raw_body = error.read(_MAX_RESPONSE_BYTES + 1).decode(
                "utf-8",
                errors="replace",
            )
            code = f"http_{error.code}"
            retryable = error.code >= 500
            try:
                detail = json.loads(raw_body)
                if isinstance(detail, dict):
                    code = _safe_error_code(detail.get("code"), default=code)
                    retryable = bool(detail.get("retryable", retryable))
            except json.JSONDecodeError:
                pass
            raise DshGatewayRequestError(code, retryable=retryable) from error
        except urllib.error.URLError as error:
            if isinstance(error.reason, (TimeoutError, socket.timeout)):
                raise DshGatewayTimeoutError("DSH gateway HTTP request timed out") from error
            raise DshGatewayUnavailableError("DSH gateway is unavailable") from error
        except (TimeoutError, socket.timeout) as error:
            raise DshGatewayTimeoutError("DSH gateway HTTP request timed out") from error
        except OSError as error:
            raise DshGatewayUnavailableError("DSH gateway is unavailable") from error

        try:
            data = json.loads(raw_body)
        except json.JSONDecodeError as error:
            raise DshGatewayProtocolError("DSH gateway returned invalid JSON") from error
        if not isinstance(data, dict):
            raise DshGatewayProtocolError("DSH gateway returned a non-object response")
        return data


def _is_loopback_host(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _required_string(data: dict[str, Any], name: str) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not value.strip():
        raise DshGatewayProtocolError(f"DSH gateway response is missing {name}")
    return value.strip()


def _safe_error_code(value: Any, *, default: str = "unknown") -> str:
    code = str(value or "").strip()
    if len(code) > 128 or not _ID_PATTERN.fullmatch(code):
        return default
    return code


def _aware_datetime(value: Any, name: str) -> datetime:
    if not isinstance(value, str):
        raise DshGatewayProtocolError(f"DSH gateway response is missing {name}")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise DshGatewayProtocolError(
            f"DSH gateway returned an invalid {name}"
        ) from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise DshGatewayProtocolError(f"DSH gateway returned a naive {name}")
    return parsed.astimezone(timezone.utc)


def _context_timestamp(value: str, *, fallback: datetime) -> datetime:
    normalized = str(value or "").strip()
    if not normalized:
        return fallback
    try:
        if normalized.isdigit():
            raw_timestamp = int(normalized)
            if raw_timestamp > 10_000_000_000:
                raw_timestamp /= 1000
            return datetime.fromtimestamp(raw_timestamp, tz=timezone.utc)
        parsed = datetime.fromisoformat(normalized.replace("Z", "+00:00"))
        if parsed.tzinfo is not None and parsed.utcoffset() is not None:
            return parsed.astimezone(timezone.utc)
    except (OSError, OverflowError, ValueError):
        pass
    return fallback


def _trigger_for(context: MessageContext) -> str:
    if context.is_private_chat():
        return "private_message"
    if context.is_at or context.event_type == "group_at_message_create":
        return "group_at"
    return "group_keyword"
