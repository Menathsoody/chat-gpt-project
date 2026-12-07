"""Pure game rules for the single-player, no-stakes card game."""
from __future__ import annotations
import random
from dataclasses import dataclass, field
from typing import Literal
Suit = Literal["♠", "♥", "♦", "♣"]
Item = Literal["syringe", "dice", "cheater", "scissors"]
SUITS: tuple[Suit, ...] = ("♠", "♥", "♦", "♣")
RANKS = ("2","3","4","5","6","7","8","9","10","J","Q","K","A")
ITEMS: tuple[Item, ...] = ("syringe","dice","cheater","scissors")
ITEM_LABELS = {"syringe":"Шприц (+2 фишки)","dice":"Кости","cheater":"Шулер","scissors":"Ножницы"}
@dataclass(slots=True)
class Card:
    rank: str
    suit: Suit
    @property
    def value(self) -> int:
        return 10 if self.rank in {"J","Q","K"} else (11 if self.rank=="A" else int(self.rank))
    def display(self) -> str: return f"{self.rank}{self.suit}"
@dataclass(slots=True)
class Player:
    name: str
    chips: int = 9
    cards: list[Card] = field(default_factory=list)
    active: bool = True
    is_human: bool = False
    inventory: list[Item] = field(default_factory=list)
    @property
    def total(self) -> int:
        total=sum(c.value for c in self.cards); aces=sum(c.rank=="A" for c in self.cards)
        while total>25 and aces: total-=10; aces-=1
        return total
    @property
    def busted(self) -> bool: return self.total>25
@dataclass(slots=True)
class Game:
    telegram_id: int
    round_number: int
    players: list[Player]
    deck: list[Card]
    turn_index: int=0
    phase: str="playing"
    pending_items: list[Item]=field(default_factory=list)
    pending_choice: str|None=None
    pending_cards: list[Card]=field(default_factory=list)
    event_name: str|None=None
    revealed: bool=False
    @property
    def human(self) -> Player: return self.players[0]
    @property
    def current_player(self) -> Player|None:
        return self.players[self.turn_index] if self.phase=="playing" and self.turn_index<len(self.players) else None
def build_deck() -> list[Card]:
    deck=[Card(rank,suit) for suit in SUITS for rank in RANKS]; random.shuffle(deck); return deck
def draw(game: Game) -> Card:
    if not game.deck: raise ValueError("Колода закончилась")
    return game.deck.pop()
def round_damage(round_number: int) -> int:
    if round_number<1: raise ValueError("Номер раунда должен быть положительным")
    return 1+round_number//4
def start_game(telegram_id: int, opponent_count: int=3) -> Game:
    if telegram_id<=0 or opponent_count not in (1,3): raise ValueError("Нужен положительный Telegram ID и 1 или 3 соперника")
    game=Game(telegram_id,1,[Player("Вы",is_human=True)]+[Player(f"Соперник {i}") for i in range(1,opponent_count+1)],build_deck())
    for player in game.players: player.cards.extend((draw(game),draw(game)))
    return game
def hit(game: Game) -> Card:
    player=game.current_player
    if player is None or not player.is_human: raise ValueError("Сейчас не ваш ход")
    card=draw(game); player.cards.append(card)
    if player.busted: player.active=False; game.turn_index+=1
    return card
def finish_round(game: Game) -> None:
    if game.phase!="playing" or game.turn_index==0: raise ValueError("Сначала завершите свой ход")
    while game.turn_index<len(game.players):
        opponent=game.players[game.turn_index]
        if opponent.chips>0:
            while opponent.total<18 and not opponent.busted and game.deck: opponent.cards.append(draw(game))
        opponent.active=False; game.turn_index+=1
    game.phase="round_over"
def stand(game: Game) -> None:
    player=game.current_player
    if player is None or not player.is_human: raise ValueError("Сейчас не ваш ход")
    player.active=False; game.turn_index+=1; finish_round(game)
def resolve_round(game: Game) -> dict[str, object]:
    if game.phase!="round_over": raise ValueError("Раунд ещё не завершён")
    valid=[p.total for p in game.players if not p.busted and p.chips>0]; leader=max(valid,default=0); damage=round_damage(game.round_number); losses={}
    for player in game.players:
        loss=4 if player.busted else (damage if player.chips>0 and player.total<leader else 0)
        actual=min(player.chips,loss); player.chips-=actual; losses[player.name]=actual
        if player.chips<=0: player.active=False
        if actual and not player.is_human and len(player.inventory)<4: player.inventory.append(random.choice(random.sample(list(ITEMS),2)))
    game.pending_items=random.sample(list(ITEMS),2) if losses["Вы"] and len(game.human.inventory)<4 else []
    game.phase="item_choice" if game.pending_items else "round_over"
    if not game.pending_items and sum(p.chips>0 for p in game.players)<=1: game.phase="finished"
    return {"damage":damage,"losses":losses}
def choose_item(game: Game,item: Item) -> None:
    if game.phase!="item_choice" or item not in game.pending_items or len(game.human.inventory)>=4: raise ValueError("Этот предмет сейчас недоступен")
    game.human.inventory.append(item); game.pending_items.clear()
    game.phase="finished" if sum(p.chips>0 for p in game.players)<=1 else "round_over"
def use_item(game: Game,item: Item) -> list[Card]|None:
    if game.phase!="playing" or game.turn_index!=0 or item not in game.human.inventory: raise ValueError("Предмет можно использовать только в свой ход")
    if item=="syringe": game.human.chips+=2; game.human.inventory.remove(item); return None
    if item=="dice": game.pending_cards=[draw(game),draw(game)]; game.pending_choice="dice"; return list(game.pending_cards)
    if item=="scissors": game.pending_choice="scissors"; return list(game.human.cards)
    if item=="cheater":
        targets=[p for p in game.players[1:] if p.chips>0]
        if not targets: raise ValueError("Нет активного соперника")
        min(targets,key=lambda p:p.total).cards.append(draw(game)); game.human.inventory.remove(item); return None
    raise ValueError("Неизвестный предмет")
def choose_card(game: Game,index: int) -> Card:
    if game.phase!="playing" or game.turn_index!=0: raise ValueError("Сейчас нельзя выбирать карту")
    if game.pending_choice=="dice":
        if index not in (0,1) or len(game.pending_cards)!=2: raise ValueError("Неверный выбор")
        card=game.pending_cards[index]; game.human.cards.append(card); game.pending_cards.clear(); game.pending_choice=None; game.human.inventory.remove("dice"); return card
    if game.pending_choice=="scissors":
        if not 0<=index<len(game.human.cards): raise ValueError("Неверный номер карты")
        card=game.human.cards.pop(index); game.pending_choice=None; game.human.inventory.remove("scissors"); return card
    raise ValueError("Сейчас нет выбора карты")
def next_round(game: Game) -> bool:
    if game.phase!="round_over": raise ValueError("Сначала завершите текущий раунд")
    if sum(p.chips>0 for p in game.players)<=1: game.phase="finished"; return False
    game.round_number+=1; game.deck=build_deck(); game.turn_index=0; game.pending_choice=None; game.pending_cards.clear(); game.revealed=False
    for player in game.players:
        player.cards.clear(); player.active=player.chips>0
        if player.active: player.cards.extend((draw(game),draw(game)))
    game.phase="playing"; return True
