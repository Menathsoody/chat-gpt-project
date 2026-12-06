"""Telegram command handlers for the owner-invited Blackjack game."""

import logging

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.filters.command import CommandObject
from aiogram.types import Message

from tg_system.blackjack.game import (
    choose_item,
    player_hit,
    player_stand,
    render_state,
    use_item,
)
from tg_system.blackjack.service import BlackjackService
from tg_system.core.activity import ActivityTracker

logger = logging.getLogger(__name__)


def _owner_filter(owner_id: int):
    async def check(message: Message) -> bool:
        return (
            message.from_user is not None
            and message.from_user.id == owner_id
            and message.chat.type == "private"
        )
    return check


def build_router(
    service: BlackjackService,
    activity: ActivityTracker,
    owner_id: int,
) -> Router:
    router = Router(name="blackjack")
    owner_filter = _owner_filter(owner_id)

    async def load_state(message: Message) -> dict | None:
        if message.from_user is None:
            return None
        if not await service.has_access(message.from_user.id):
            await message.answer("Доступ закрыт. Получи приглашение у владельца.")
            return None
        state = await service.get_game(message.from_user.id)
        if state is None:
            await message.answer("Активной игры нет. Напиши /play.")
            return None
        return state

    @router.message(Command("create_lobby"), owner_filter)
    @router.message(Command("invite"), owner_filter)
    async def invite(message: Message, command: CommandObject) -> None:
        raw = (command.args or "").strip()
        if not raw.isascii() or not raw.isdecimal() or len(raw) > 19:
            await message.answer("Формат: /create_lobby <telegram_id>")
            return
        telegram_id = int(raw)
        if not 0 < telegram_id <= 9_223_372_036_854_775_807:
            await message.answer("Некорректный Telegram ID.")
            return
        await service.invite(telegram_id, owner_id)
        try:
            await message.bot.send_message(
                telegram_id,
                "Владелец пригласил тебя в Blackjack. Открой бота и нажми /join, "
                "затем /play для одиночной игры против трёх соперников.",
            )
        except Exception:
            logger.info("Invitation saved; user %s must open the bot manually", telegram_id)
            await message.answer(
                f"Приглашение для {telegram_id} сохранено. Пользователь должен сам "
                "открыть бота и выполнить /join, чтобы бот мог ему написать."
            )
        else:
            await message.answer(f"Приглашение отправлено пользователю {telegram_id}.")

    @router.message(Command("join"))
    @router.message(CommandStart())
    async def start(message: Message) -> None:
        if message.chat.type != "private" or message.from_user is None:
            return
        accepted = await service.accept_invite(message.from_user.id)
        if accepted:
            await message.answer("Приглашение принято. Напиши /play, чтобы начать игру.")
        else:
            await message.answer("У тебя пока нет приглашения. Обратись к владельцу.")
        await activity.touch(message.from_user.id)

    @router.message(Command("play"))
    async def play(message: Message) -> None:
        if message.chat.type != "private" or message.from_user is None:
            return
        if not await service.has_access(message.from_user.id):
            await message.answer("Доступ закрыт. Получи приглашение у владельца.")
            return
        state = await service.get_game(message.from_user.id)
        if state is None:
            state = await service.start_game(message.from_user.id)
        await activity.touch(message.from_user.id)
        await message.answer(render_state(state))

    @router.message(Command("hit"))
    async def hit(message: Message) -> None:
        if message.chat.type != "private" or message.from_user is None:
            return
        state = await load_state(message)
        if state is None:
            return
        try:
            player_hit(state)
            await service.save_game(message.from_user.id, state)
            await activity.touch(message.from_user.id)
            await message.answer(render_state(state))
        except ValueError as exc:
            await message.answer(str(exc))

    @router.message(Command("stand"))
    async def stand(message: Message) -> None:
        if message.chat.type != "private" or message.from_user is None:
            return
        state = await load_state(message)
        if state is None:
            return
        try:
            player_stand(state)
            await service.save_game(message.from_user.id, state)
            await activity.touch(message.from_user.id)
            await message.answer(render_state(state))
        except ValueError as exc:
            await message.answer(str(exc))

    @router.message(Command("take"))
    async def take(message: Message, command: CommandObject) -> None:
        if message.chat.type != "private" or message.from_user is None:
            return
        state = await load_state(message)
        if state is None:
            return
        try:
            raw = (command.args or "").strip()
            if raw not in {"1", "2"}:
                raise ValueError("Формат: /take 1 или /take 2.")
            choose_item(state, int(raw))
            await service.save_game(message.from_user.id, state)
            await activity.touch(message.from_user.id)
            await message.answer(render_state(state))
        except ValueError as exc:
            await message.answer(str(exc))

    @router.message(Command("use"))
    async def use(message: Message, command: CommandObject) -> None:
        if message.chat.type != "private" or message.from_user is None:
            return
        state = await load_state(message)
        if state is None:
            return
        try:
            parts = (command.args or "").split()
            if not 1 <= len(parts) <= 2 or any(
                not part.isascii() or not part.isdecimal() for part in parts
            ):
                raise ValueError("Формат: /use <номер_предмета> [номер_карты].")
            item_index = int(parts[0])
            card_index = int(parts[1]) if len(parts) == 2 else None
            use_item(state, item_index, card_index=card_index)
            if state.get("pending_dice") is not None:
                state["pending_dice_item"] = item_index
                await service.save_game(message.from_user.id, state)
                await activity.touch(message.from_user.id)
                cards = state["pending_dice"]
                await message.answer(
                    f"Кости: {cards[0]} или {cards[1]}. Выбери /dice 1 или /dice 2."
                )
            else:
                await service.save_game(message.from_user.id, state)
                await activity.touch(message.from_user.id)
                await message.answer(render_state(state))
        except ValueError as exc:
            await message.answer(str(exc))

    @router.message(Command("dice"))
    async def dice(message: Message, command: CommandObject) -> None:
        if message.chat.type != "private" or message.from_user is None:
            return
        state = await load_state(message)
        if state is None:
            return
        try:
            raw = (command.args or "").strip()
            if raw not in {"1", "2"} or state.get("pending_dice_item") is None:
                raise ValueError("Сначала используй Кости: /use <номер_предмета>.")
            use_item(
                state,
                int(state["pending_dice_item"]),
                dice_choice=int(raw),
            )
            state["pending_dice_item"] = None
            await service.save_game(message.from_user.id, state)
            await activity.touch(message.from_user.id)
            await message.answer(render_state(state))
        except ValueError as exc:
            await message.answer(str(exc))

    return router
