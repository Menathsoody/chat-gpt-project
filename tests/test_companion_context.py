"""Tests for model-token-aware context selection."""

import json

import pytest

from tg_system.ai_companion.context import ContextTooLargeError, fit_context


class FakeTokenizer:
    async def format_messages(self, messages):
        return json.dumps(messages, ensure_ascii=False)

    async def count_tokens(self, text):
        return len(text)


@pytest.mark.asyncio
async def test_context_drops_old_turns_but_keeps_latest_complete_turn():
    history = [
        {"role": "user", "content": "old " * 100},
        {"role": "assistant", "content": "old reply " * 100},
        {"role": "user", "content": "recent"},
        {"role": "assistant", "content": "recent reply"},
    ]
    messages = await fit_context(
        FakeTokenizer(), "system", history, "new question",
        context_size=240, max_output_tokens=20,
    )
    assert messages[0] == {"role": "system", "content": "system"}
    assert {"role": "user", "content": "recent"} in messages
    assert {"role": "assistant", "content": "recent reply"} in messages
    assert messages[-1] == {"role": "user", "content": "new question"}
    assert all("old " not in item["content"] for item in messages)


@pytest.mark.asyncio
async def test_context_rejects_prompt_that_cannot_fit():
    with pytest.raises(ContextTooLargeError):
        await fit_context(
            FakeTokenizer(), "system " * 100, [], "hello",
            context_size=100, max_output_tokens=20,
        )
