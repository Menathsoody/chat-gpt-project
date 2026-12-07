"""Telegram chat interface for Blackjack."""
from aiogram import F,Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery,InlineKeyboardButton,InlineKeyboardMarkup,Message
from tg_system.blackjack_bot.domain import ITEM_LABELS,choose_card,choose_item,finish_round,hit,next_round,resolve_round,start_game,stand,use_item
from tg_system.blackjack_bot.service import BlackjackService
from tg_system.core.activity import ActivityTracker
from tg_system.core.spam_guard import SpamGuard
def _keyboard(game)->InlineKeyboardMarkup:
    rows=[]
    if game.phase=="playing":
        if game.pending_choice: rows=[[InlineKeyboardButton(text=f"Выбрать {c.display()}",callback_data=f"bj:card:{i}")] for i,c in enumerate(game.pending_cards if game.pending_choice=="dice" else game.human.cards)]
        else:
            rows=[[InlineKeyboardButton(text="Взять карту",callback_data="bj:hit"),InlineKeyboardButton(text="Остановиться",callback_data="bj:stand")]]
            if game.human.inventory: rows.append([InlineKeyboardButton(text=ITEM_LABELS[i],callback_data=f"bj:use:{i}") for i in game.human.inventory])
    elif game.phase=="item_choice": rows=[[InlineKeyboardButton(text=ITEM_LABELS[i],callback_data=f"bj:item:{i}")] for i in game.pending_items]
    elif game.phase=="round_over": rows=[[InlineKeyboardButton(text="Следующий раунд",callback_data="bj:next")]]
    elif game.phase=="finished": rows=[[InlineKeyboardButton(text="Новая игра",callback_data="bj:new")]]
    return InlineKeyboardMarkup(inline_keyboard=rows)
def _render(game,result=None)->str:
    lines=[f"Раунд {game.round_number}",f"Ваши карты: {' '.join(c.display() for c in game.human.cards)}",f"Сумма: {game.human.total} | Фишки: {game.human.chips}",f"Инвентарь: {', '.join(ITEM_LABELS[i] for i in game.human.inventory) or 'пуст'}"]
    for p in game.players[1:]:
        revealed=game.revealed or game.phase in {"round_over","item_choice","finished"}
        cards=' '.join(c.display() for c in p.cards) if revealed else f"{len(p.cards)} карт(ы)"
        lines.append(f"{p.name}: {cards} | сумма: {p.total} | фишки: {p.chips}")
    if result: lines.extend([f"Урон раунда: {result['damage']}","Потери: "+", ".join(f"{n}: −{v}" for n,v in result["losses"].items())])
    if game.phase=="finished": lines.append("Игра окончена.")
    return "\n".join(lines)
def build_router(service: BlackjackService,activity: ActivityTracker,spam: SpamGuard)->Router:
    router=Router(name="blackjack")
    async def allowed(message: Message)->bool:
        status=await spam.check(message.from_user.id,"blackjack")
        if status!="allowed":
            if status=="newly_blocked": await message.answer("Слишком много сообщений. Доступ временно ограничен на 30 минут.")
            return False
        await activity.touch(message.from_user.id); return True
    @router.message(Command("start"))
    async def start(message: Message)->None:
        if not await allowed(message): return
        game=await service.get(message.from_user.id)
        if game: await message.answer(_render(game),reply_markup=_keyboard(game))
        else: await message.answer("Одиночная карточная игра против ИИ. Команды: /newgame [1|3], /resume, /rules")
    @router.message(Command("newgame"))
    async def new_game(message: Message)->None:
        if not await allowed(message): return
        args=(message.text or "").split(); count=3
        if len(args)>1:
            if args[1] not in {"1","3"}: await message.answer("Формат: /newgame [1|3]"); return
            count=int(args[1])
        game=start_game(message.from_user.id,count); await service.save(game); await message.answer(_render(game),reply_markup=_keyboard(game))
    @router.message(Command("resume"))
    async def resume(message: Message)->None:
        if not await allowed(message): return
        game=await service.get(message.from_user.id)
        if game: await message.answer(_render(game),reply_markup=_keyboard(game))
        else: await message.answer("Активной игры нет. Напишите /newgame.")
    @router.message(Command("rules"))
    async def rules(message: Message)->None:
        if await allowed(message): await message.answer("У каждого 9 фишек. Карты 2–10 — номинал, J/Q/K — 10, туз — 1 или 11. Перебор — больше 25 и стоит 4 фишки. Игроки ниже лидера теряют фиксированный урон: 1 в раундах 1–3, затем +1 каждые 4 раунда. Предметы: Шприц +2; Кости — выбрать одну из двух карт; Шулер заставляет соперника взять случайную карту; Ножницы удаляют выбранную карту. Предметы используются в свой ход.")
    @router.callback_query(F.data.startswith("bj:"))
    async def action(callback: CallbackQuery)->None:
        uid=callback.from_user.id
        if await spam.check(uid,"blackjack")!="allowed": await callback.answer("Действие временно недоступно.",show_alert=True); return
        await activity.touch(uid); game=await service.get(uid)
        if game is None: await callback.answer("Активной игры нет.",show_alert=True); return
        result=None; parts=callback.data.split(":")
        try:
            if parts[1]=="hit":
                card=hit(game); await callback.answer(f"Вам выпала {card.display()}")
                if game.human.busted: finish_round(game); result=resolve_round(game)
            elif parts[1]=="stand": stand(game); result=resolve_round(game); await callback.answer("Раунд завершён.")
            elif parts[1]=="item": choose_item(game,parts[2]); await callback.answer("Предмет добавлен.")
            elif parts[1]=="use":
                cards=use_item(game,parts[2]); await callback.answer("Выберите карту." if cards else "Предмет использован.")
            elif parts[1]=="card": choose_card(game,int(parts[2])); await callback.answer("Выбор сохранён.")
            elif parts[1]=="next": next_round(game); await callback.answer("Следующий раунд.")
            elif parts[1]=="new": game=start_game(uid,3); await callback.answer("Новая игра.")
            else: await callback.answer("Неизвестное действие.",show_alert=True); return
        except (ValueError,IndexError) as exc: await callback.answer(str(exc) or "Некорректное действие.",show_alert=True); return
        await service.save(game); await callback.message.edit_text(_render(game,result),reply_markup=_keyboard(game))
    return router
