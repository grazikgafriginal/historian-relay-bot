"""Blackjack rules, with no Discord and no database so they can be tested exactly.

House rules (kept deliberately simple, and priced so the player is a small underdog; see tests/test_blackjack_rules.py):
  * a fresh, freshly shuffled 6-deck shoe for every hand, so counting cards is pointless
  * a natural blackjack (an ace and a ten-value card as the first two cards) pays 3:2
  * the dealer checks for a natural first and stands on every 17 (soft 17 included)
  * the player may Hit, Stand, or Double Down on the first two cards (one card, then stand; no limits on which totals)
  * no splitting, no insurance, no surrender
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Optional

SUITS = ("♠", "♥", "♦", "♣")
RANKS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
DECKS = 6
DEALER_STANDS_ON = 17
NATURAL_PAYOUT_NUM, NATURAL_PAYOUT_DEN = 3, 2  # 3:2


@dataclass(frozen=True)
class Card:
    rank: str
    suit: str

    def __str__(self) -> str:
        return f"{self.rank}{self.suit}"

    @property
    def is_red(self) -> bool:
        return self.suit in ("♥", "♦")


def card_value(rank: str) -> int:
    """Face value with aces as 11 (hand_value lowers them when needed)."""
    if rank == "A":
        return 11
    if rank in ("J", "Q", "K"):
        return 10
    return int(rank)


def new_shoe(rng: Optional[random.Random] = None, decks: int = DECKS) -> list[Card]:
    """A shuffled shoe. Cards are dealt with .pop(), i.e. from the end of the list."""
    rng = rng or random.SystemRandom()
    shoe = [Card(rank, suit) for _ in range(decks) for suit in SUITS for rank in RANKS]
    rng.shuffle(shoe)
    return shoe


def hand_value(cards: list[Card]) -> tuple[int, bool]:
    """(best total, is_soft). A hand is soft while an ace is still being counted as 11."""
    total = sum(card_value(c.rank) for c in cards)
    aces = sum(1 for c in cards if c.rank == "A")
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total, aces > 0


def is_blackjack(cards: list[Card]) -> bool:
    return len(cards) == 2 and hand_value(cards)[0] == 21


def dealer_must_hit(cards: list[Card]) -> bool:
    return hand_value(cards)[0] < DEALER_STANDS_ON


def play_dealer(shoe: list[Card], dealer: list[Card]) -> list[Card]:
    """Draw the dealer's cards from the shoe until they must stand. Returns just the cards drawn."""
    drawn: list[Card] = []
    while dealer_must_hit(dealer):
        card = shoe.pop()
        dealer.append(card)
        drawn.append(card)
    return drawn


@dataclass(frozen=True)
class Result:
    outcome: str   # "blackjack", "win", "push", "lose" or "bust"
    payout: int    # candy returned to the player from the table: 0 on a loss, `stake` on a push, and so on
    stake: int

    @property
    def profit(self) -> int:
        return self.payout - self.stake


def resolve(stake: int, player: list[Card], dealer: list[Card], *, doubled: bool = False) -> Result:
    """Settle a finished hand. `stake` is everything the player has in (already doubled if they doubled)."""
    p, _ = hand_value(player)
    d, _ = hand_value(dealer)
    player_natural = is_blackjack(player) and not doubled
    dealer_natural = is_blackjack(dealer)
    if p > 21:
        return Result("bust", 0, stake)
    if player_natural:
        if dealer_natural:
            return Result("push", stake, stake)
        return Result("blackjack", stake + stake * NATURAL_PAYOUT_NUM // NATURAL_PAYOUT_DEN, stake)
    if dealer_natural:
        return Result("lose", 0, stake)
    if d > 21 or p > d:
        return Result("win", 2 * stake, stake)
    if p == d:
        return Result("push", stake, stake)
    return Result("lose", 0, stake)
