import random

from historian_relay_bot.utils.rps import Bet, resolve_round, rps_payouts, spectator_return_multiple

FEE, PERF = 5, 10


def test_round_rules():
    assert resolve_round("rock", "scissors") == 1 and resolve_round("scissors", "rock") == 2
    assert resolve_round("paper", "rock") == 1 and resolve_round("rock", "paper") == 2
    assert resolve_round("scissors", "paper") == 1 and resolve_round("paper", "scissors") == 2
    assert all(resolve_round(m, m) == 0 for m in ("rock", "paper", "scissors"))


def test_duel_pot_goes_to_the_winner_minus_the_fee():
    r = rps_payouts(100, "A", "B", [], fee_pct=FEE, performance_pct=PERF)
    assert r.payouts == {"A": 190} and r.fee == 10 and r.duel_prize == 190 and not r.spectators_settled


def test_backers_of_the_winner_share_what_the_losing_backers_lost():
    bets = [Bet("c", "A", 200), Bet("d", "B", 100), Bet("e", "A", 100)]  # A wins
    r = rps_payouts(100, "A", "B", bets, fee_pct=FEE, performance_pct=PERF)
    # losing pool 100 -> 5 fee, 10 to the winning player, 85 to backers split 2:1
    assert r.payouts["c"] == 200 + 56 and r.payouts["e"] == 100 + 28 and "d" not in r.payouts  # the loser's backer gets nothing
    assert r.performance_bonus == 10 + 1  # includes the 1 candy of rounding dust
    assert r.payouts["A"] == 190 + 11
    assert r.spectators_settled and r.fee == 10 + 5


def test_a_favourite_everyone_backs_pays_little_and_an_underdog_pays_a_lot():
    favourite = spectator_return_multiple(900, 100, FEE, PERF)  # 900 on the favourite, 100 on the other side
    underdog = spectator_return_multiple(100, 900, FEE, PERF)
    assert 1.0 < favourite < 1.1  # barely above getting your own bet back
    assert underdog > 8  # the longshot is rewarded for the risk
    assert spectator_return_multiple(100, 0, FEE, PERF) == 1.0  # nobody on the other side: just your bet back


def test_if_one_side_has_no_backers_every_bet_is_refunded_with_no_fee():
    for bets in ([Bet("c", "A", 50)], [Bet("d", "B", 70)], [Bet("c", "A", 50), Bet("e", "A", 5)]):
        r = rps_payouts(100, "A", "B", bets, fee_pct=FEE, performance_pct=PERF)
        assert not r.spectators_settled
        assert all(r.payouts[b.user] >= b.amount for b in bets if b.user in r.payouts)
        assert sum(r.payouts.values()) + r.fee == 200 + sum(b.amount for b in bets)  # only the duel fee was taken
        assert r.fee == 10


def test_no_candy_is_ever_created_or_lost():
    """Property: across thousands of random matches, everything paid out + the fee == everything put in."""
    rng = random.Random(7)
    for _ in range(5000):
        stake = rng.randint(1, 5000)
        winner, loser = rng.sample(["A", "B"], 2)
        bets = [Bet(f"s{i}", rng.choice(["A", "B"]), rng.randint(1, 3000)) for i in range(rng.randint(0, 12))]
        r = rps_payouts(stake, winner, loser, bets, fee_pct=rng.choice([0, 5, 10]), performance_pct=rng.choice([0, 10, 20]))
        put_in = 2 * stake + sum(b.amount for b in bets)
        assert sum(r.payouts.values()) + r.fee == put_in
        assert all(v >= 0 for v in r.payouts.values()) and r.fee >= 0
        # nobody who bet on the loser is paid anything when the pool settled
        if r.spectators_settled:
            assert not any(b.user in r.payouts for b in bets if b.backing == loser and
                           not any(x.user == b.user and x.backing == winner for x in bets))
        # a backer never ends up with less than their own stake back when their side won
        for b in bets:
            if b.backing == winner:
                assert r.payouts.get(b.user, 0) >= b.amount


def test_the_hedge_exploit_does_not_work():
    """The flaw in a 'fixed % of one pot' design: bet 1 candy on BOTH sides and always collect. Here you can't."""
    rng = random.Random(11)
    for _ in range(2000):
        stake = rng.randint(100, 5000)
        winner, loser = rng.sample(["A", "B"], 2)
        others = [Bet(f"s{i}", rng.choice(["A", "B"]), rng.randint(1, 2000)) for i in range(rng.randint(0, 6))]
        hedge = rng.randint(1, 500)
        bets = others + [Bet("hedger", "A", hedge), Bet("hedger", "B", hedge)]
        r = rps_payouts(stake, winner, loser, bets, fee_pct=FEE, performance_pct=PERF)
        assert r.payouts.get("hedger", 0) <= 2 * hedge + sum(  # at most their stake back plus a share of OTHER backers' losses
            b.amount for b in others if b.backing == loser)
        # and crucially: it never takes anything from the players' stakes (those only go to the winning player)
        assert r.duel_prize == 2 * stake - 2 * stake * FEE // 100
    # concretely: nobody else bet, so the hedger just gets their money back (minus nothing, no profit)
    r = rps_payouts(1000, "A", "B", [Bet("h", "A", 1), Bet("h", "B", 1)], fee_pct=FEE, performance_pct=PERF)
    assert r.payouts["h"] <= 2 + 0  # not the 30%-of-the-pot windfall a fixed-split design would hand out
