"""Asynchronous llama.cpp HTTP API client."""

from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import urlsplit

import httpx


class LlamaCppError(RuntimeError):
    """Raised when the llama.cpp server cannot fulfil a request."""


class LlamaCppClient:
    """Small model-agnostic client for llama.cpp server endpoints."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 180.0,
        api_key: str | None = None,
    ) -> None:
        candidate = base_url.strip()
        try:
            parsed_url = urlsplit(candidate)
            hostname = parsed_url.hostname
        except ValueError as exc:
            raise ValueError("Companion API URL is malformed") from exc
        if parsed_url.scheme.lower() not in {"http", "https"}:
            raise ValueError("Companion API URL must use http:// or https://")
        if not hostname:
            raise ValueError("Companion API URL must include a host")
        normalized = candidate.rstrip("/")
        try:
            loopback = hostname.lower() == "localhost" or ipaddress.ip_address(
                hostname
            ).is_loopback
        except ValueError:
            loopback = False

        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._base_url = normalized
        self._client = httpx.AsyncClient(
            base_url=normalized,
            timeout=httpx.Timeout(timeout),
            headers=headers,
            # Do not let ambient HTTP_PROXY settings route local prompts and API keys
            # away from the loopback llama-server. Remote HTTPS endpoints may use proxies.
            trust_env=not loopback,
        )

    async def health(self) -> None:
        """Raise LlamaCppError when the configured llama.cpp server is not healthy."""
        try:
            response = await self._client.get("/health")
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise LlamaCppError(
                f"llama.cpp health check failed: {type(exc).__name__}"
            ) from exc

    async def close(self) -> None:
        await self._client.aclose()

    async def format_messages(self, messages: list[dict[str, str]]) -> str:
        data = await self._post("/apply-template", {"messages": messages})
        prompt = data.get("prompt")
        if not isinstance(prompt, str) or not prompt:
            raise LlamaCppError("llama.cpp returned an invalid formatted prompt")
        return prompt

    async def count_tokens(self, text: str) -> int:
        data = await self._post("/tokenize", {"content": text, "add_special": True})
        tokens = data.get("tokens")
        if not isinstance(tokens, list):
            raise LlamaCppError("llama.cpp returned an invalid tokenization result")
        return len(tokens)

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        max_tokens: int,
        temperature: float,
        top_p: float,
    ) -> str:
        data = await self._post(
            "/v1/chat/completions",
            {
                "model": model,
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "top_p": top_p,
                "stream": False,
            },
        )
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LlamaCppError("llama.cpp returned an invalid chat completion") from exc
        if not isinstance(content, str) or not content.strip():
            raise LlamaCppError("llama.cpp returned an empty response")
        return content.strip()

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            response = await self._client.post(path, json=payload)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise LlamaCppError(f"llama.cpp API request failed: {type(exc).__name__}") from exc
        if not isinstance(data, dict):
            raise LlamaCppError("llama.cpp returned a non-object response")
        return data
