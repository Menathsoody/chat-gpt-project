"""Tests for safe llama.cpp server command construction."""

import asyncio
import os
import signal
from pathlib import Path

import pytest

from tg_system.ai_companion.__main__ import _install_sigterm_handler
from tg_system.ai_companion.runtime import LlamaServerRuntime, LlamaServerRuntimeError


def make_runtime(model_path: Path | None, executable: str) -> LlamaServerRuntime:
    return LlamaServerRuntime(
        executable=executable,
        model_path=model_path,
        host="127.0.0.1",
        port=8080,
        context_size=4096,
        gpu_layers=-1,
        threads=6,
        batch_size=512,
        startup_timeout=5,
        shutdown_timeout=2,
        api_key="test-key",
    )


def test_build_command_passes_model_and_hardware_options_as_arguments(tmp_path):
    model = tmp_path / "model file.gguf"
    model.write_bytes(b"test")
    executable = tmp_path / "llama-server"
    executable.write_text("", encoding="utf-8")

    command = make_runtime(model, str(executable)).build_command()

    assert command[0] == str(executable.resolve())
    assert command[command.index("--model") + 1] == str(model.resolve())
    assert command[command.index("--n-gpu-layers") + 1] == "-1"
    assert command[command.index("--threads") + 1] == "6"
    assert command[command.index("--ctx-size") + 1] == "4096"
    assert "--api-key" not in command
    assert "test-key" not in command


def test_managed_server_receives_only_required_environment(monkeypatch):
    values = {
        "PATH": "test-path",
        "LLAMA_API_KEY": "inherited-stale-key",
        "TG_SYSTEM_COMPANION_BOT_TOKEN": "telegram-secret",
        "TG_SYSTEM_ADMIN_BOT_TOKEN": "admin-secret",
        "OPENAI_API_KEY": "unrelated-secret",
        "AWS_SECRET_ACCESS_KEY": "cloud-secret",
        "CUDA_VISIBLE_DEVICES": "0",
        "LD_LIBRARY_PATH": "/opt/cuda/lib",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    runtime = make_runtime(None, "llama-server")

    environment = runtime._build_environment()

    assert environment["LLAMA_API_KEY"] == "test-key"
    assert environment["PATH"] == "test-path"
    assert environment["CUDA_VISIBLE_DEVICES"] == "0"
    assert environment["LD_LIBRARY_PATH"] == "/opt/cuda/lib"
    assert "TG_SYSTEM_COMPANION_BOT_TOKEN" not in environment
    assert "TG_SYSTEM_ADMIN_BOT_TOKEN" not in environment
    assert "OPENAI_API_KEY" not in environment
    assert "AWS_SECRET_ACCESS_KEY" not in environment
    assert "HTTP_PROXY" not in environment
    assert "inherited-stale-key" not in str(environment)
    assert os.environ["LLAMA_API_KEY"] == "inherited-stale-key"


def test_managed_server_without_api_key_clears_inherited_key(monkeypatch):
    monkeypatch.setenv("LLAMA_API_KEY", "inherited-stale-key")
    runtime = make_runtime(None, "llama-server")
    runtime.api_key = None

    assert "LLAMA_API_KEY" not in runtime._build_environment()


def test_health_url_brackets_ipv6_literal():
    runtime = make_runtime(None, "llama-server")
    runtime.host = "::1"
    assert runtime._health_url() == "http://[::1]:8080/health"


def test_health_url_keeps_ipv4_and_dns_hosts():
    runtime = make_runtime(None, "llama-server")
    assert runtime._health_url() == "http://127.0.0.1:8080/health"
    runtime.host = "model-host"
    assert runtime._health_url() == "http://model-host:8080/health"


def test_health_url_uses_loopback_for_wildcard_bind_addresses():
    runtime = make_runtime(None, "llama-server")
    runtime.host = "0.0.0.0"
    assert runtime._health_url() == "http://127.0.0.1:8080/health"
    runtime.host = "::"
    assert runtime._health_url() == "http://[::1]:8080/health"


def test_managed_mode_requires_existing_model(tmp_path):
    with pytest.raises(LlamaServerRuntimeError, match="does not exist"):
        make_runtime(tmp_path / "missing.gguf", "llama-server").build_command()


def test_managed_mode_requires_model_path():
    with pytest.raises(LlamaServerRuntimeError, match="MODEL_PATH is required"):
        make_runtime(None, "llama-server").build_command()


def test_managed_mode_rejects_missing_executable(tmp_path):
    model = tmp_path / "model.gguf"
    model.write_bytes(b"test")
    with pytest.raises(LlamaServerRuntimeError, match="executable was not found"):
        make_runtime(model, str(tmp_path / "not-installed")).build_command()


@pytest.mark.asyncio
async def test_stop_handles_server_exit_between_check_and_terminate(tmp_path):
    runtime = make_runtime(None, "llama-server")

    class ExitedProcess:
        returncode = None

        def terminate(self):
            raise ProcessLookupError

        async def wait(self):
            self.returncode = 0
            return 0

    runtime._process = ExitedProcess()
    await runtime.stop()

    assert runtime._process is None



@pytest.mark.asyncio
async def test_sigterm_handler_cancels_companion_main_task(monkeypatch):
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(asyncio.sleep(10))
    registered = []
    monkeypatch.setattr(
        loop,
        "add_signal_handler",
        lambda signum, callback: registered.append((signum, callback)),
    )

    _install_sigterm_handler(loop, task)

    assert registered[0][0] == signal.SIGTERM
    registered[0][1]()
    with pytest.raises(asyncio.CancelledError):
        await task



@pytest.mark.asyncio
async def test_managed_health_probe_ignores_environment_proxy(monkeypatch) -> None:
    options = {}

    class FakeHttpClient:
        def __init__(self, **kwargs):
            options.update(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get(self, _url):
            return type("Response", (), {"is_success": True})()

    class RunningProcess:
        returncode = None

    monkeypatch.setattr(
        "tg_system.ai_companion.runtime.httpx.AsyncClient",
        FakeHttpClient,
    )
    runtime = make_runtime(None, "llama-server")
    runtime._process = RunningProcess()

    await runtime._wait_until_ready()

    assert options["trust_env"] is False



@pytest.mark.asyncio
async def test_stop_keeps_process_reference_when_termination_fails():
    runtime = make_runtime(None, "llama-server")

    class Process:
        returncode = None

        def terminate(self):
            raise PermissionError("termination denied")

        async def wait(self):
            self.returncode = 0
            return 0

    process = Process()
    runtime._process = process

    with pytest.raises(PermissionError, match="termination denied"):
        await runtime.stop()

    assert runtime._process is process
    process.terminate = lambda: None
    await runtime.stop()
    assert runtime._process is None
