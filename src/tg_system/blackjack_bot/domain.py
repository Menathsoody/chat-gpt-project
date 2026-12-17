"""Pure game rules for the single-player, no-stakes card game."""
from __future__ import annotations

import random
import uuid
from dataclasses import dataclass, field
from typing import Literal

Suit = Literal["♠", "♥", "♦", "♣"]
Item = Literal["syringe", "dice", "cheater", "scissors"]
SUITS: tuple[Suit, ...] = ("♠", "♥", "♦", "♣")
RANKS = ("2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A")
ITEMS: tuple[Item, ...] = ("syringe", "dice", "cheater", "scissors")
EVENTS = ("target_17", "open_cards", "double_price", "three_cards")
EVENT_LABELS = {
    "target_17": "Игра до 17",
    "open_cards": "Открытые карты",
    "double_price": "Двойная цена",
    "three_cards": "Три карты",
}
ITEM_LABELS = {
    "syringe": "Шприц (+2 фишки)",
    "dice": "Кости",
    "cheater": "Шулер",
    "scissors": "Ножницы",
}


@dataclass(slots=True)
class Card:
    rank: str
    suit: Suit

    @property
    def value(self) -> int:
        if self.rank in {"J", "Q", "K"}:
            return 10
        if self.rank == "A":
            return 11
        return int(self.rank)

    def display(self) -> str:
        return f"{self.rank}{self.suit}"


@dataclass(slots=True)
class Player:
    name: str
    chips: int = 9
    cards: list[Card] = field(default_factory=list)
    active: bool = True
    is_human: bool = False
    inventory: list[Item] = field(default_factory=list)
    bust_limit: int = 25

    @property
    def total(self) -> int:
        total = sum(card.value for card in self.cards)
        aces = sum(card.rank == "A" for card in self.cards)
        while total > self.bust_limit and aces:
            total -= 10
            aces -= 1
        return total

    @property
    def busted(self) -> bool:
        return self.total > self.bust_limit


@dataclass(slots=True)
class Game:
    telegram_id: int
    round_number: int
    players: list[Player]
    deck: list[Card]
    turn_index: int = 0
    phase: str = "playing"
    pending_items: list[Item] = field(default_factory=list)
    pending_choice: str | None = None
    pending_cards: list[Card] = field(default_factory=list)
    event_name: str | None = None
    revealed: bool = False
    revision: int = 0
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex)

    @property
    def human(self) -> Player:
        return self.players[0]

    @property
    def current_player(self) -> Player | None:
        if self.phase != "playing" or self.turn_index >= len(self.players):
            return None
        return self.players[self.turn_index]


def build_deck() -> list[Card]:
    deck = [Card(rank, suit) for suit in SUITS for rank in RANKS]
    random.shuffle(deck)
    return deck


def draw(game: Game) -> Card:
    if not game.deck:
        raise ValueError("Колода закончилась")
    return game.deck.pop()


def round_damage(round_number: int) -> int:
    """Return fixed round damage: +1 every four rounds, starting at 1."""
    if round_number < 1:
        raise ValueError("Номер раунда должен быть положительным")
    return 1 + round_number // 4


def start_game(telegram_id: int, opponent_count: int = 3) -> Game:
    if telegram_id <= 0 or opponent_count not in (1, 3):
        raise ValueError("Нужен положительный Telegram ID и 1 или 3 соперника")
    players = [Player("Вы", is_human=True)] + [
        Player(f"Соперник {index}") for index in range(1, opponent_count + 1)
    ]
    game = Game(telegram_id, 1, players, build_deck())
    for player in game.players:
        player.cards.extend((draw(game), draw(game)))
    return game


def hit(game: Game) -> Card:
    player = game.current_player
    if (
        player is None or not player.is_human or not player.active
        or player.chips <= 0 or game.pending_choice is not None
    ):
        raise ValueError("Сейчас нельзя взять карту")
    card = draw(game)
    player.cards.append(card)
    if player.busted:
        player.active = False
        game.turn_index += 1
    return card


