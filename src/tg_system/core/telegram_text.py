"""Telegram message length and splitting helpers using UTF-16 code units."""

def telegram_text_length(text: str) -> int:
    """Return the length Telegram applies to message entities and text limits."""
    return len(text.encode("utf-16-le")) // 2


def split_telegram_text(text: str, limit: int = 4000) -> list[str]:
    """Split text without breaking Unicode code points or exceeding UTF-16 units."""
    if limit <= 0:
        raise ValueError("limit must be positive")
    if not text:
        return []
    chunks: list[str] = []
    current: list[str] = []
    current_length = 0
    for character in text:
        units = 2 if ord(character) > 0xFFFF else 1
        if units > limit:
            raise ValueError("limit is too small for a Unicode code point")
        if current and current_length + units > limit:
            chunks.append("".join(current))
            current = []
            current_length = 0
        current.append(character)
        current_length += units
    if current:
        chunks.append("".join(current))
    return chunks
