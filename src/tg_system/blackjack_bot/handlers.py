"""Telegram chat interface for Blackjack."""
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from tg_system.blackjack_bot.domain import (
    EVENT_LABELS,
    ITEM_LABELS,
    choose_card,
    choose_item,
    choose_target,
    finish_round,
    hit,
    next_round,
    resolve_round,
    stand,
    start_game,
    use_item,
)
from tg_system.blackjack_bot.service import BlackjackService
from tg_system.core.activity import ActivityTracker
from tg_system.core.spam_guard import SpamGuard


def _keyboard(game) -> InlineKeyboardMarkup:
    rows = []
    if game.phase == "playing":
        if game.pending_choice == "dice":
            rows = [
                [
                    InlineKeyboardButton(
                        text=f"Взять {card.display()}",
                        callback_data=f"bj:{game.session_id}:{game.revision}:card:{index}",
                    )
                ]
                for index, card in enumerate(game.pending_cards)
            ]
        elif game.pending_choice == "scissors":
            rows = [
                [
                    InlineKeyboardButton(
                        text=f"Убрать {card.display()}",
                        callback_data=f"bj:{game.session_id}:{game.revision}:card:{index}",
                    )
                ]
                for index, card in enumerate(game.human.cards)
            ]
        elif game.pending_choice == "cheater":
            rows = [
                [
                    InlineKeyboardButton(
                        text=player.name,
                        callback_data=f"bj:{game.session_id}:{game.revision}:target:{index}",
                    )
                ]
                for index, player in enumerate(
                    player for player in game.players[1:] if player.chips > 0
                )
            ]
        else:
            rows = [
                [
                    InlineKeyboardButton(
                        text="Взять карту",
                        callback_data=f"bj:{game.session_id}:{game.revision}:hit",
                    ),
                    InlineKeyboardButton(
                        text="Остановиться",
                        callback_data=f"bj:{game.session_id}:{game.revision}:stand",
                    ),
                ]
            ]
            if game.human.inventory:
                rows.append(
                    [
                        InlineKeyboardButton(
                            text=ITEM_LABELS[item],
                            callback_data=f"bj:{game.session_id}:{game.revision}:use:{item}",
                        )
                        for item in game.human.inventory
                    ]
                )
    elif game.phase == "item_choice":
        rows = [
            [
                InlineKeyboardButton(
                    text=ITEM_LABELS[item],
                    callback_data=f"bj:{game.session_id}:{game.revision}:item:{item}",
                )
            ]
            for item in game.pending_items
        ]
    elif game.phase == "round_over":
        rows = [
            [
                InlineKeyboardButton(
                    text="Следующий раунд",
                    callback_data=f"bj:{game.session_id}:{game.revision}:next",
                )
            ]
        ]
    elif game.phase == "finished":
        rows = [[
            InlineKeyboardButton(
                text="Новая игра",
                callback_data=f"bj:{game.session_id}:{game.revision}:new",
            )
        ]]

    return InlineKeyboardMarkup(inline_keyboard=rows)


def _render(game, result=None) -> str:
    lines = [f"Раунд {game.round_number}"]
    if game.event_name:
        lines.append(f"Событие раунда: {EVENT_LABELS[game.event_name]}")
        if game.event_name == "target_17":
            lines.append("Перебор — больше 17.")
        elif game.event_name == "double_price":
            lines.append("Урон за проигрыш в этом раунде удвоен.")

    lines.extend(
        [
            f"Ваши карты: {' '.join(card.display() for card in game.human.cards)}",
            f"Сумма: {game.human.total} | Фишки: {game.human.chips}",
            "Инвентарь: "
            + (
                ", ".join(ITEM_LABELS[item] for item in game.human.inventory)
                or "пуст"
            ),
        ]
    )
    for player in game.players[1:]:
        reveal = game.revealed or game.phase in {
            "round_over",
            "item_choice",
            "finished",
        }
        cards = (
            " ".join(card.display() for card in player.cards)
            if reveal
            else f"{len(player.cards)} карт(ы)"
        )
        lines.append(
            f"{player.name}: {cards} | сумма: {player.total} | фишки: {player.chips}"
        )

    if result:
        lines.append(f"Урон раунда: {result['damage']}")
        lines.append(
            "Потери: "
            + ", ".join(
                f"{name}: −{amount}" for name, amount in result["losses"].items()
            )
        )
    if game.phase == "finished":
        lines.append("Игра окончена.")
    return "\n".join(lines)