def _best_scissors_index(player: Player) -> int | None:
    safe: list[tuple[int, int]] = []
    for index in range(len(player.cards)):
        remaining = player.cards[:index] + player.cards[index + 1:]
        candidate = Player(player.name, cards=remaining, bust_limit=player.bust_limit)
        if not candidate.busted:
            safe.append((candidate.total, index))
    return max(safe)[1] if safe else None


def _ai_turn(game: Game, opponent: Player) -> None:
    """Use helpful items on the AI's turn, then stop at 18 or the event limit."""
    if opponent.chips <= 0:
        opponent.active = False
        return

    while "syringe" in opponent.inventory:
        opponent.chips += 2
        opponent.inventory.remove("syringe")

    if opponent.busted and "scissors" in opponent.inventory:
        index = _best_scissors_index(opponent)
        if index is not None:
            opponent.cards.pop(index)
            opponent.inventory.remove("scissors")

    stop_score = min(18, opponent.bust_limit)
    if "dice" in opponent.inventory and opponent.total < stop_score and len(game.deck) >= 2:
        choices = [draw(game), draw(game)]
        evaluated = [
            Player(opponent.name, cards=opponent.cards + [card], bust_limit=opponent.bust_limit)
            for card in choices
        ]
        safe = [i for i, candidate in enumerate(evaluated) if not candidate.busted]
        if safe:
            selected = min(
                safe,
                key=lambda i: (
                    evaluated[i].total > stop_score,
                    abs(stop_score - evaluated[i].total),
                ),
            )
        else:
            selected = min(range(2), key=lambda i: evaluated[i].total)
        opponent.cards.append(choices[selected])
        opponent.inventory.remove("dice")

    if (
        "cheater" in opponent.inventory
        and game.human.chips > 0
        and not game.human.busted
        and game.human.total >= max(17, game.human.bust_limit - 6)
        and game.deck
    ):
        game.human.cards.append(draw(game))
        if game.human.busted:
            game.human.active = False
        opponent.inventory.remove("cheater")

    while opponent.total < stop_score and not opponent.busted and game.deck:
        opponent.cards.append(draw(game))
    opponent.active = False


def finish_round(game: Game) -> None:
    """Run AI turns after the human has stood or busted."""
    if game.phase != "playing" or game.turn_index == 0:
        raise ValueError("Сначала завершите свой ход")
    while game.turn_index < len(game.players):
        _ai_turn(game, game.players[game.turn_index])
        game.turn_index += 1
    game.phase = "round_over"


def stand(game: Game) -> None:
    player = game.current_player
    if (
        player is None or not player.is_human or not player.active
        or player.chips <= 0 or game.pending_choice is not None
    ):
        raise ValueError("Сейчас нельзя завершить ход")
    player.active = False
    game.turn_index += 1
    finish_round(game)


def resolve_round(game: Game) -> dict[str, object]:
    if game.phase != "round_over":
        raise ValueError("Раунд ещё не завершён")
    valid_scores = [
        player.total for player in game.players
        if not player.busted and player.chips > 0
    ]
    leader_score = max(valid_scores, default=0)
    damage = round_damage(game.round_number)
    if game.event_name == "double_price":
        damage *= 2

    losses: dict[str, int] = {}
    for player in game.players:
        if player.busted:
            loss = 4
        elif player.chips > 0 and player.total < leader_score:
            loss = damage
        else:
            loss = 0
        actual = min(player.chips, loss)
        player.chips -= actual
        losses[player.name] = actual
        if player.chips <= 0:
            player.active = False
        if actual and not player.is_human and len(player.inventory) < 4:
            offered = random.sample(list(ITEMS), k=2)
            player.inventory.append(random.choice(offered))

    game.pending_items.clear()
    if game.human.chips <= 0 or sum(p.chips > 0 for p in game.players) <= 1:
        game.phase = "finished"
    elif losses["Вы"] and len(game.human.inventory) < 4:
        game.pending_items = random.sample(list(ITEMS), k=2)
        game.phase = "item_choice"
    else:
        game.phase = "round_over"
    return {"damage": damage, "losses": losses}


