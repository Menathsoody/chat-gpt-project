"""Tests for safe Telegram text chunking."""

import pytest

from tg_system.core.telegram_text import split_telegram_text, telegram_text_length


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



def test_telegram_text_length_counts_astral_characters_as_two_units() -> None:
    assert telegram_text_length("😀" * 2048) == 4096
    assert telegram_text_length("😀" * 2049) == 4098



def test_split_telegram_text_rejects_limit_smaller_than_astral_code_point() -> None:
    with pytest.raises(ValueError, match="too small"):
        split_telegram_text("😀", limit=1)
