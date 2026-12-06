"""Build a recent, token-bounded conversation context without altering the archive."""

from __future__ import annotations

from collections.abc import Sequence

from tg_system.ai_companion.client import LlamaCppClient


class ContextTooLargeError(ValueError):
    """Raised when the system prompt and current message cannot fit the context."""


async def fit_context(
    client: LlamaCppClient,
    system_prompt: str,
    history: Sequence[dict[str, str]],
    new_message: str,
    *,
    context_size: int,
    max_output_tokens: int,
) -> list[dict[str, str]]:
    """Keep the newest complete turns that fit after reserving output tokens."""
    budget = context_size - max_output_tokens
    if budget <= 0:
        raise ContextTooLargeError("Output reservation leaves no room for the prompt")

    recent = list(history)
    while True:
        # A scan limit can start on an assistant row; discard it rather than
        # presenting an orphaned assistant message as the beginning of context.
        while recent and recent[0]["role"] == "assistant":
            recent.pop(0)
        messages = [
            {"role": "system", "content": system_prompt},
            *recent,
            {"role": "user", "content": new_message},
        ]
        rendered = await client.format_messages(messages)
        if await client.count_tokens(rendered) <= budget:
            return messages
        if not recent:
            raise ContextTooLargeError(
                "The system prompt and current message exceed the configured context window"
            )
        # Remove the oldest user message and its paired assistant reply.
        recent.pop(0)
        if recent and recent[0]["role"] == "assistant":
            recent.pop(0)
