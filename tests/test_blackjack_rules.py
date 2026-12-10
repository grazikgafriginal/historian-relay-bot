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

    assert r("A♠ K♥", "10♠ 8♥") == ("blackjack", 275, 175)           # 7:4
    assert r("A♠ K♥", "9♠ 6♥ 6♦") == ("blackjack", 275, 175)         # dealer making 21 with 3 cards doesn't tie it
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
    assert r("A♠ K♥", "10♦ 8♣", stake=15) == ("blackjack", 41, 26)


def test_a_player_using_sensible_strategy_is_the_underdog():
    """Cheap, seeded guard against a rule change that would make the table beatable. (A 500k-hand run of the same
    strategy measured the player at -0.83% per candy wagered, ±0.16% with a 3:2 natural; with the 7:4 natural the full basic
    strategy including splits measured about +0.6% ±0.27% for the player (8:5 was -0.01%). This smaller run only catches gross errors, such as
    a rule change that makes the table clearly beatable.)"""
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


# ---------------------------------------------------------------- the round engine: splitting and doubling

from historian_relay_bot.utils.blackjack import Round  # noqa: E402


def rnd(deal: str, stake: int = 100) -> Round:
    """A round dealt from exactly these cards, in order: player, dealer, player, dealer, then draws."""
    return Round(list(reversed(hand(deal))), stake)


def test_the_deal_order_and_a_natural_ending_the_round_at_once():
    r = rnd("10♠ 9♥ 7♦ 8♣")
    assert [str(c) for c in r.hands[0].cards] == ["10♠", "7♦"] and [str(c) for c in r.dealer] == ["9♥", "8♣"]
    assert not r.over and r.current is r.hands[0]
    assert rnd("A♠ 9♥ K♦ 7♣").over               # player natural
    assert rnd("10♠ A♥ 9♦ K♣").over              # dealer natural (the dealer peeks)
    assert rnd("A♠ A♥ K♦ Q♣").over               # both


def test_only_a_pair_on_the_first_move_can_be_split_and_only_once():
    assert rnd("8♠ 9♥ 8♦ 7♣").can_split()
    assert rnd("K♠ 9♥ Q♦ 7♣").can_split()        # any two ten-value cards are a pair
    assert not rnd("10♠ 9♥ 9♦ 7♣").can_split()
    r = rnd("8♠ 9♥ 8♦ 7♣ 2♠")
    r.hit()
    assert not r.can_split()                      # after a hit it's too late
    r = rnd("8♠ 9♥ 8♦ 7♣ 3♠ 2♠ 4♦ 4♥")
    r.split()
    assert not r.can_split()                      # no re-splitting, whatever the hands look like
    assert not rnd("A♠ A♥ K♦ Q♣").can_split()     # the round is over: nothing can be done


def test_a_split_makes_two_hands_with_equal_stakes_each_dealt_one_card_and_played_in_order():
    r = rnd("8♠ 10♥ 8♦ 7♣ 3♥ 9♣ 5♠ 10♠", stake=100)
    r.split()
    assert [[str(c) for c in h.cards] for h in r.hands] == [["8♠", "3♥"], ["8♦", "9♣"]]
    assert [h.stake for h in r.hands] == [100, 100] and r.total_stake == 200
    assert all(h.from_split for h in r.hands)
    assert r.active == 0 and r.current is r.hands[0]
    r.hit()                                       # 8+3+5 = 16, still hand 1's turn
    assert r.active == 0
    r.stand()                                     # on to hand 2 (17)
    assert r.active == 1 and not r.over
    r.stand()
    assert r.over and r.current is None


def test_a_split_hand_that_busts_or_makes_21_hands_the_turn_on_automatically():
    r = rnd("8♠ 10♥ 8♦ 7♣ 3♥ 9♣ K♠ 10♠")          # hand 1: 11, hand 2: 17
    r.split()
    r.hit()                                        # 11 + K = 21 -> hand 1 stops by itself
    assert r.hands[0].stood and r.active == 1
    r = rnd("8♠ 10♥ 8♦ 7♣ 6♥ 9♣ K♠ 10♠")          # hand 1: 14 hits a K and busts
    r.split()
    r.hit()
    assert r.hands[0].total == 24 and r.active == 1


def test_split_aces_get_one_card_each_and_stand_and_a_21_there_is_not_a_blackjack():
    r = rnd("A♠ 10♥ A♦ 7♣ K♥ 5♠")
    r.split()
    assert r.over and all(h.stood for h in r.hands)
    assert [h.total for h in r.hands] == [21, 16]
    r.play_dealer()
    first, second = r.results()
    assert (first.outcome, first.payout) == ("win", 200)        # 1:1, not the natural bonus
    assert second.outcome == "lose"


