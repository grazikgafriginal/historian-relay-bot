"""Blackjack rules, with no Discord and no database so they can be tested exactly.

House rules (kept deliberately simple, and priced so the player is a small underdog; see tests/test_blackjack_rules.py):
  * a fresh, freshly shuffled 6-deck shoe for every hand, so counting cards is pointless
  * a natural blackjack (an ace and a ten-value card as the first two cards) pays 7:4
  * the dealer checks for a natural first and stands on every 17 (soft 17 included)
  * the player may Hit, Stand, or Double Down on the first two cards of a hand (one card, then stand; any total)
  * a pair (two cards of the same value, so a K and a Q count) can be split once into two hands, each with its own
    equal stake; no re-splitting. You may double down on a split hand. Split aces get one card each and then stand,
    and a 21 on a split hand is just 21, not a blackjack (so it pays 1:1)
  * no insurance, no surrender
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Optional

SUITS = ("♠", "♥", "♦", "♣")
RANKS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
DECKS = 6
DEALER_STANDS_ON = 17
# A natural pays 7:4 rather than the casino 3:2, a deliberately player-friendly table for the event. With these rules
# (6 decks, dealer stands on every 17, double after split) simulated basic strategy gives: 3:2 about -0.4% per candy
# wagered, 8:5 about 0%, 7:4 about +0.6% (+-0.27%). So a player who plays basic strategy slowly *gains* candy; casual
# players still lose a little. Because there is no cooldown, lower MAX_BET or go back to 8:5 if the economy inflates.
NATURAL_PAYOUT_NUM, NATURAL_PAYOUT_DEN = 7, 4
NATURAL_LABEL = f"{NATURAL_PAYOUT_NUM} to {NATURAL_PAYOUT_DEN}"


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


def resolve(stake: int, player: list[Card], dealer: list[Card], *, doubled: bool = False, split: bool = False) -> Result:
    """Settle a finished hand. `stake` is everything the player has in on that hand (already doubled if they doubled).
    A two-card 21 only counts as a blackjack on an unsplit hand."""
    p, _ = hand_value(player)
    d, _ = hand_value(dealer)
    player_natural = is_blackjack(player) and not doubled and not split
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


# ---------------------------------------------------------------------------------------------------------------
# A whole round: the deal, the player's hand(s), the dealer, the results. Pure game state, no money and no Discord.
# The caller takes any extra stake (double, split) *before* calling double()/split(), after asking can_double()/can_split().
# ---------------------------------------------------------------------------------------------------------------

@dataclass
class Hand:
    cards: list[Card]
    stake: int
    doubled: bool = False
    stood: bool = False        # this hand is finished: stood, doubled, reached 21, or busted
    from_split: bool = False

    @property
    def total(self) -> int:
        return hand_value(self.cards)[0]


class Round:
    """One round of blackjack for one player. Deal order: player, dealer, player, dealer (dealer's second is the hole card)."""

    def __init__(self, shoe: list[Card], stake: int):
        self.shoe = shoe
        self.opening_stake = stake  # what the player bet to start, whatever doubling or splitting added later
        p1 = shoe.pop()
        d1 = shoe.pop()
        p2 = shoe.pop()
        d2 = shoe.pop()
        self.hands: list[Hand] = [Hand([p1, p2], stake)]
        self.dealer: list[Card] = [d1, d2]
        self.active: Optional[int] = 0  # index of the hand being played; None once the player has nothing left to do
        if is_blackjack(self.hands[0].cards) or is_blackjack(self.dealer):  # the dealer peeks: a natural ends the round now
            self.hands[0].stood = True
            self.active = None

    # -- state --

    @property
    def over(self) -> bool:
        """The player has nothing left to decide (the dealer's turn, or settlement)."""
        return self.active is None

    @property
    def current(self) -> Optional[Hand]:
        return None if self.active is None else self.hands[self.active]

    @property
    def total_stake(self) -> int:
        return sum(h.stake for h in self.hands)

    def _advance(self) -> None:
        for h in self.hands:
            if h.total >= 21:
                h.stood = True
        self.active = next((i for i, h in enumerate(self.hands) if not h.stood), None)

    # -- what the player may do now --

    def can_double(self) -> bool:
        h = self.current
        return h is not None and len(h.cards) == 2 and not h.doubled

    def can_split(self) -> bool:
        h = self.current
        return (
            h is not None and len(self.hands) == 1 and len(h.cards) == 2 and not h.doubled
            and card_value(h.cards[0].rank) == card_value(h.cards[1].rank)
        )

    # -- actions (each moves on to the next hand when the current one is finished) --

    def hit(self) -> Card:
        h = self.current
        card = self.shoe.pop()
        h.cards.append(card)
        self._advance()
        return card

    def stand(self) -> None:
        self.current.stood = True
        self._advance()

    def stand_all(self) -> None:
        """Used when the player walks away: every unfinished hand stands."""
        for h in self.hands:
            h.stood = True
        self.active = None

    def double(self) -> Card:
        """Double the current hand's stake (the extra stake must already be taken), take exactly one card, and stand."""
        h = self.current
        h.stake *= 2
        h.doubled = True
        card = self.shoe.pop()
        h.cards.append(card)
        h.stood = True
        self._advance()
        return card

    def split(self) -> None:
        """Split the pair into two hands (the second stake must already be taken). Each gets one more card."""
        h = self.hands[0]
        a, b = h.cards
        first = Hand([a, self.shoe.pop()], h.stake, from_split=True)
        second = Hand([b, self.shoe.pop()], h.stake, from_split=True)
        if a.rank == "A":  # split aces: one card each, then they stand
            first.stood = second.stood = True
        self.hands = [first, second]
        self.active = 0
        self._advance()

    # -- the dealer and the verdict --

    def dealer_needed(self) -> bool:
        """Does the dealer play on? Not if every hand busted, or a natural already decided the round."""
        if is_blackjack(self.dealer) or (len(self.hands) == 1 and is_blackjack(self.hands[0].cards)):
            return False
        return any(h.total <= 21 for h in self.hands)

    def play_dealer(self) -> list[Card]:
        """Finish the round: everything unfinished stands, then the dealer draws if they need to. Returns the cards drawn."""
        self.stand_all()
        return play_dealer(self.shoe, self.dealer) if self.dealer_needed() else []

    def results(self) -> list[Result]:
        return [resolve(h.stake, h.cards, self.dealer, doubled=h.doubled, split=h.from_split) for h in self.hands]
