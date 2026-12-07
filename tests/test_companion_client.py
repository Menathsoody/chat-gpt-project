"""Tests for the asynchronous llama.cpp HTTP client."""

import httpx
import pytest

from tg_system.ai_companion.client import LlamaCppClient, LlamaCppError


class FakeResponse:
    def __init__(self, data=None, error: Exception | None = None) -> None:
        self.data = data
        self.error = error

    def raise_for_status(self) -> None:
        if self.error is not None:
            raise self.error

    def json(self):
        return self.data


class FakeAsyncClient:
    def __init__(self, **kwargs) -> None:
        self.options = kwargs
        self.requests: list[tuple[str, dict]] = []
        self.responses: list[FakeResponse] = []
        self.closed = False

    async def post(self, path: str, *, json: dict) -> FakeResponse:
        self.requests.append((path, json))
        return self.responses.pop(0)

    async def get(self, path: str) -> FakeResponse:
        self.requests.append((path, {}))
        return self.responses.pop(0)

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_client_formats_messages_and_counts_tokens(monkeypatch) -> None:
    fake = FakeAsyncClient()

    def create_client(**kwargs):
        fake.options = kwargs
        return fake

    monkeypatch.setattr("tg_system.ai_companion.client.httpx.AsyncClient", create_client)
    client = LlamaCppClient("http://127.0.0.1:8080", timeout=12, api_key="secret")
    fake.responses.extend([
        FakeResponse({"prompt": "formatted prompt"}),
        FakeResponse({"tokens": [1, 2, 3]}),
    ])

    prompt = await client.format_messages([{"role": "user", "content": "hello"}])
    token_count = await client.count_tokens(prompt)

    assert prompt == "formatted prompt"
    assert token_count == 3
    assert fake.requests == [
        ("/apply-template", {"messages": [{"role": "user", "content": "hello"}]}),
        ("/tokenize", {"content": "formatted prompt", "add_special": True}),
    ]
    assert fake.options["headers"]["Authorization"] == "Bearer secret"
    assert fake.options["trust_env"] is False
    assert isinstance(fake.options["timeout"], httpx.Timeout)
    assert fake.options["timeout"].read == 12

    await client.close()
    assert fake.closed


@pytest.mark.asyncio
async def test_client_sends_non_streaming_completion_parameters(monkeypatch) -> None:
    fake = FakeAsyncClient()
    monkeypatch.setattr(
        "tg_system.ai_companion.client.httpx.AsyncClient",
        lambda **_kwargs: fake,
    )
    client = LlamaCppClient("http://localhost:8080")
    fake.responses.append(
        FakeResponse({"choices": [{"message": {"content": "  answer  "}}]})
    )

    answer = await client.complete(
        [{"role": "user", "content": "question"}],
        model="local-model",
        max_tokens=128,
        temperature=0.4,
        top_p=0.8,
    )

    assert answer == "answer"
    path, payload = fake.requests[0]
    assert path == "/v1/chat/completions"
    assert payload == {
        "model": "local-model",
        "messages": [{"role": "user", "content": "question"}],
        "max_tokens": 128,
        "temperature": 0.4,
        "top_p": 0.8,
        "stream": False,
    }


@pytest.mark.asyncio
async def test_client_wraps_http_errors_without_exposing_response_body(monkeypatch) -> None:
    fake = FakeAsyncClient()
    monkeypatch.setattr(
        "tg_system.ai_companion.client.httpx.AsyncClient",
        lambda **_kwargs: fake,
    )
    client = LlamaCppClient("http://127.0.0.1:8080")
    request = httpx.Request("POST", "http://127.0.0.1:8080/tokenize")
    response = httpx.Response(503, request=request, text="sensitive server detail")
    fake.responses.append(
        FakeResponse(error=httpx.HTTPStatusError("unavailable", request=request, response=response))
    )

    with pytest.raises(LlamaCppError, match="HTTPStatusError") as error:
        await client.count_tokens("hello")

    assert "sensitive server detail" not in str(error.value)


@pytest.mark.asyncio
async def test_client_rejects_malformed_api_payloads(monkeypatch) -> None:
    fake = FakeAsyncClient()
    monkeypatch.setattr(
        "tg_system.ai_companion.client.httpx.AsyncClient",
        lambda **_kwargs: fake,
    )
    client = LlamaCppClient("http://127.0.0.1:8080")

    fake.responses.append(FakeResponse({"tokens": "not-a-list"}))
    with pytest.raises(LlamaCppError, match="tokenization result"):
        await client.count_tokens("hello")

    fake.responses.append(FakeResponse({"choices": []}))
    with pytest.raises(LlamaCppError, match="chat completion"):
        await client.complete(
            [{"role": "user", "content": "question"}],
            model="local-model",
            max_tokens=10,
            temperature=0.7,
            top_p=0.9,
        )


def test_client_rejects_unsupported_api_scheme() -> None:
    with pytest.raises(ValueError, match="http:// or https://"):
        LlamaCppClient("ftp://127.0.0.1:8080")



def test_remote_client_keeps_explicit_proxy_environment_support(monkeypatch) -> None:
    fake = FakeAsyncClient()
    monkeypatch.setattr(
        "tg_system.ai_companion.client.httpx.AsyncClient",
        lambda **kwargs: setattr(fake, "options", kwargs) or fake,
    )

    LlamaCppClient("https://model.example:8443", api_key="secret")

    assert fake.options["trust_env"] is True


@pytest.mark.parametrize("url", ["http://", "https://"])
def test_client_rejects_api_url_without_hostname(url: str) -> None:
    with pytest.raises(ValueError, match="must include a host"):
        LlamaCppClient(url)


@pytest.mark.asyncio
async def test_client_checks_llama_cpp_health_endpoint(monkeypatch) -> None:
    fake = FakeAsyncClient()
    monkeypatch.setattr(
        "tg_system.ai_companion.client.httpx.AsyncClient",
        lambda **_kwargs: fake,
    )
    client = LlamaCppClient("http://127.0.0.1:8080")
    fake.responses.append(FakeResponse())
    await client.health()
    assert fake.requests == [("/health", {})]

    request = httpx.Request("GET", "http://127.0.0.1:8080/health")
    response = httpx.Response(503, request=request)
    fake.responses.append(
        FakeResponse(error=httpx.HTTPStatusError("unavailable", request=request, response=response))
    )
    with pytest.raises(LlamaCppError, match="HTTPStatusError"):
        await client.health()
    await client.close()
