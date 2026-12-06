"""Tests for Blackjack invitations and persistent game sessions."""

import pytest

from tg_system.blackjack.service import BlackjackService
from tg_system.core.access import AccessService


@pytest.mark.asyncio
async def test_player_needs_owner_invitation_and_accepts_it(database):
    service = BlackjackService(database, AccessService(database))
    assert not await service.has_access(9001)

    await service.invite(9001, owner_id=1234)
    assert not await service.has_access(9001)
    assert await service.accept_invite(9001)
    assert await service.has_access(9001)
    assert await service.accept_invite(9001)


@pytest.mark.asyncio
async def test_game_is_persisted_and_restored(database):
    service = BlackjackService(database, AccessService(database))
    await service.invite(9002, owner_id=1234)
    await service.accept_invite(9002)

    original = await service.start_game(9002)
    restored = await service.get_game(9002)
    assert restored == original
    assert restored["player"]["health"] == 9
    assert len(restored["bots"]) == 3

    restored["round"] = 4
    await service.save_game(9002, restored)
    assert (await service.get_game(9002))["round"] == 4


@pytest.mark.asyncio
async def test_admin_block_overrides_an_existing_blackjack_invitation(database):
    access = AccessService(database)
    service = BlackjackService(database, access)
    await service.invite(9003, owner_id=1234)
    await service.accept_invite(9003)
    assert await service.has_access(9003)

    await access.set_block(9003, "blackjack", "test block")
    assert not await service.has_access(9003)
