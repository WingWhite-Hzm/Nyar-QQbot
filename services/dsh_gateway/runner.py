from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

from deepseek_harness import DeepSeekHarness, Session
from deepseek_harness.errors import HarnessError, JsonRpcError, TransportClosedError

from services.dsh_gateway.settings import GatewaySettings


class RunnerError(RuntimeError):
    """Base class for safe gateway-facing DSH runner failures."""


class RunnerUnavailableError(RunnerError):
    pass


class RunnerTimeoutError(RunnerError):
    pass


class RunnerFailedError(RunnerError):
    pass


class RunnerEmptyResponseError(RunnerError):
    pass


class RunnerInvalidDecisionError(RunnerError):
    pass


@dataclass(frozen=True, slots=True)
class RunnerResult:
    text: str
    finish_reason: str


class RunnerProtocol(Protocol):
    @property
    def ready(self) -> bool: ...

    def start(self) -> None: ...

    def run(self, prompt: str, *, session_id: str) -> RunnerResult: ...

    def run_decision(self, prompt: str, *, session_id: str, system_prompt: str) -> RunnerResult: ...

    def run_decision_cycle(self, prompt: str, *, session_id: str, system_prompt: str,
                           reading_prompts: tuple[str, ...], deadline_at: datetime) -> RunnerResult: ...

    def cancel_current(self) -> None: ...

    def close(self) -> None: ...


_THINK_BLOCK = re.compile(r"<think\b[^>]*>.*?</think\s*>", re.IGNORECASE | re.DOTALL)
_log = logging.getLogger(__name__)


def normalize_reply(text: str) -> str:
    """Remove model-internal reasoning tags before a response can reach QQ."""

    normalized = _THINK_BLOCK.sub("", text).strip()
    return normalized