def test_doubling_a_split_hand_doubles_only_that_hands_stake():
    r = rnd("8♠ 10♥ 8♦ 7♣ 3♥ 9♣ 10♠", stake=100)  # hand 1: 11
    r.split()
    assert r.can_double()
    r.double()
    assert [h.stake for h in r.hands] == [200, 100] and r.total_stake == 300
    assert r.hands[0].doubled and not r.hands[1].doubled
    assert r.hands[0].total == 21 and r.active == 1
    assert r.can_double()                          # the second hand may double too
    assert rnd("8♠ 9♥ 8♦ 7♣").can_double()
    r = rnd("5♠ 9♥ 4♦ 7♣ 2♠ 2♥")
    r.hit()
    assert not r.can_double()                      # doubling is for a hand's first two cards only


def test_the_dealer_only_plays_when_a_hand_is_still_alive():
    r = rnd("10♠ 9♥ 6♦ 6♣ K♠")                    # player busts, dealer (15) must not draw
    r.hit()
    assert r.over and r.play_dealer() == [] and len(r.dealer) == 2
    r = rnd("8♠ 10♥ 8♦ 6♣ K♠ K♦ 9♣ 5♣")           # split into 8+K=18 and 8+K=18; the dealer's 16 must draw
    r.split()
    assert [h.total for h in r.hands] == [18, 18]
    drawn = r.play_dealer()                        # dealer 16 draws once (9 -> 25 bust)
    assert [str(c) for c in drawn] == ["9♣"]
    assert [x.outcome for x in r.results()] == ["win", "win"]

    r = rnd("8♠ 10♥ 8♦ 6♣ 6♠ 6♦ K♠ K♦ 9♣")        # both split hands bust: 8+6+K = 24 each
    r.split()
    r.hit()
    r.hit()
    assert r.over and [h.total for h in r.hands] == [24, 24]
    assert r.play_dealer() == [] and [x.outcome for x in r.results()] == ["bust", "bust"]


def test_one_hand_busting_and_one_winning_nets_out_correctly():
    r = rnd("8♠ 10♥ 8♦ 7♣ 9♥ K♣ 10♠")             # hand 1: 17 hits 10 -> bust; hand 2: 18; dealer 17
    r.split()
    assert [h.total for h in r.hands] == [17, 18]
    r.hit()
    r.stand()
    r.play_dealer()
    results = r.results()
    assert [(x.outcome, x.profit) for x in results] == [("bust", -100), ("win", 100)]
    assert sum(x.profit for x in results) == 0


def test_random_play_always_conserves_stakes_and_payouts():
    """Hammer the engine with random decisions (splits and doubles included): the books must always balance."""
    rng = random.Random(99)
    splits = doubles = 0
    for _ in range(4000):
        r = Round(new_shoe(rng), 100)
        while not r.over:
            options = ["hit", "stand"] + (["double"] if r.can_double() else []) + (["split"] * 3 if r.can_split() else [])
            move = rng.choice(options)
            splits += move == "split"
            doubles += move == "double"
            getattr(r, move)()
        r.play_dealer()
        results = r.results()
        assert sum(x.stake for x in results) == r.total_stake == sum(h.stake for h in r.hands)
        assert len(r.hands) in (1, 2)
        for h, x in zip(r.hands, results):
            assert x.payout in (0, h.stake, 2 * h.stake, h.stake + h.stake * 7 // 4)
            if len(r.hands) == 2:
                assert x.outcome != "blackjack"           # never on a split hand
            assert h.stood and (h.total <= 21 or x.outcome == "bust")
    assert splits > 100 and doubles > 100                 # the property run really exercised both


def test_splitting_pairs_with_sensible_strategy_keeps_the_player_an_underdog():
    """Seeded and cheap. A 400,000-round run of the same strategy with splitting measured -0.59% per candy wagered."""
    def should_split(cards, up):
        r, u = cards[0].rank, (11 if up.rank == "A" else 10 if up.rank in ("10", "J", "Q", "K") else int(up.rank))
        return r in ("A", "8") or (r == "9" and u not in (7, 10, 11)) or (r == "7" and u <= 7) or (r == "6" and u <= 6)

    rng = random.Random(31)
    profit = wagered = 0
    for _ in range(12_000):
        r = Round(new_shoe(rng), 100)
        while not r.over:
            h = r.current
            if r.can_split() and should_split(h.cards, r.dealer[0]):
                r.split()
            elif h.total >= 17 or (h.total >= 13 and r.dealer[0].rank in "23456"):
                r.stand()
            elif r.can_double() and h.total == 11:
                r.double()
            else:
                r.hit()
        r.play_dealer()
        profit += sum(x.profit for x in r.results())
        wagered += r.total_stake
    assert -0.08 < profit / wagered < 0.02


def test_the_dealer_still_draws_for_a_surviving_split_hand_when_the_other_one_busted():
    # hand 1: 17 hits a 10 and busts; hand 2: 18. The dealer's 16 must draw, and the 5 makes 21: hand 2 loses.
    r = rnd("8♠ 10♥ 8♦ 6♣ 9♥ K♣ 10♠ 5♦")
    r.split()
    r.hit()
    r.stand()
    assert [str(c) for c in r.play_dealer()] == ["5♦"]
    assert [(x.outcome, x.profit) for x in r.results()] == [("bust", -100), ("lose", -100)]
