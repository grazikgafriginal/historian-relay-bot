"""Rules for the two quick candy games, /dice and /wheel. Pure functions: no money, no Discord, so they are easy to test.

Dice: one 12-sided die. You bet on a single number, on "over" a number or on "under" a number, and the payout is 12 divided
by how many faces win, so the game is fair: "over 6" (7 to 12) pays 2x, a single number pays 12x. The only loss is rounding
down to whole candy.

Prize wheel: 24 equal slices, each a multiple of your bet. The mix below returns 23/24 = 95.8% on average, so the wheel is a
small candy sink and a big win (the 10x) is a real event.
"""
from __future__ import annotations

import random
from fractions import Fraction
from typing import Optional

# ------------------------------------------------------------------------------------------------ dice

FACES = 12  # one 12-sided die
MAX_WAYS = 10  # a bet may cover at most this many faces; wider ones would pay almost nothing (11 of 12 faces pays 1.09x)
MODES = ("exact", "over", "under")


def roll(rng: Optional[random.Random] = None) -> int:
    rng = rng or random.SystemRandom()
    return rng.randint(1, FACES)


def winning_faces(mode: str, target: int) -> list[int]:
    """The faces that win: exactly `target`, strictly above it, or strictly below it ("over 6" is 7 to 12)."""
    if mode == "exact":
        return [target]
    if mode == "over":
        return list(range(target + 1, FACES + 1))
    if mode == "under":
        return list(range(1, target))
    raise ValueError(mode)


def bet_problem(mode: str, target: int) -> Optional[str]:
    """Why a bet can't be placed (None if it can)."""
    ways = len(winning_faces(mode, target))
    if ways == 0:
        return f"Nothing can be {mode} {target} on a 12-sided die. Pick a different number."
    if ways > MAX_WAYS:
        return f"{mode.title()} {target} covers {ways} of 12 numbers and would pay almost nothing. Pick a narrower bet."
    return None


def payout(stake: int, mode: str, target: int, face: int) -> int:
    """Candy returned to the player (the stake has already been taken). A fair bet pays 12 / (winning faces) times the stake,
    rounded down: 6 winning faces pay 2x, a single number pays 12x."""
    faces = winning_faces(mode, target)
    return stake * FACES // len(faces) if face in faces else 0


def multiplier(mode: str, target: int) -> Fraction:
    return Fraction(FACES, len(winning_faces(mode, target)))


def multiplier_text(mode: str, target: int) -> str:
    return f"{float(multiplier(mode, target)):.2f}".rstrip("0").rstrip(".") + "x"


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
