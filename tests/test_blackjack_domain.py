"""Unit tests for Blackjack domain rules (not executed during implementation)."""
import pytest
from tg_system.blackjack_bot.domain import Card, Game, Player, choose_card, choose_item, next_round, round_damage, start_game, use_item, resolve_round

@pytest.mark.parametrize(("round_number","expected"), [(1,1),(2,1),(3,1),(4,2),(7,2),(8,3),(11,3),(12,4)])
def test_round_damage_is_fixed_by_round(round_number: int, expected: int) -> None:
    assert round_damage(round_number) == expected

def test_start_game_gives_nine_chips_and_two_cards_each() -> None:
    game = start_game(12345, 1)
    assert len(game.players) == 2
    assert all(p.chips == 9 and len(p.cards) == 2 for p in game.players)

def test_ace_is_eleven_or_one_to_avoid_bust() -> None:
    assert Player("test", cards=[Card("A","♠"),Card("9","♥"),Card("8","♦")]).total == 18

def test_target_17_event_uses_lower_bust_limit() -> None:
    p = Player("test", cards=[Card("10","♠"),Card("8","♥")], bust_limit=17)
    assert p.busted

def test_bust_costs_four_chips() -> None:
    game = Game(12345,1,[Player("Вы",cards=[Card("10","♠"),Card("10","♥"),Card("6","♦")],is_human=True),Player("Соперник 1",cards=[Card("10","♦"),Card("10","♣")])],[],turn_index=1,phase="round_over")
    assert resolve_round(game)["losses"]["Вы"] == 4

def test_losing_player_takes_round_damage_not_score_difference() -> None:
    game = Game(12345,4,[Player("Вы",cards=[Card("10","♠"),Card("10","♥")],is_human=True),Player("Соперник 1",cards=[Card("10","♦"),Card("9","♣")])],[],turn_index=2,phase="round_over")
    result = resolve_round(game)
    assert result["damage"] == 2 and result["losses"] == {"Вы":0,"Соперник 1":2}

def test_double_price_doubles_round_damage_only() -> None:
    game = Game(12345,4,[Player("Вы",cards=[Card("10","♠"),Card("10","♥")],is_human=True),Player("Соперник 1",cards=[Card("10","♦"),Card("9","♣")])],[],turn_index=2,phase="round_over",event_name="double_price")
    result = resolve_round(game)
    assert result["damage"] == 4 and result["losses"] == {"Вы":0,"Соперник 1":4}

@pytest.mark.parametrize(("event","cards","limit","revealed"), [("target_17",2,17,False),("open_cards",2,25,True),("double_price",2,25,False),("three_cards",3,25,False)])
def test_events_are_applied_and_then_cleared(monkeypatch,event,cards,limit,revealed) -> None:
    game = start_game(12345,1)
    game.phase = "round_over"
    monkeypatch.setattr("tg_system.blackjack_bot.domain.random.choice",lambda _:event)
    for _ in range(3):
        next_round(game)
        if game.round_number < 4: game.phase = "round_over"
    assert game.round_number == 4 and game.event_name == event
    assert all(len(p.cards) == cards and p.bust_limit == limit for p in game.players)
    assert game.revealed is revealed
    game.phase = "round_over"
    next_round(game)
    assert game.event_name is None and all(p.bust_limit == 25 for p in game.players)

def test_dice_item_requires_choice_and_adds_only_selected_card() -> None:
    game = start_game(12345,1); game.human.inventory.append("dice")
    choices = use_item(game,"dice")
    selected = choose_card(game,1)
    assert choices is not None and selected == choices[1] and game.human.cards[-1] == selected
    assert "dice" not in game.human.inventory

def test_duplicate_items_are_allowed() -> None:
    game = start_game(12345,1); game.phase="item_choice"; game.pending_items=["syringe","dice"]
    choose_item(game,"syringe"); game.phase="item_choice"; game.pending_items=["syringe","dice"]
    choose_item(game,"syringe")
    assert game.human.inventory == ["syringe","syringe"]