class DshSdkRunner:
    """Own one reusable DSH subprocess; all normal calls come from one worker."""

    def __init__(self, settings: GatewaySettings):
        self.settings = settings
        self._state_lock = threading.RLock()
        self._harness: DeepSeekHarness | None = None
        self._sessions: dict[str, Session] = {}
        self._system_prompt: str | None = None

    @property
    def ready(self) -> bool:
        with self._state_lock:
            return self._harness is not None

    def start(self) -> None:
        self._start(self.settings.system_prompt)

    def _start(self, system_prompt: str) -> None:
        with self._state_lock:
            if self._harness is not None and self._system_prompt == system_prompt:
                return
            if self._harness is not None:
                self._recycle()
            self.settings.prepare_runtime_directories()
            harness = DeepSeekHarness(
                dsh_bin=str(self.settings.dsh_bin) if self.settings.dsh_bin else None,
                dsh_home=str(self.settings.dsh_home.expanduser().resolve()),
                cwd=str(self.settings.workspace_root.expanduser().resolve()),
                runtime_cwd=str(self.settings.workspace_root.expanduser().resolve()),
                profile="sdk",
                patches=(str(self.settings.profile_patch.expanduser().resolve()),),
                provider=self.settings.provider,
                model=self.settings.model,
                max_tokens=self.settings.max_tokens,
                initialize_timeout_seconds=self.settings.initialize_timeout_seconds,
                request_timeout_seconds=self.settings.request_timeout_seconds,
                shutdown_timeout_seconds=self.settings.shutdown_timeout_seconds,
                env={
                    "DSH_PERMISSION_MODE": "read-only",
                    "DSH_SYSTEM_PROMPT": system_prompt,
                    self.settings.credential_env: self.settings.credential_value,
                },
            )
            if not callable(getattr(harness, "resume_session", None)):
                _log.error(
                    "event=dsh_runner_incompatible reason=session_resume_missing "
                    "required_version=0.2.1rc2"
                )
                raise RunnerUnavailableError("DSH SDK must support session restoration")
            try:
                harness.start()
            except (HarnessError, OSError, TimeoutError) as error:
                harness.close()
                raise RunnerUnavailableError("DSH runtime failed to initialize") from error
            self._harness = harness
            self._system_prompt = system_prompt

    def run(self, prompt: str, *, session_id: str) -> RunnerResult:
        return self._run(prompt, session_id=session_id, system_prompt=self.settings.system_prompt, structured=False)

    def run_decision(self, prompt: str, *, session_id: str, system_prompt: str) -> RunnerResult:
        return self._run(prompt, session_id=session_id, system_prompt=system_prompt, structured=True)

    def run_decision_cycle(self, prompt: str, *, session_id: str, system_prompt: str,
                           reading_prompts: tuple[str, ...], deadline_at: datetime) -> RunnerResult:
        return self._run(prompt, session_id=session_id, system_prompt=system_prompt, structured=True,
                         reading_prompts=reading_prompts, deadline_at=deadline_at)

    def _run(self, prompt: str, *, session_id: str, system_prompt: str, structured: bool,
             reading_prompts: tuple[str, ...] = (), deadline_at: datetime | None = None) -> RunnerResult:
        self._start(system_prompt)
        with self._state_lock:
            harness = self._harness
            sessions = self._sessions
        if harness is None:
            raise RunnerUnavailableError("DSH runtime is unavailable")

        try:
            session = None if structured else sessions.get(session_id)
            if session is None:
                if structured:
                    # Never resume hidden decision history or replay an uncertain turn.
                    session = harness.start_session(session_id)
                    session.get_working_directory()
                else:
                    session = self._open_session(harness, session_id)
                    sessions[session_id] = session
            for index, reading in enumerate(reading_prompts, 1):
                if deadline_at is not None and datetime.now(timezone.utc) >= deadline_at:
                    raise RunnerTimeoutError("decision reading deadline elapsed")
                partial = session.run(reading)
                if partial.finish_reason != "completed" or partial.final_response.strip() != f"READ_SEGMENT_{index}_OK":
                    raise RunnerInvalidDecisionError("incomplete decision reading")
            if reading_prompts and deadline_at is not None and datetime.now(timezone.utc) >= deadline_at:
                raise RunnerTimeoutError("decision reading deadline elapsed")
            # At most one final decision; partial reading never creates a reply.
            result = session.run(prompt)
        except TimeoutError as error:
            self._recycle()
            raise RunnerTimeoutError("DSH request timed out") from error
        except TransportClosedError as error:
            self._recycle()
            raise RunnerUnavailableError("DSH runtime closed unexpectedly") from error
        except HarnessError as error:
            _log.warning("event=dsh_runner_request_failed reason=sdk_error")
            self._recycle()
            raise RunnerFailedError("DSH request failed") from error
        except OSError as error:
            self._recycle()
            raise RunnerUnavailableError("DSH runtime transport failed") from error

        finish_reason = result.finish_reason or "unknown"
        if finish_reason != "completed":
            # Do not log arbitrary SDK strings, prompts, or exception details.
            reason = finish_reason if finish_reason in {"max-tokens", "error", "cancelled"} else "other"
            _log.warning("event=dsh_runner_request_failed reason=%s", reason)
            raise RunnerFailedError(f"DSH turn ended with {finish_reason}")
        # JSON is validated by the decision parser, never repaired with text regexes.
        response = result.final_response.strip() if structured else normalize_reply(result.final_response)
        if not response:
            raise RunnerEmptyResponseError("DSH returned an empty response")
        return RunnerResult(text=response, finish_reason=finish_reason)

    @staticmethod
    def _open_session(harness: DeepSeekHarness, session_id: str) -> Session:
        session = harness.start_session(session_id)
        try:
            # In pinned SDK 0.2.1rc2 this materializes a new session without a
            # model turn. A persisted ID must be explicitly resumed instead.
            session.get_working_directory()
        except JsonRpcError as error:
            if error.code != -32603 or error.message != f'session "{session_id}" already exists':
                raise
            try:
                session = harness.resume_session(session_id)
            except HarnessError:
                _log.warning("event=dsh_session_open_failed reason=resume_failed")
                raise
            _log.info("event=dsh_session_opened mode=resumed")
        else:
            _log.info("event=dsh_session_opened mode=created")
        return session

    def cancel_current(self) -> None:
        self._recycle()

    def close(self) -> None:
        self._recycle()

    def _recycle(self) -> None:
        with self._state_lock:
            harness = self._harness
            self._harness = None
            self._system_prompt = None
            # Never reuse a Python handle bound to a stopped runtime.
            self._sessions = {}
        if harness is not None:
            try:
                harness.close()
            except (HarnessError, OSError, TimeoutError):
                pass
