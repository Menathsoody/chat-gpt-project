"""Utilities for respecting Telegram message length limits."""

from __future__ import annotations


def telegram_text_length(text: str) -> int:
    """Return Telegram-compatible UTF-16 code-unit length."""
    return len(text.encode("utf-16-le")) // 2


def split_telegram_text(text: str, *, limit: int = 4000) -> list[str]:
    """Split text by UTF-16 code units without cutting Unicode code points."""
    if limit <= 0:
        raise ValueError("limit must be positive")
    chunks: list[str] = []
    current: list[str] = []
    current_units = 0
    for character in text:
        units = 2 if ord(character) > 0xFFFF else 1
        if units > limit:
            raise ValueError("limit is too small for a Unicode code point")
        if current and current_units + units > limit:
            chunks.append("".join(current))
            current = []
            current_units = 0
        current.append(character)
        current_units += units
    if current:
        chunks.append("".join(current))
    return chunks
