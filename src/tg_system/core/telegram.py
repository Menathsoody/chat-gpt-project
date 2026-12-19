"""Shared Telegram Bot construction with optional HTTP(S) proxy support."""

from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession


def create_telegram_bot(token: str, proxy_url: str | None = None) -> Bot:
    """Create an aiogram Bot, routing Telegram API traffic through a proxy if set."""
    session = AiohttpSession(proxy=proxy_url) if proxy_url else AiohttpSession()
    return Bot(token=token, session=session)
