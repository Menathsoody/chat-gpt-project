"""Tests for secret-conscious logging configuration."""

import logging

import pytest

from tg_system.core.logging import configure_logging


@pytest.mark.parametrize(
    "logger_name", ["aiohttp", "httpx", "httpcore", "aiosqlite", "aiogram.client"]
)
def test_transport_and_telegram_client_loggers_do_not_emit_debug_details(
    logger_name, monkeypatch
) -> None:
    root_logger = logging.getLogger()
    transport_logger = logging.getLogger(logger_name)
    original_root_level = root_logger.level
    original_handlers = root_logger.handlers
    original_transport_level = transport_logger.level
    monkeypatch.setattr(root_logger, "handlers", original_handlers.copy())
    monkeypatch.setattr(root_logger, "level", original_root_level)
    monkeypatch.setattr(transport_logger, "level", original_transport_level)

    configure_logging("DEBUG")

    assert root_logger.level == logging.DEBUG
    assert transport_logger.level == logging.WARNING
