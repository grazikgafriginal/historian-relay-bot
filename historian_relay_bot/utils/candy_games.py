"""Rules for the prize wheel (/wheel). Pure functions: no money, no Discord, so they are easy to test.

24 equal slices, each a multiple of your bet. The mix below returns 23/24 = 95.8% on average, so the wheel is a small candy sink
and a big win (the 10x) is a real event.
"""
from __future__ import annotations

import random
from fractions import Fraction
from typing import Optional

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
