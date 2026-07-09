import atexit
import logging
import subprocess
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from nyar_bot.ai.llama_cpp_client import (
    LlamaCppChatConfig,
    LlamaCppClient,
    LlamaCppError,
)
from nyar_bot.config import AiConfig


_log = logging.getLogger(__name__)


class LlamaServerError(Exception):
    """llama-server 进程启动或关闭失败。"""


class LlamaServerManager:
    """按 AI 配置管理 llama-server 子进程生命周期。"""

    def __init__(
        self,
        config: AiConfig,
        *,
        popen_factory: Callable[..., subprocess.Popen] = subprocess.Popen,
        client_factory: Callable[[LlamaCppChatConfig], LlamaCppClient] = LlamaCppClient,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.config = config
        self.popen_factory = popen_factory
        self.client_factory = client_factory
        self.sleep = sleep
        self.process: subprocess.Popen | None = None
        self.reused_existing_server = False
        self._log_file = None
        self._atexit_callback = None

    def __enter__(self) -> "LlamaServerManager":
        self.start_if_enabled()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.stop()

    def start_if_enabled(self) -> None:
        """AI 启用且配置允许时自动启动 server；已有服务可用时只复用。"""
        if not self.config.enabled:
            return

        if not self.config.auto_start_server:
            _log.info("AI 已启用，但 auto_start_server=false，跳过自动启动 llama-server")
            return

        if self._server_is_reachable(self.config.server_probe_timeout_seconds):
            self.reused_existing_server = True
            _log.info("检测到已有 llama-server 可用，本次进程退出时不会关闭它")
            return

        try:
            self._start_process()
            self._wait_until_ready()
        except Exception:
            self.stop()
            raise

        self._atexit_callback = self.stop
        atexit.register(self._atexit_callback)
        _log.info("llama-server 已启动")

    def stop(self) -> None:
        """只关闭本管理器启动的子进程，不影响外部已存在的 server。"""
        if self._atexit_callback is not None:
            try:
                atexit.unregister(self._atexit_callback)
            except ValueError:
                pass
            self._atexit_callback = None

        process = self.process
        self.process = None
        if process is not None:
            stop_process(process)
            _log.info("llama-server 已关闭")

        if self._log_file is not None:
            self._log_file.close()
            self._log_file = None

    def _start_process(self) -> None:
        server_path = Path(self.config.server_path)
        model_path = Path(self.config.model_path)
        if not server_path.exists():
            raise LlamaServerError(f"未找到 llama-server：{server_path}")
        if not model_path.exists():
            raise LlamaServerError(f"未找到 GGUF 模型：{model_path}")

        command = build_llama_server_command(self.config)
        log_path = Path(self.config.server_log_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log_file = log_path.open("a", encoding="utf-8")
        self._log_file.write(
            f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] starting: {' '.join(command)}\n"
        )
        self._log_file.flush()

        popen_kwargs = {
            "stdout": self._log_file,
            "stderr": subprocess.STDOUT,
        }
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            # Windows 下避免弹出额外控制台窗口。
            popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        try:
            self.process = self.popen_factory(command, **popen_kwargs)
        except OSError as error:
            raise LlamaServerError(f"无法启动 llama-server：{error}") from error

    def _wait_until_ready(self) -> None:
        deadline = time.monotonic() + self.config.server_startup_timeout_seconds
        last_error: LlamaCppError | None = None

        while time.monotonic() < deadline:
            if self.process is not None and self.process.poll() is not None:
                raise LlamaServerError(
                    "llama-server 启动后提前退出，"
                    f"退出码 {self.process.returncode}，请查看日志：{self.config.server_log_path}"
                )

            try:
                self._make_client(timeout_seconds=5.0).list_models()
                return
            except LlamaCppError as error:
                last_error = error
                self.sleep(1)

        detail = f"，最后错误：{last_error}" if last_error is not None else ""
        raise LlamaServerError(
            "llama-server 启动超时"
            f"（{int(self.config.server_startup_timeout_seconds)} 秒）{detail}，"
            f"请查看日志：{self.config.server_log_path}"
        )

    def _server_is_reachable(self, timeout_seconds: float) -> bool:
        try:
            self._make_client(timeout_seconds=timeout_seconds).list_models()
            return True
        except LlamaCppError:
            return False

    def _make_client(self, timeout_seconds: float) -> LlamaCppClient:
        return self.client_factory(
            LlamaCppChatConfig(
                base_url=self.config.base_url,
                model=self.config.model,
                timeout_seconds=timeout_seconds,
                temperature=self.config.temperature,
                max_tokens=self.config.max_tokens,
                strip_reasoning=self.config.strip_reasoning,
            )
        )


def build_llama_server_command(config: AiConfig) -> list[str]:
    """根据 OpenAI-compatible base_url 推导 host/port 并生成启动命令。"""
    host, port = parse_base_url_host_port(config.base_url)
    return [
        str(Path(config.server_path)),
        "-m",
        str(Path(config.model_path)),
        "-ngl",
        str(config.gpu_layers),
        "-c",
        str(config.ctx_size),
        "--host",
        host,
        "--port",
        str(port),
        "--reasoning",
        config.reasoning,
        "--reasoning-format",
        config.reasoning_format,
    ]


def parse_base_url_host_port(base_url: str) -> tuple[str, int]:
    parsed = urlparse(base_url)
    if not parsed.hostname:
        raise LlamaServerError(f"AI base_url 缺少主机名，无法启动 llama-server：{base_url}")

    if parsed.port is not None:
        return parsed.hostname, parsed.port
    if parsed.scheme == "https":
        return parsed.hostname, 443
    return parsed.hostname, 80


def stop_process(process: subprocess.Popen, timeout_seconds: float = 10.0) -> None:
    if process.poll() is not None:
        return

    process.terminate()
    try:
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=timeout_seconds)
