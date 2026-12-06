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
    # A scan limit can start on an assistant row; discard it rather than
    # presenting an orphaned assistant message as the beginning of context.
    while recent and recent[0]["role"] == "assistant":
        recent.pop(0)

    # Keep turns together so trimming never starts with an assistant reply.
    turns: list[list[dict[str, str]]] = []
    index = 0
    while index < len(recent):
        turn = [recent[index]]
        index += 1
        if (
            turn[0]["role"] == "user"
            and index < len(recent)
            and recent[index]["role"] == "assistant"
        ):
            turn.append(recent[index])
            index += 1
        turns.append(turn)

    async def candidate_for(turn_count: int) -> list[dict[str, str]] | None:
        selected = [
            message
            for turn in (turns[-turn_count:] if turn_count else [])
            for message in turn
        ]
        messages = [
            {"role": "system", "content": system_prompt},
            *selected,
            {"role": "user", "content": new_message},
        ]
        rendered = await client.format_messages(messages)
        if await client.count_tokens(rendered) <= budget:
            return messages
        return None

    # Check the complete history first; most requests need only two local API calls.
    complete = await candidate_for(len(turns))
    if complete is not None:
        return complete
    if not turns:
        raise ContextTooLargeError(
            "The system prompt and current message exceed the configured context window"
        )

    # Token count grows with the retained conversation in normal chat templates.
    # Binary search avoids re-rendering and re-tokenizing every individual turn.
    low = 0
    high = len(turns)
    best = await candidate_for(0)
    if best is None:
        raise ContextTooLargeError(
            "The system prompt and current message exceed the configured context window"
        )

    while high - low > 1:
        middle = (low + high) // 2
        candidate = await candidate_for(middle)
        if candidate is None:
            high = middle
        else:
            low = middle
            best = candidate

    return best