def choose_item(game: Game, item: Item) -> None:
    if (
        game.phase != "item_choice"
        or item not in game.pending_items
        or len(game.human.inventory) >= 4
    ):
        raise ValueError("Этот предмет сейчас недоступен")
    game.human.inventory.append(item)
    game.pending_items.clear()
    game.phase = "round_over"


def use_item(game: Game, item: Item) -> list[Card] | None:
    if (
        game.phase != "playing"
        or game.turn_index != 0
        or not game.human.active
        or game.human.chips <= 0
        or game.pending_choice is not None
        or item not in game.human.inventory
    ):
        raise ValueError("Предмет можно использовать только в свой ход")

    if item == "syringe":
        game.human.chips += 2
        game.human.inventory.remove(item)
        return None

    if item == "dice":
        if len(game.deck) < 2:
            raise ValueError("В колоде недостаточно карт")
        game.pending_cards = [draw(game), draw(game)]
        game.pending_choice = "dice"
        return list(game.pending_cards)

    if item == "scissors":
        if not game.human.cards:
            raise ValueError("Нет карты для удаления")
        game.pending_choice = "scissors"
        return list(game.human.cards)

    if item == "cheater":
        targets = [player for player in game.players[1:] if player.chips > 0]
        if not targets:
            raise ValueError("Нет активного соперника")
        game.pending_choice = "cheater"
        return []

    raise ValueError("Неизвестный предмет")


def choose_card(game: Game, index: int) -> Card:
    if game.phase != "playing" or game.turn_index != 0 or not game.human.active:
        raise ValueError("Сейчас нельзя выбирать карту")

    if game.pending_choice == "dice":
        if index not in (0, 1) or len(game.pending_cards) != 2:
            raise ValueError("Неверный выбор карты")
        chosen = game.pending_cards[index]
        game.human.cards.append(chosen)
        game.pending_cards.clear()
        game.pending_choice = None
        game.human.inventory.remove("dice")
        if game.human.busted:
            game.human.active = False
            game.turn_index += 1
        return chosen

    if game.pending_choice == "scissors":
        if not 0 <= index < len(game.human.cards):
            raise ValueError("Неверный номер карты")
        removed = game.human.cards.pop(index)
        game.pending_choice = None
        game.human.inventory.remove("scissors")
        return removed

    raise ValueError("Сейчас нет выбора карты")


def choose_target(game: Game, index: int) -> Card:
    if (
        game.phase != "playing"
        or game.turn_index != 0
        or not game.human.active
        or game.pending_choice != "cheater"
    ):
        raise ValueError("Сейчас нельзя выбирать соперника")
    targets = [player for player in game.players[1:] if player.chips > 0]
    if not 0 <= index < len(targets):
        raise ValueError("Неверный соперник")
    card = draw(game)
    targets[index].cards.append(card)
    game.pending_choice = None
    game.human.inventory.remove("cheater")
    return card


def next_round(game: Game) -> bool:
    if game.phase != "round_over":
        raise ValueError("Сначала завершите текущий раунд")
    if game.human.chips <= 0 or sum(player.chips > 0 for player in game.players) <= 1:
        game.phase = "finished"
        return False

    game.round_number += 1
    game.event_name = random.choice(EVENTS) if game.round_number % 4 == 0 else None
    game.revealed = game.event_name == "open_cards"
    bust_limit = 17 if game.event_name == "target_17" else 25
    game.deck = build_deck()
    game.turn_index = 0
    game.pending_choice = None
    game.pending_cards.clear()
    game.pending_items.clear()

    for player in game.players:
        player.cards.clear()
        player.active = player.chips > 0
        player.bust_limit = bust_limit
        if player.active:
            initial_cards = 3 if game.event_name == "three_cards" else 2
            player.cards.extend(draw(game) for _ in range(initial_cards))
            if player.busted:
                player.active = False

    game.phase = "playing"
    return True
