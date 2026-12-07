# Blackjack events and AI behavior

Events are selected randomly at the start of rounds 4, 8, 12, and every fourth round thereafter. Exactly one event is active for that round.

- **Игра до 17** — the bust limit becomes 17 for every player for this round. Aces are reduced from 11 to 1 as needed; 17 is valid and more than 17 is a bust.
- **Открытые карты** — opponents' cards are visible during the round.
- **Двойная цена** — the fixed damage for losing the round is doubled (base damage 1 becomes 2, 2 becomes 4, 3 becomes 6, and so on). The separate four-chip bust penalty remains exactly 4 chips and is not doubled.
- **Три карты** — every active player receives three cards at the start of the round instead of two.

At the next round, the event is cleared and normal rules return unless the next round is another event round.

AI opponents use items only during their own turn. They use syringes because there is no chip cap, use scissors only when removing a card can rescue a busted hand, use dice to choose the card that best approaches their stopping score without busting, and use the trickster against a human hand close to its bust limit. Their ordinary hit strategy stops at 18, or at 17 during the corresponding event.
