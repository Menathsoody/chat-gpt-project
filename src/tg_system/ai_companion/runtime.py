"""Lifecycle manager for an optional locally managed llama.cpp server."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

_SERVER_ENV_ALLOWLIST = frozenset({
    "CUDA_HOME",
    "CUDA_PATH",
    "DYLD_LIBRARY_PATH",
    "HOME",
    "LANG",
    "LANGUAGE",
    "LD_LIBRARY_PATH",
    "PATH",
    "PROGRAMDATA",
    "PUBLIC",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "TMPDIR",
    "USERPROFILE",
    "WINDIR",
})

_SERVER_ENV_ALLOW_PREFIXES = (
    "CUDA_",
    "GGML_",
    "HIP_",
    "HSA_",
    "KMP_",
    "LC_",
    "NVIDIA_",
    "OMP_",
    "ROCR_",
    "VK_",
)


class LlamaServerRuntimeError(RuntimeError):
    """Raised when the managed llama.cpp server cannot be started or stopped."""


class LlamaServerRuntime:
    """Launch llama-server without a shell and wait for its health endpoint."""

    def __init__(
        self,
        *,
        executable: str,
        model_path: Path | None,
        host: str,
        port: int,
        context_size: int,
        gpu_layers: int,
        threads: int,
        batch_size: int,
        startup_timeout: float,
        shutdown_timeout: float,
        api_key: str | None = None,
    ) -> None:
        self.executable = executable
        self.model_path = model_path
        self.host = host
        self.port = port
        self.context_size = context_size
        self.gpu_layers = gpu_layers
        self.threads = threads
        self.batch_size = batch_size
        self.startup_timeout = startup_timeout
        self.shutdown_timeout = shutdown_timeout
        self.api_key = api_key
        self._process: asyncio.subprocess.Process | None = None

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.returncode is None

    def build_command(self) -> list[str]:
        if self.model_path is None:
            raise LlamaServerRuntimeError(
                "TG_SYSTEM_COMPANION_MODEL_PATH is required in managed server mode"
            )
        model = self.model_path.expanduser().resolve()
        if not model.is_file():
            raise LlamaServerRuntimeError(f"GGUF model file does not exist: {model}")
        executable = shutil.which(self.executable)
        if executable is None:
            candidate = Path(self.executable).expanduser()
            if not candidate.is_file():
                raise LlamaServerRuntimeError(
                    "llama-server executable was not found; configure "
                    "TG_SYSTEM_COMPANION_SERVER_EXECUTABLE"
                )
            executable = str(candidate.resolve())
        command = [
            executable,
            "--model", str(model),
            "--host", self.host,
            "--port", str(self.port),
            "--ctx-size", str(self.context_size),
            "--n-gpu-layers", str(self.gpu_layers),
            "--threads", str(self.threads),
            "--batch-size", str(self.batch_size),
        ]
        return command

    def _build_environment(self) -> dict[str, str]:
        """Pass authentication through the documented environment interface, not argv."""
        environment = {
            key: value
            for key, value in os.environ.items()
            if (
                key.upper() in _SERVER_ENV_ALLOWLIST
                or key.upper().startswith(_SERVER_ENV_ALLOW_PREFIXES)
            )
        }
        if self.api_key:
            environment["LLAMA_API_KEY"] = self.api_key
        return environment

    async def start(self) -> None:
        if self.is_running:
            return
        command = self.build_command()
        logger.info(
            "Starting managed llama.cpp server (host=%s, port=%s, ctx=%s, gpu_layers=%s)",
            self.host, self.port, self.context_size, self.gpu_layers,
        )
        try:
            self._process = await asyncio.create_subprocess_exec(
                *command,
                stdout=None,
                stderr=None,
                env=self._build_environment(),
            )
        except OSError as exc:
            raise LlamaServerRuntimeError(
                f"Could not start llama-server: {type(exc).__name__}"
            ) from exc
        try:
            await self._wait_until_ready()
        except BaseException:
            try:
                await self.stop()
            except Exception:
                logger.exception("Could not stop llama-server after startup failure")
            raise

    def _health_url(self) -> str:
        """Build a valid health URL for IPv4, IPv6, and DNS host names."""
        probe_host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(self.host, self.host)
        if ":" in probe_host and not probe_host.startswith("["):
            host = f"[{probe_host}]"
        else:
            host = probe_host
        return f"http://{host}:{self.port}/health"

    async def _wait_until_ready(self) -> None:
        health_url = self._health_url()
        deadline = asyncio.get_running_loop().time() + self.startup_timeout
        async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
            while asyncio.get_running_loop().time() < deadline:
                process = self._process
                if process is None or process.returncode is not None:
                    code = None if process is None else process.returncode
                    raise LlamaServerRuntimeError(
                        f"llama-server exited before becoming ready (code={code})"
                    )
                try:
                    response = await client.get(health_url)
                    if response.is_success:
                        logger.info("Managed llama.cpp server is ready")
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.5)
        raise LlamaServerRuntimeError(
            f"llama-server did not become ready within {self.startup_timeout:g} seconds"
        )

    async def stop(self) -> None:
        process = self._process
        if process is None:
            return
        if process.returncode is not None:
            self._process = None
            return
        try:
            process.terminate()
        except ProcessLookupError:
            await process.wait()
            self._process = None
            return
        try:
            await asyncio.wait_for(process.wait(), timeout=self.shutdown_timeout)
        except TimeoutError:
            logger.warning("llama-server did not stop gracefully; terminating it")
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
        self._process = None
        logger.info("Managed llama.cpp server stopped")
