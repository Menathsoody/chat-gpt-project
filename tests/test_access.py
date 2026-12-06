"""Tests for shared whitelist and block access rules."""

import pytest

from tg_system.core.access import AccessService


@pytest.mark.asyncio
async def test_whitelist_is_limited_to_supported_bots(database) -> None:
    access = AccessService(database)

    assert await access.add_to_whitelist(12345, ("anonymous", "captcha")) == 2
    assert await access.can_use(12345, "anonymous")
    assert await access.can_use(12345, "captcha")
    assert not await access.can_use(12346, "anonymous")
    assert await access.can_use(12346, "blackjack")

    with pytest.raises(ValueError, match="Whitelist"):
        await access.add_to_whitelist(12345, ("blackjack",))


@pytest.mark.asyncio
async def test_global_and_local_blocks(database) -> None:
    access = AccessService(database)
    await access.add_to_whitelist(54321, ("anonymous", "captcha"))

    await access.set_block(54321, "anonymous", "test")
    assert not await access.can_use(54321, "anonymous")
    assert await access.can_use(54321, "captcha")

    await access.set_block(54321, None, "global")
    assert not await access.can_use(54321, "captcha")
    assert await access.clear_blocks(54321, None) == 2
    assert await access.can_use(54321, "anonymous")
