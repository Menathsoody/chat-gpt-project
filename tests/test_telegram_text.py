"""Tests for Telegram UTF-16 text limits and safe message splitting."""

import pytest

from tg_system.core.telegram_text import split_telegram_text, telegram_text_length


def test_telegram_text_length_counts_astral_characters_as_two_units():
    assert telegram_text_length("abc") == 3
    assert telegram_text_length("😀") == 2
    assert telegram_text_length("a😀b") == 4


def test_split_telegram_text_respects_utf16_limit_without_breaking_code_points():
    chunks = split_telegram_text("a😀b😀c", limit=3)
    assert chunks == ["a😀", "b😀", "c"]
    assert all(telegram_text_length(chunk) <= 3 for chunk in chunks)
    assert "".join(chunks) == "a😀b😀c"


def test_split_telegram_text_handles_ascii_boundary():
    chunks = split_telegram_text("abcdef", limit=3)
    assert chunks == ["abc", "def"]


@pytest.mark.parametrize("limit", [0, -1])
def test_split_telegram_text_rejects_non_positive_limit(limit):
    with pytest.raises(ValueError, match="positive"):
        split_telegram_text("text", limit=limit)


def test_split_telegram_text_rejects_limit_smaller_than_one_code_point():
    with pytest.raises(ValueError, match="too small"):
        split_telegram_text("😀", limit=1)
