"""Tests for the confirmed Blackjack game mechanics."""

import random

import pytest

from tg_system.blackjack.game import (
    calculate_damage,
    choose_item,
    hand_total,
    new_game,
    use_item,
)


def test_hand_total_handles_aces_as_eleven_or_one():
    assert hand_total(["A♠", "9♥"]) == 20
    assert hand_total(["A♠", "9♥", "5♦"]) == 15
    assert hand_total(["A♠", "A♥", "9♦"]) == 21


def test_damage_matches_confirmed_examples():
    assert calculate_damage([20, 19, 6, 13]) == [0, 1, 14, 7]
    assert calculate_damage([25, 21, 17]) == [4, 0, 4]
    assert calculate_damage([20, 19, 6, 13], multiplier=2) == [0, 2, 28, 14]


def test_new_game_starts_with_nine_health_and_three_ai_opponents():
    state = new_game(123, random.Random(7))
    assert state["player"]["health"] == 9
    assert [bot["health"] for bot in state["bots"]] == [9, 9, 9]
    assert len(state["bots"]) == 3
    assert len(state["player"]["cards"]) == 2


def test_item_reward_offers_two_choices_and_accepts_one():
    state = new_game(123, random.Random(7))
    state["phase"] = "reward"
    state["item_choices"] = ["syringe", "dice"]
    choose_item(state, 2, random.Random(7))
    assert state["player"]["items"] == ["dice"]
    assert state["phase"] == "player"
    assert state["round"] == 2


def test_syringe_adds_two_health_and_is_consumed():
    state = new_game(123, random.Random(7))
    state["player"]["health"] = 4
    state["player"]["items"] = ["syringe"]
    use_item(state, 1, rng=random.Random(1))
    assert state["player"]["health"] == 6
    assert state["player"]["items"] == []


def test_scissors_removes_selected_player_card():
    state = new_game(123, random.Random(7))
    state["player"]["cards"] = ["5♠", "10♥", "6♦"]
    state["player"]["items"] = ["scissors"]
    use_item(state, 1, card_index=2, rng=random.Random(1))
    assert state["player"]["cards"] == ["5♠", "6♦"]
    assert state["player"]["items"] == []


def test_dice_draws_two_then_keeps_selected_card():
    state = new_game(123, random.Random(7))
    state["player"]["items"] = ["dice"]
    use_item(state, 1, rng=random.Random(3))
    options = list(state["pending_dice"])
    use_item(state, 1, dice_choice=2, rng=random.Random(3))
    assert state["player"]["cards"][-1] == options[1]
    assert state["pending_dice"] is None
    assert state["player"]["items"] == []


def test_item_cannot_be_used_outside_player_turn():
    state = new_game(123, random.Random(7))
    state["phase"] = "reward"
    state["player"]["items"] = ["syringe"]
    with pytest.raises(ValueError):
        use_item(state, 1)


def test_pending_dice_choice_blocks_other_turn_actions():
    from tg_system.blackjack.game import player_hit, player_stand

    state = new_game(123, random.Random(7))
    state["pending_dice"] = ["2♠", "3♥"]
    with pytest.raises(ValueError, match="Сначала выбери карту Костей"):
        player_hit(state, random.Random(1))
    with pytest.raises(ValueError, match="Сначала выбери карту Костей"):
        player_stand(state, random.Random(1))
