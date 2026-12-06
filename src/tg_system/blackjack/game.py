"""Pure game rules for the single-player Blackjack-style survival game."""

from __future__ import annotations

import random
from typing import Any

SUITS = ("♠", "♥", "♦", "♣")
RANKS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
ITEMS = ("syringe", "dice", "cheater", "scissors")
ITEM_LABELS = {
    "syringe": "Шприц (+2 здоровья)",
    "dice": "Кости (взять 2 карты и выбрать 1)",
    "cheater": "Шулер (соперник берёт случайную карту)",
    "scissors": "Ножницы (убрать одну свою карту)",
}


def _new_deck(rng: random.Random) -> list[str]:
    deck = [f"{rank}{suit}" for suit in SUITS for rank in RANKS]
    rng.shuffle(deck)
    return deck


def card_value(card: str) -> int:
    rank = card[:-1]
    if rank in {"J", "Q", "K"}:
        return 10
    if rank == "A":
        return 11
    return int(rank)


def hand_total(cards: list[str]) -> int:
    total = sum(card_value(card) for card in cards)
    aces = sum(card.startswith("A") for card in cards)
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


def _draw(state: dict[str, Any], rng: random.Random) -> str:
    if not state["deck"]:
        state["deck"] = _new_deck(rng)
    return state["deck"].pop()


def _deal_round(state: dict[str, Any], rng: random.Random) -> None:
    state["deck"] = _new_deck(rng)
    state["player"]["cards"] = [_draw(state, rng), _draw(state, rng)]
    for bot in state["bots"]:
        bot["cards"] = [_draw(state, rng), _draw(state, rng)]
    state["phase"] = "player"
    state["item_choices"] = None
    state["pending_dice"] = None


def new_game(telegram_id: int, rng: random.Random | None = None) -> dict[str, Any]:
    """Create a game with three AI opponents and nine starting health points."""
    rng = rng or random.Random()
    state: dict[str, Any] = {
        "telegram_id": telegram_id,
        "round": 1,
        "phase": "player",
        "player": {"health": 9, "cards": [], "items": []},
        "bots": [
            {"name": f"Соперник {index}", "health": 9, "cards": []}
            for index in range(1, 4)
        ],
        "deck": [],
        "item_choices": None,
        "pending_dice": None,
        "finished": False,
        "result": None,
    }
    _deal_round(state, rng)
    return state


def calculate_damage(totals: list[int], multiplier: int = 1) -> list[int]:
    """Calculate losses: leader difference, or distance above 21 for a bust."""
    if not totals or multiplier < 1:
        raise ValueError("Scores and a positive damage multiplier are required")
    scores = [(21 if total > 21 else total, total > 21) for total in totals]
    leader_score = max(score for score, _bust in scores)
    return [
        max(0, total - 21 if bust else leader_score - score) * multiplier
        for (score, bust), total in zip(scores, totals, strict=True)
    ]


def _start_next_round(state: dict[str, Any], rng: random.Random) -> None:
    if state["player"]["health"] <= 0:
        state["finished"] = True
        state["phase"] = "finished"
        state["result"] = "Поражение: здоровье закончилось."
        return
    if all(bot["health"] <= 0 for bot in state["bots"]):
        state["finished"] = True
        state["phase"] = "finished"
        state["result"] = "Победа: все соперники выбыли."
        return
    state["round"] += 1
    _deal_round(state, rng)


