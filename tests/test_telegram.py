"""Tests for centralized Telegram Bot session construction."""

from tg_system.core import telegram


def test_bot_uses_configured_http_proxy(monkeypatch):
    captured = {}

    class FakeSession:
        def __init__(self, proxy=None):
            captured["proxy"] = proxy

    class FakeBot:
        def __init__(self, *, token, session):
            captured["token"] = token
            self.session = session

    monkeypatch.setattr(telegram, "AiohttpSession", FakeSession)
    monkeypatch.setattr(telegram, "Bot", FakeBot)

    bot = telegram.create_telegram_bot("test-token", "http://127.0.0.1:10809")

    assert captured == {
        "proxy": "http://127.0.0.1:10809",
        "token": "test-token",
    }
    assert isinstance(bot.session, FakeSession)


def test_bot_uses_direct_session_when_proxy_is_not_configured(monkeypatch):
    captured = {}

    class FakeSession:
        def __init__(self, proxy=None):
            captured["proxy"] = proxy

    class FakeBot:
        def __init__(self, *, token, session):
            self.session = session

    monkeypatch.setattr(telegram, "AiohttpSession", FakeSession)
    monkeypatch.setattr(telegram, "Bot", FakeBot)

    telegram.create_telegram_bot("test-token")

    assert captured["proxy"] is None
