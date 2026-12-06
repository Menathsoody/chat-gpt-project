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
    if root_logger.handlers:
        return

    handler = logging.StreamHandler()
    handler.setLevel(numeric_level)
    handler.setFormatter(logging.Formatter(
        fmt="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    ))
    root_logger.addHandler(handler)