def _resolve_round(state: dict[str, Any], rng: random.Random) -> None:
    for bot in state["bots"]:
        while bot["health"] > 0 and hand_total(bot["cards"]) < 17:
            bot["cards"].append(_draw(state, rng))

    living_bots = [bot for bot in state["bots"] if bot["health"] > 0]
    participants = [state["player"], *living_bots]
    totals = [hand_total(person["cards"]) for person in participants]
    multiplier = min(3, 1 + (state["round"] - 1) // 3)
    losses = calculate_damage(totals, multiplier)
    leader_score = max(21 if total > 21 else total for total in totals)

    for person, loss in zip(participants, losses, strict=True):
        person["health"] = max(0, person["health"] - loss)

    player_loss = losses[0]
    state["last_round"] = {
        "leader_score": leader_score,
        "multiplier": multiplier,
        "player_loss": player_loss,
        "scores": [
            {"name": "Ты" if index == 0 else living_bots[index - 1]["name"],
             "total": totals[index], "loss": losses[index],
             "health": person["health"]}
            for index, person in enumerate(participants)
        ],
    }
    if player_loss > 0 and state["player"]["health"] > 0 and len(state["player"]["items"]) < 4:
        state["item_choices"] = [rng.choice(ITEMS), rng.choice(ITEMS)]
        state["phase"] = "reward"
        return
    _start_next_round(state, rng)


def player_hit(state: dict[str, Any], rng: random.Random | None = None) -> None:
    if state["finished"] or state["phase"] != "player":
        raise ValueError("Сейчас нельзя брать карту.")
    if state.get("pending_dice") is not None:
        raise ValueError("Сначала выбери карту Костей командой /dice 1 или /dice 2.")
    rng = rng or random.Random()
    state["player"]["cards"].append(_draw(state, rng))
    if hand_total(state["player"]["cards"]) > 21:
        _resolve_round(state, rng)


def player_stand(state: dict[str, Any], rng: random.Random | None = None) -> None:
    if state["finished"] or state["phase"] != "player":
        raise ValueError("Сейчас нельзя завершить ход.")
    if state.get("pending_dice") is not None:
        raise ValueError("Сначала выбери карту Костей командой /dice 1 или /dice 2.")
    _resolve_round(state, rng or random.Random())


def choose_item(state: dict[str, Any], choice: int, rng: random.Random | None = None) -> None:
    if state["phase"] != "reward" or not state["item_choices"]:
        raise ValueError("Сейчас нет выбора предмета.")
    if choice not in (1, 2):
        raise ValueError("Выбери 1 или 2.")
    if len(state["player"]["items"]) >= 4:
        raise ValueError("Инвентарь уже заполнен.")
    item = state["item_choices"][choice - 1]
    state["player"]["items"].append(item)
    state["item_choices"] = None
    _start_next_round(state, rng or random.Random())


def use_item(
    state: dict[str, Any],
    item_index: int,
    *,
    card_index: int | None = None,
    dice_choice: int | None = None,
    rng: random.Random | None = None,
) -> None:
    """Use one held item during the player's own turn."""
    if state["finished"] or state["phase"] != "player":
        raise ValueError("Предметы можно использовать только в свой ход.")
    items = state["player"]["items"]
    if item_index < 1 or item_index > len(items):
        raise ValueError("Такого предмета нет в инвентаре.")
    rng = rng or random.Random()
    item = items[item_index - 1]
    if state.get("pending_dice") is not None and not (item == "dice" and dice_choice is not None):
        raise ValueError("Сначала выбери одну из двух карт Костей командой /dice 1 или /dice 2.")

    if item == "syringe":
        state["player"]["health"] += 2
    elif item == "dice":
        if dice_choice is None:
            state["pending_dice"] = [_draw(state, rng), _draw(state, rng)]
            return
        if state["pending_dice"] is None or dice_choice not in (1, 2):
            raise ValueError("Сначала запроси две карты и выбери 1 или 2.")
        state["player"]["cards"].append(state["pending_dice"][dice_choice - 1])
        state["pending_dice"] = None
    elif item == "cheater":
        living = [bot for bot in state["bots"] if bot["health"] > 0]
        if not living:
            raise ValueError("Нет соперников, на которых можно применить предмет.")
        target = rng.choice(living)
        target["cards"].append(_draw(state, rng))
    elif item == "scissors":
        cards = state["player"]["cards"]
        if card_index is None or card_index < 1 or card_index > len(cards):
            raise ValueError("Укажи номер своей карты для удаления.")
        cards.pop(card_index - 1)
    else:
        raise ValueError("Неизвестный предмет.")

    items.pop(item_index - 1)
    if hand_total(state["player"]["cards"]) > 21:
        _resolve_round(state, rng)


def render_state(state: dict[str, Any]) -> str:
    player = state["player"]
    cards = " ".join(player["cards"])
    lines = [
        f"Раунд {state['round']} · здоровье: {player['health']}",
        f"Твои карты: {cards} = {hand_total(player['cards'])}",
    ]
    for bot in state["bots"]:
        lines.append(
            f"{bot['name']}: здоровье {bot['health']}; "
            f"{' '.join(bot['cards'])} = {hand_total(bot['cards'])}"
        )
    lines.append(
        "Инвентарь: " + (
            ", ".join(f"{i}. {ITEM_LABELS[item]}" for i, item in enumerate(player["items"], 1))
            if player["items"] else "пуст"
        )
    )
    if state.get("last_round"):
        last = state["last_round"]
        lines.append(
            f"Итог прошлого раунда: лидер {last['leader_score']}, "
            f"множитель урона ×{last['multiplier']}, потеряно здоровья: {last['player_loss']}."
        )
    if state["phase"] == "player":
        lines.append("Твой ход: /hit, /stand или /use <номер предмета>.")
    elif state["phase"] == "reward":
        choices = state["item_choices"]
        lines.append(
            "Выбери предмет: /take 1 — "
            f"{ITEM_LABELS[choices[0]]}; /take 2 — {ITEM_LABELS[choices[1]]}."
        )
    elif state["phase"] == "finished":
        lines.append(state["result"] or "Игра завершена.")
    return "\n".join(lines)
