"""CAPTCHA handler chat-scope validation tests."""

from types import SimpleNamespace

import pytest

from tg_system.captcha_bot.handlers import _is_private_user_message


@pytest.mark.parametrize(
    ("chat_type", "from_user", "expected"),
    [
        ("private", SimpleNamespace(id=123), True),
        ("group", SimpleNamespace(id=123), False),
        ("supergroup", SimpleNamespace(id=123), False),
        ("private", None, False),
    ],
)
def test_captcha_messages_require_private_user_chat(chat_type, from_user, expected):
    message = SimpleNamespace(
        chat=SimpleNamespace(type=chat_type),
        from_user=from_user,
    )

    assert _is_private_user_message(message) is expected
