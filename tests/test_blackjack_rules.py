"""The blackjack rules, exactly (no Discord, no database)."""
import random
from collections import Counter

from historian_relay_bot.utils.blackjack import (
    Card,
    dealer_must_hit,
    hand_value,
    is_blackjack,
    new_shoe,
    play_dealer,
    resolve,
)


def hand(text: str) -> list[Card]:
    return [Card(t[:-1], t[-1]) for t in text.split()]


def test_hand_values_count_aces_as_11_until_that_would_bust():
    assert hand_value(hand("A♠ K♥")) == (21, True)
    assert hand_value(hand("A♠ 6♥")) == (17, True)
    assert hand_value(hand("A♠ 6♥ 10♦")) == (17, False)    # the ace had to drop to 1
    assert hand_value(hand("A♠ A♥")) == (12, True)          # one ace high, one low
    assert hand_value(hand("A♠ A♥ 9♦")) == (21, True)
    assert hand_value(hand("A♠ A♥ A♦ A♣")) == (14, True)
    assert hand_value(hand("K♠ Q♥ 5♦")) == (25, False)
    assert hand_value(hand("10♠ J♥ Q♦ K♣"))[0] == 40


def test_only_a_two_card_21_is_a_blackjack():
    assert is_blackjack(hand("A♠ K♥")) and is_blackjack(hand("10♦ A♣"))
    assert not is_blackjack(hand("7♠ 7♥ 7♦"))     # 21, but three cards
    assert not is_blackjack(hand("10♠ 9♥"))


def test_dealer_hits_to_16_and_stands_on_every_17_including_soft_17():
    assert dealer_must_hit(hand("10♠ 6♥")) and dealer_must_hit(hand("A♠ 5♥"))  # soft 16 hits
    assert not dealer_must_hit(hand("10♠ 7♥"))
    assert not dealer_must_hit(hand("A♠ 6♥"))  # soft 17 stands
    shoe = hand("2♠ 5♦ 3♣")  # dealt from the end: 3♣ first
    dealer = hand("10♠ 4♥")
    drawn = play_dealer(shoe, dealer)
    assert [str(c) for c in drawn] == ["3♣"] and hand_value(dealer)[0] == 17 and len(shoe) == 2


def test_the_shoe_is_six_full_decks():
    shoe = new_shoe(random.Random(1))
    assert len(shoe) == 312
    ranks = Counter(c.rank for c in shoe)
    assert set(ranks.values()) == {24} and len(ranks) == 13
    assert Counter(c.suit for c in shoe) == {"♠": 78, "♥": 78, "♦": 78, "♣": 78}
    assert [str(c) for c in new_shoe(random.Random(1))] == [str(c) for c in shoe]  # seeded => reproducible
    assert [str(c) for c in new_shoe(random.Random(2))] != [str(c) for c in shoe]


def test_every_outcome_and_its_exact_payout():
    def r(player, dealer, stake=100, doubled=False):
        res = resolve(stake, hand(player), hand(dealer), doubled=doubled)
        return res.outcome, res.payout, res.profit

    assert r("A♠ K♥", "10♠ 8♥") == ("blackjack", 250, 150)           # 3:2
    assert r("A♠ K♥", "9♠ 6♥ 6♦") == ("blackjack", 250, 150)         # dealer making 21 with 3 cards doesn't tie it
    assert r("A♠ K♥", "A♦ Q♣") == ("push", 100, 0)                   # both naturals
    assert r("10♠ 9♥", "A♦ Q♣") == ("lose", 0, -100)                 # dealer natural beats a plain 19
    assert r("7♠ 7♥ 7♦", "A♦ Q♣") == ("lose", 0, -100)               # ...and a three-card 21
    assert r("7♠ 7♥ 7♦", "10♦ 9♣") == ("win", 200, 100)              # a three-card 21 is just a 21
    assert r("10♠ 9♥", "10♦ 8♣") == ("win", 200, 100)
    assert r("10♠ 8♥", "10♦ 8♣") == ("push", 100, 0)
    assert r("10♠ 7♥", "10♦ 8♣") == ("lose", 0, -100)
    assert r("10♠ 9♥", "10♦ 6♣ 9♦") == ("win", 200, 100)             # dealer busts
    assert r("10♠ 6♥ 9♦", "10♦ 6♣") == ("bust", 0, -100)             # the player busts first, even if the dealer would too
    assert r("10♠ 6♥ 9♦", "10♦ 6♣ 9♦") == ("bust", 0, -100)
    # doubling: the stake passed in is already the doubled one, and a double that lands on 21 is not a natural
    assert r("5♠ 6♥ K♦", "10♦ 8♣", stake=200, doubled=True) == ("win", 400, 200)
    assert r("A♠ K♥", "10♦ 8♣", stake=200, doubled=True) == ("win", 400, 200)
    # an odd stake rounds the half candy of a natural down
    assert r("A♠ K♥", "10♦ 8♣", stake=15) == ("blackjack", 37, 22)


def test_a_player_using_sensible_strategy_is_the_underdog():
    """Cheap, seeded guard against a rule change that would make the table beatable. (A 500k-hand run of the same
    strategy measured the player at -0.83% per candy wagered, ±0.16%; this smaller run only catches gross errors.)"""
    def strategy(player, up, can_double):
        t, soft = hand_value(player)
        u = Card(up.rank, up.suit).rank
        u = 11 if u == "A" else 10 if u in ("10", "J", "Q", "K") else int(u)
        if soft:
            if t >= 19: return "S"
            if t == 18: return "D" if u in (3, 4, 5, 6) and can_double else ("S" if u in (2, 7, 8) else "H")
            return "H"
        if t >= 17: return "S"
        if t >= 13: return "S" if u <= 6 else "H"
        if t == 12: return "S" if u in (4, 5, 6) else "H"
        if t == 11 and can_double: return "D"
        if t == 10 and can_double and u <= 9: return "D"
        return "H"

    rng = random.Random(2024)
    profit = wagered = 0
    for _ in range(12_000):
        shoe = new_shoe(rng)
        p, d = [shoe.pop()], [shoe.pop()]
        p.append(shoe.pop()); d.append(shoe.pop())
        stake, doubled = 100, False
        if not is_blackjack(p) and not is_blackjack(d):
            while True:
                move = strategy(p, d[0], len(p) == 2)
                if move == "S":
                    break
                if move == "D":
                    doubled, stake = True, 200
                    p.append(shoe.pop())
                    break
                p.append(shoe.pop())
                if hand_value(p)[0] >= 21:
                    break
        if hand_value(p)[0] <= 21:
            play_dealer(shoe, d)
        res = resolve(stake, p, d, doubled=doubled)
        profit += res.profit
        wagered += stake
    assert -0.06 < profit / wagered < 0.015
