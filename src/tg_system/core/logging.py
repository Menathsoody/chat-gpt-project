"""Consistent, secret-conscious logging setup."""
import logging


def configure_logging(level: str = "INFO") -> None:
    """Configure standard-library logging once for the current process."""
    normalized_level = level.upper()
    numeric_level = logging.getLevelName(normalized_level)
    if not isinstance(numeric_level, int):
        raise ValueError(f"Unsupported logging level: {level!r}")

    root_logger = logging.getLogger()
    root_logger.setLevel(numeric_level)

    # Transport/Telegram/DB debug logs can include request URLs, headers, or SQL parameters.
    # Keep them quiet even when application-level DEBUG logging is enabled.
    for logger_name in ("aiohttp", "httpx", "httpcore", "aiosqlite", "aiogram.client"):
        logging.getLogger(logger_name).setLevel(logging.WARNING)
    if root_logger.handlers:
        return

    handler = logging.StreamHandler()
    handler.setLevel(numeric_level)
    handler.setFormatter(logging.Formatter(
        fmt="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    ))
    root_logger.addHandler(handler)
