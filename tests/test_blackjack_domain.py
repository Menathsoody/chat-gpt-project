"""Unit tests for Blackjack domain rules (not executed during implementation)."""
import pytest

from tg_system.blackjack_bot.domain import (
    Card,
    Game,
    Player,
    choose_card,
    choose_item,
    next_round,
    resolve_round,
    round_damage,
    start_game,
    use_item,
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
    player = Player(
        "test",
        cards=[Card("A", "♠"), Card("9", "♥"), Card("8", "♦")],
    )
    assert player.total == 18


def test_target_17_event_uses_lower_bust_limit() -> None:
    player = Player(
        "test",
        cards=[Card("10", "♠"), Card("8", "♥")],
        bust_limit=17,
    )
    assert player.busted


def test_bust_costs_four_chips() -> None:
    game = Game(
        telegram_id=12345,
        round_number=1,
        players=[
            Player(
                "Вы",
                cards=[Card("10", "♠"), Card("10", "♥"), Card("6", "♦")],
                is_human=True,
            ),
            Player(
                "Соперник 1",
                cards=[Card("10", "♦"), Card("10", "♣")],
            ),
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


@pytest.mark.parametrize(
    ("round_number", "expected_damage"),
    [(1, 2), (4, 4)],
)
def test_double_price_doubles_round_damage_only(
    round_number: int, expected_damage: int
) -> None:
    game = Game(
        telegram_id=12345,
        round_number=round_number,
        players=[
            Player("Вы", cards=[Card("10", "♠"), Card("10", "♥")], is_human=True),
            Player("Соперник 1", cards=[Card("10", "♦"), Card("9", "♣")]),
        ],
        deck=[],
        turn_index=2,
        phase="round_over",
        event_name="double_price",
    )
    result = resolve_round(game)
    assert result["damage"] == expected_damage
    assert result["losses"] == {"Вы": 0, "Соперник 1": expected_damage}


def test_double_price_does_not_double_the_four_chip_bust_penalty() -> None:
    game = Game(
        telegram_id=12345,
        round_number=1,
        players=[
            Player(
                "Вы",
                cards=[Card("10", "♠"), Card("10", "♥"), Card("6", "♦")],
                is_human=True,
            ),
            Player("Соперник 1", cards=[Card("10", "♦"), Card("10", "♣")]),
        ],
        deck=[],
        turn_index=2,
        phase="round_over",
        event_name="double_price",
    )
    result = resolve_round(game)
    assert result["damage"] == 2
    assert result["losses"] == {"Вы": 4, "Соперник 1": 0}


@pytest.mark.parametrize(
    ("event", "expected_cards", "expected_limit", "expected_revealed"),
    [
        ("target_17", 2, 17, False),
        ("open_cards", 2, 25, True),
        ("double_price", 2, 25, False),
        ("three_cards", 3, 25, False),
    ],
)
def test_events_are_applied_and_then_cleared(
    monkeypatch,
    event: str,
    expected_cards: int,
    expected_limit: int,
    expected_revealed: bool,
) -> None:
    game = start_game(12345, opponent_count=1)
    game.phase = "round_over"
    monkeypatch.setattr(
        "tg_system.blackjack_bot.domain.random.choice",
        lambda _events: event,
    )

    for _ in range(3):
        next_round(game)
        if game.round_number < 4:
            game.phase = "round_over"

    assert game.round_number == 4
    assert game.event_name == event
    assert all(len(player.cards) == expected_cards for player in game.players)
    assert all(player.bust_limit == expected_limit for player in game.players)
    assert game.revealed is expected_revealed

    game.phase = "round_over"
    next_round(game)
    assert game.event_name is None
    assert all(player.bust_limit == 25 for player in game.players)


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


def test_eliminated_human_cannot_start_another_round() -> None:
    game = start_game(12345, opponent_count=3)
    game.human.chips = 0
    game.phase = "round_over"
    assert next_round(game) is False
    assert game.phase == "finished"


def test_human_is_not_offered_items_after_elimination() -> None:
    game = Game(
        telegram_id=12345,
        round_number=1,
        players=[
            Player(
                "Вы", chips=1,
                cards=[Card("10", "♠"), Card("10", "♥"), Card("6", "♦")],
                is_human=True,
            ),
            Player("Соперник 1", cards=[Card("10", "♦"), Card("10", "♣")]),
            Player("Соперник 2", cards=[Card("9", "♦"), Card("9", "♣")]),
        ],
        deck=[],
        turn_index=3,
        phase="round_over",
    )
    resolve_round(game)
    assert game.human.chips == 0
    assert game.phase == "finished"
    assert game.pending_items == []


def test_ai_uses_syringe_on_its_own_turn() -> None:
    from tg_system.blackjack_bot.domain import finish_round

    game = Game(
        telegram_id=12345,
        round_number=1,
        players=[
            Player("Вы", cards=[Card("10", "♠"), Card("10", "♥")], is_human=True),
            Player(
                "Соперник 1", chips=3,
                cards=[Card("10", "♦"), Card("8", "♣")],
                inventory=["syringe"],
            ),
        ],
        deck=[],
        turn_index=1,
        phase="playing",
    )
    finish_round(game)
    assert game.players[1].chips == 5
    assert "syringe" not in game.players[1].inventory


def test_event_deal_marks_initial_bust_inactive(monkeypatch) -> None:
    game = start_game(12345, opponent_count=1)
    game.phase = "round_over"
    game.round_number = 3
    monkeypatch.setattr("tg_system.blackjack_bot.domain.random.choice", lambda _events: "target_17")
    deterministic_deck = [Card("2", "♠")] * 48 + [
        Card("10", "♠"), Card("9", "♥"), Card("10", "♦"), Card("9", "♣")
    ]
    monkeypatch.setattr(
        "tg_system.blackjack_bot.domain.build_deck",
        lambda: list(deterministic_deck),
    )
    next_round(game)
    assert game.event_name == "target_17"
    assert game.human.busted and not game.human.active
    assert game.players[1].busted and not game.players[1].active


def test_old_game_payload_defaults_callback_revision_to_zero() -> None:
    import json
    from dataclasses import asdict

    from tg_system.blackjack_bot.service import _decode

    payload = asdict(start_game(12345, opponent_count=1))
    payload.pop("revision")
    restored = _decode(json.dumps(payload))
    assert restored.revision == 0


def test_dice_choice_that_busts_ends_human_turn() -> None:
    game = start_game(12345, opponent_count=1)
    game.human.cards = [Card("10", "♠"), Card("10", "♥"), Card("5", "♦")]
    game.human.inventory.append("dice")
    game.deck = [Card("2", "♣"), Card("10", "♣")]
    use_item(game, "dice")
    choose_card(game, 0)
    assert game.human.busted
    assert not game.human.active
    assert game.turn_index == 1


def test_new_games_receive_distinct_session_ids():
    first = start_game(123456)
    second = start_game(123456)
    assert first.session_id
    assert second.session_id
    assert first.session_id != second.session_id
