from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Protocol

from deepseek_harness import DeepSeekHarness
from deepseek_harness.errors import HarnessError, TransportClosedError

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


@dataclass(frozen=True, slots=True)
class RunnerResult:
    text: str
    finish_reason: str


class RunnerProtocol(Protocol):
    @property
    def ready(self) -> bool: ...

    def start(self) -> None: ...

    def run(self, prompt: str, *, session_id: str) -> RunnerResult: ...

    def cancel_current(self) -> None: ...

    def close(self) -> None: ...


_THINK_BLOCK = re.compile(r"<think\b[^>]*>.*?</think\s*>", re.IGNORECASE | re.DOTALL)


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

    @property
    def ready(self) -> bool:
        with self._state_lock:
            return self._harness is not None

    def start(self) -> None:
        with self._state_lock:
            if self._harness is not None:
                return
            self.settings.prepare_runtime_directories()
            harness = DeepSeekHarness(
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
                    "DSH_SYSTEM_PROMPT": self.settings.system_prompt,
                    self.settings.credential_env: self.settings.credential_value,
                },
            )
            try:
                harness.start()
            except (HarnessError, OSError, TimeoutError) as error:
                harness.close()
                raise RunnerUnavailableError("DSH runtime failed to initialize") from error
            self._harness = harness

    def run(self, prompt: str, *, session_id: str) -> RunnerResult:
        self.start()
        with self._state_lock:
            harness = self._harness
        if harness is None:
            raise RunnerUnavailableError("DSH runtime is unavailable")

        try:
            result = harness.run(prompt, session_id=session_id)
        except TimeoutError as error:
            self._recycle()
            raise RunnerTimeoutError("DSH request timed out") from error
        except TransportClosedError as error:
            self._recycle()
            raise RunnerUnavailableError("DSH runtime closed unexpectedly") from error
        except HarnessError as error:
            self._recycle()
            raise RunnerFailedError("DSH request failed") from error
        except OSError as error:
            self._recycle()
            raise RunnerUnavailableError("DSH runtime transport failed") from error

        finish_reason = result.finish_reason or "unknown"
        if finish_reason != "completed":
            raise RunnerFailedError(f"DSH turn ended with {finish_reason}")
        response = normalize_reply(result.final_response)
        if not response:
            raise RunnerEmptyResponseError("DSH returned an empty response")
        return RunnerResult(text=response, finish_reason=finish_reason)

    def cancel_current(self) -> None:
        self._recycle()

    def close(self) -> None:
        self._recycle()

    def _recycle(self) -> None:
        with self._state_lock:
            harness = self._harness
            self._harness = None
        if harness is not None:
            try:
                harness.close()
            except (HarnessError, OSError, TimeoutError):
                pass