def build_router(
    service: BlackjackService,
    activity: ActivityTracker,
    spam: SpamGuard,
) -> Router:
    router = Router(name="blackjack")

    async def allowed(message: Message) -> bool:
        status = await spam.check(message.from_user.id, "blackjack")
        if status != "allowed":
            if status == "newly_blocked":
                await message.answer(
                    "Слишком много сообщений. Доступ временно ограничен на 30 минут."
                )
            return False
        await activity.touch(message.from_user.id)
        return True

    @router.message(Command("start"))
    async def start(message: Message) -> None:
        if not await allowed(message):
            return
        async with service.lock:
            game = await service.get(message.from_user.id)
        if game:
            await message.answer(_render(game), reply_markup=_keyboard(game))
        else:
            await message.answer(
                "Одиночная карточная игра против ИИ. Команды: "
                "/newgame [1|3], /resume, /rules"
            )

    @router.message(Command("newgame"))
    async def new_game(message: Message) -> None:
        if not await allowed(message):
            return
        args = (message.text or "").split()
        count = 3
        if len(args) > 1:
            if args[1] not in {"1", "3"}:
                await message.answer("Формат: /newgame [1|3]")
                return
            count = int(args[1])
        async with service.lock:
            game = start_game(message.from_user.id, count)
            await service.save(game)
        await message.answer(_render(game), reply_markup=_keyboard(game))

    @router.message(Command("resume"))
    async def resume(message: Message) -> None:
        if not await allowed(message):
            return
        async with service.lock:
            game = await service.get(message.from_user.id)
        if game:
            await message.answer(_render(game), reply_markup=_keyboard(game))
        else:
            await message.answer("Активной игры нет. Напишите /newgame.")

    @router.message(Command("rules"))
    async def rules(message: Message) -> None:
        if await allowed(message):
            await message.answer(
                "У каждого 9 фишек. Карты 2–10 — номинал, J/Q/K — 10, "
                "туз — 1 или 11. Обычный перебор — больше 25 и стоит 4 фишки. "
                "Игроки ниже лидера теряют фиксированный урон: 1 в раундах 1–3, "
                "2 в раундах 4–7, 3 в раундах 8–11, далее урон растёт на 1 каждые четыре раунда. "
                "случайно выбирается одно событие на один раунд: «Игра до 17» "
                "(17 допустимо, перебор с 18), "
                "«Открытые карты», «Двойная цена» (удвоенный урон) или «Три карты». "
                "Предметы: Шприц +2; Кости — выбрать одну из двух карт; Шулер "
                "заставляет выбранного соперника взять случайную карту; "
                "Ножницы удаляют выбранную карту."
            )

    @router.callback_query(F.data.startswith("bj:"))
    async def action(callback: CallbackQuery) -> None:
        user_id = callback.from_user.id
        if await spam.check(user_id, "blackjack") != "allowed":
            await callback.answer("Действие временно недоступно.", show_alert=True)
            return
        await activity.touch(user_id)

        async with service.lock:
            game = await service.get(user_id)
            if game is None:
                await callback.answer("Активной игры нет.", show_alert=True)
                return

            result = None
            parts = callback.data.split(":")
            if (
                len(parts) < 4
                or parts[1] != game.session_id
                or not parts[2].isdigit()
                or int(parts[2]) != game.revision
            ):
                await callback.answer("Эта кнопка устарела. Используйте /resume.", show_alert=True)
                return
            action_name = parts[3]
            action_args = parts[4:]
            try:
                if action_name == "hit":
                    card = hit(game)
                    await callback.answer(f"Вам выпала {card.display()}")
                    if game.human.busted:
                        finish_round(game)
                        result = resolve_round(game)
                elif action_name == "stand":
                    stand(game)
                    result = resolve_round(game)
                    await callback.answer("Раунд завершён.")
                elif action_name == "item":
                    choose_item(game, action_args[0])
                    await callback.answer("Предмет добавлен.")
                elif action_name == "use":
                    cards = use_item(game, action_args[0])
                    if game.pending_choice == "cheater":
                        await callback.answer("Выберите соперника.")
                    elif cards:
                        await callback.answer("Выберите карту.")
                    else:
                        await callback.answer("Предмет использован.")
                elif action_name == "card":
                    choose_card(game, int(action_args[0]))
                    if game.turn_index > 0:
                        finish_round(game)
                        result = resolve_round(game)
                    await callback.answer("Выбор сохранён.")
                elif action_name == "target":
                    card = choose_target(game, int(action_args[0]))
                    await callback.answer(f"Соперник получил {card.display()}.")
                elif action_name == "next":
                    next_round(game)
                    if game.phase == "playing" and game.human.busted:
                        game.turn_index = 1
                        finish_round(game)
                        result = resolve_round(game)
                    await callback.answer("Следующий раунд.")
                elif action_name == "new":
                    game = start_game(user_id, 3)
                    await callback.answer("Новая игра.")
                else:
                    await callback.answer("Неизвестное действие.", show_alert=True)
                    return
            except (ValueError, IndexError) as exc:
                await callback.answer(
                    str(exc) or "Некорректное действие.",
                    show_alert=True,
                )
                return

            game.revision += 1
            await service.save(game)
            text = _render(game, result)
            keyboard = _keyboard(game)

        if isinstance(callback.message, Message):
            await callback.message.edit_text(text, reply_markup=keyboard)

    return router
