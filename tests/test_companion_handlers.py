"""Tests for safe Telegram text chunking."""

import pytest

from tg_system.ai_companion.handlers import split_telegram_text


def test_split_telegram_text_respects_utf16_limit_for_astral_characters() -> None:
    text = "😀" * 2500

    chunks = split_telegram_text(text)

    assert len(chunks) == 2
    assert "".join(chunks) == text
    assert all(len(chunk.encode("utf-16-le")) // 2 <= 4000 for chunk in chunks)


def test_split_telegram_text_preserves_ascii_boundaries() -> None:
    text = "a" * 4001

    chunks = split_telegram_text(text)

    assert chunks == ["a" * 4000, "a"]


def test_split_telegram_text_keeps_code_points_intact_at_boundary() -> None:
    assert split_telegram_text("a😀b", limit=3) == ["a😀", "b"]


@pytest.mark.parametrize("limit", [0, -1])
def test_split_telegram_text_rejects_non_positive_limit(limit: int) -> None:
    with pytest.raises(ValueError, match="limit must be positive"):
        split_telegram_text("text", limit=limit)
