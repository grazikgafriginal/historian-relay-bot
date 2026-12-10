"""Rules for the two quick candy games, /dice and /wheel. Pure functions: no money, no Discord, so they are easy to test.

Dice duel: you and the bot each roll two dice, the higher total wins even money, equal totals return your stake. The two sides
are exactly symmetric, so the game is fair (expected return 100%, checked by enumerating all 1,296 outcomes in the tests).

Prize wheel: 24 equal slices, each a multiple of your bet. The mix below returns 23/24 = 95.8% on average, so the wheel is a
small candy sink and a big win (the 10x) is a real event.
"""
from __future__ import annotations

import random
from fractions import Fraction
from typing import Optional

# ------------------------------------------------------------------------------------------------ dice duel


def roll_pair(rng: Optional[random.Random] = None) -> tuple[int, int]:
    rng = rng or random.SystemRandom()
    return rng.randint(1, 6), rng.randint(1, 6)


def duel_outcome(player: tuple[int, int], dealer: tuple[int, int]) -> str:
    """'win', 'push' or 'lose' for the player, comparing the two-dice totals."""
    p, d = sum(player), sum(dealer)
    return "win" if p > d else "lose" if p < d else "push"


def duel_payout(stake: int, outcome: str) -> int:
    """Candy returned to the player from the table (the stake has already been taken)."""
    return {"win": 2 * stake, "push": stake, "lose": 0}[outcome]


# ------------------------------------------------------------------------------------------------ prize wheel

# Multiples in wheel order (the order is only for looks: it spreads the colours around). 8 x 0, 8 x 0.5, 3 x 1, 4 x 1.5, 1 x 10.
WHEEL: tuple[Fraction, ...] = tuple(Fraction(x) for x in (
    "0", "1/2", "1", "0", "1/2", "3/2", "0", "1/2", "10", "0", "1/2", "1",
    "0", "1/2", "3/2", "0", "1/2", "1", "0", "1/2", "3/2", "0", "1/2", "3/2",
))


def spin(rng: Optional[random.Random] = None) -> int:
    """The index of the slice the wheel lands on."""
    rng = rng or random.SystemRandom()
    return rng.randrange(len(WHEEL))


def wheel_payout(stake: int, index: int) -> int:
    m = WHEEL[index]
    return stake * m.numerator // m.denominator


def multiple_label(m: Fraction) -> str:
    return f"{float(m):g}x"


def wheel_expected_return() -> Fraction:
    return sum(WHEEL) / len(WHEEL)
