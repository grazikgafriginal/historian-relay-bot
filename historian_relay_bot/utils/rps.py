"""Pure rock-paper-scissors rules and payout maths (no Discord, no database), so they are easy to test.

The money model has TWO separate pools, on purpose:

1. The duel pot: both players put in the same stake; the winner takes it, minus a fee.
2. The spectator pool: bets on either player form a pari-mutuel pool *among spectators only*. Backers of the winner
   get their bet back plus a share of what the backers of the loser lost.

Keeping them separate is what makes it safe. If backers were paid out of the players' stakes (e.g. "backers of the
winner share 40% of the pot"), a single 1-candy bet on the winner would collect a big slice of everyone else's money,
and betting 1 candy on *both* sides would be a guaranteed profit. Here a backer can only ever win what other backers
lost, so no candy is created: every payout plus the fee adds up to exactly what went in.

The odds also set themselves. If everyone backs the favourite, the losing-side pool is small, so backers get little
back for the risk ("less X because it's less risky"); a lone backer of the underdog gets a lot. No win-rate table is
needed (and none is used for pricing, since that invites players to lose on purpose to look weak).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Sequence

MOVES = ("rock", "paper", "scissors")
EMOJI = {"rock": "✊", "paper": "✋", "scissors": "✌️"}
_BEATS = {"rock": "scissors", "scissors": "paper", "paper": "rock"}


def resolve_round(a: str, b: str) -> int:
    """0 = tie, 1 = `a` wins the round, 2 = `b` wins it."""
    if a == b:
        return 0
    return 1 if _BEATS[a] == b else 2


@dataclass(frozen=True)
class Bet:
    user: str  # the spectator
    backing: str  # the player they bet on
    amount: int


@dataclass
class Payouts:
    payouts: dict[str, int] = field(default_factory=dict)  # everything paid back out, per user (refunded stakes included)
    fee: int = 0  # candy removed from the economy
    duel_prize: int = 0  # what the winning player got from the duel pot
    performance_bonus: int = 0  # extra the winning player got from the losing spectators' pool
    spectators_settled: bool = False  # False when there was nobody on one side, so all bets were simply refunded
    spectator_winnings: dict[str, int] = field(default_factory=dict)  # profit above their own bet, per winning backer


def spectator_return_multiple(side_pool: int, other_pool: int, fee_pct: int, performance_pct: int) -> float:
    """What a bet on a side returns per candy *if that side wins*, given the spectator pools right now.

    1.0x means "you get your bet back, nothing more" (e.g. nobody has bet on the other side yet).
    """
    if side_pool <= 0 or other_pool <= 0:
        return 1.0
    return 1 + other_pool * (100 - fee_pct - performance_pct) / 100 / side_pool


def rps_payouts(
    stake: int,
    winner: str,
    loser: str,
    bets: Sequence[Bet],
    *,
    fee_pct: int,
    performance_pct: int,
) -> Payouts:
    """Settle a finished duel. Sum of payouts + fee always equals everything that was put in."""
    out = Payouts()

    # Duel pot: winner takes both stakes minus the fee.
    duel = 2 * stake
    duel_fee = duel * fee_pct // 100
    out.duel_prize = duel - duel_fee
    out.payouts[winner] = out.duel_prize
    out.fee = duel_fee

    winning = [b for b in bets if b.backing == winner]
    losing = [b for b in bets if b.backing == loser]

    if not winning or not losing:
        # Nobody to win from, or nobody to be paid: a pari-mutuel pool needs both sides. Refund every bet, no fee.
        for b in bets:
            out.payouts[b.user] = out.payouts.get(b.user, 0) + b.amount
        return out

    out.spectators_settled = True
    lost = sum(b.amount for b in losing)
    won_side = sum(b.amount for b in winning)
    spectator_fee = lost * fee_pct // 100
    performance = lost * performance_pct // 100
    to_backers = lost - spectator_fee - performance

    paid = 0
    for b in winning:
        share = to_backers * b.amount // won_side
        paid += share
        out.payouts[b.user] = out.payouts.get(b.user, 0) + b.amount + share
        out.spectator_winnings[b.user] = out.spectator_winnings.get(b.user, 0) + share

    # Rounding dust goes to the winning player rather than vanishing.
    out.performance_bonus = performance + (to_backers - paid)
    out.payouts[winner] += out.performance_bonus
    out.fee += spectator_fee
    return out
