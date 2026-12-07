"""Unit tests for Blackjack domain rules (not executed during implementation)."""
import pytest

from tg_system.blackjack_bot.domain import (
    Card,
    Game,
    Player,
    choose_card,
    choose_item,
    round_damage,
    start_game,
    use_item,
    resolve_round,
)


@pytest.mark.parametrize(
    ("round_number", "expected"),
    [(1, 1), (2, 1), (3, 1), (4, 2), (7, 2), (8, 3), (11, 3), (12, 4)],
)
def test_round_damage_is_fixed_by_round(round_number: int, expected: int) -> None:
    assert round_damage(round_number) == expected


def test_start_game_gives_nine_chips_and_two_cards_each() -> None:
    game = start_game(12345, opponent_count=1)
    assert len(game.players) == 2
    assert all(player.chips == 9 for player in game.players)
    assert all(len(player.cards) == 2 for player in game.players)


def test_ace_is_eleven_or_one_to_avoid_bust() -> None:
    player = Player("test", cards=[
        Card("A", "♠"), Card("9", "♥"), Card("8", "♦"),
    ])
    assert player.total == 18


def test_bust_costs_four_chips() -> None:
    game = Game(
        telegram_id=12345,
        round_number=1,
        players=[
            Player("Вы", cards=[Card("10", "♠"), Card("10", "♥"), Card("6", "♦")], is_human=True),
            Player("Соперник 1", cards=[Card("10", "♦"), Card("10", "♣")]),
        ],
        deck=[],
        turn_index=1,
        phase="round_over",
    )
    result = resolve_round(game)
    assert result["losses"]["Вы"] == 4


def test_losing_player_takes_round_damage_not_score_difference() -> None:
    game = Game(
        telegram_id=12345,
        round_number=4,
        players=[
            Player("Вы", cards=[Card("10", "♠"), Card("10", "♥")], is_human=True),
            Player("Соперник 1", cards=[Card("10", "♦"), Card("9", "♣")]),
        ],
        deck=[],
        turn_index=2,
        phase="round_over",
    )
    result = resolve_round(game)
    assert result["damage"] == 2
    assert result["losses"] == {"Вы": 0, "Соперник 1": 2}


def test_dice_item_requires_choice_and_adds_only_selected_card() -> None:
    game = start_game(12345, opponent_count=1)
    game.human.inventory.append("dice")
    choices = use_item(game, "dice")
    assert choices is not None and len(choices) == 2
    selected = choose_card(game, 1)
    assert selected == choices[1]
    assert game.human.cards[-1] == selected
    assert "dice" not in game.human.inventory


def test_duplicate_items_are_allowed_until_inventory_limit() -> None:
    game = start_game(12345, opponent_count=1)
    game.phase = "item_choice"
    game.pending_items = ["syringe", "dice"]
    choose_item(game, "syringe")
    game.phase = "item_choice"
    game.pending_items = ["syringe", "dice"]
    choose_item(game, "syringe")
    assert game.human.inventory == ["syringe", "syringe"]
