"""/dice and /wheel: exact odds, atomic settlement, and the commands end to end."""
import asyncio
import itertools
import types
from fractions import Fraction

import discord
import pytest

from historian_relay_bot.cogs import candy, candy_games, candy_games_art
from historian_relay_bot.db import CANDY_STARTING_BALANCE as START
from historian_relay_bot.utils import candy_games as rules

from test_candy_qol import G, build, member, scenario


# ---------------------------------------------------------------- the odds, by exact enumeration


def test_the_dice_duel_is_exactly_fair():
    total = Fraction(0)
    outcomes = {"win": 0, "push": 0, "lose": 0}
    for a, b, c, d in itertools.product(range(1, 7), repeat=4):
        o = rules.duel_outcome((a, b), (c, d))
        outcomes[o] += 1
        total += rules.duel_payout(100, o)
    assert sum(outcomes.values()) == 1296
    assert outcomes["win"] == outcomes["lose"]                       # perfectly symmetric
    assert total / (1296 * 100) == 1                                 # expected return is exactly 100%


def test_the_wheel_returns_95_8_percent_and_pays_whole_candy():
    assert len(rules.WHEEL) == 24 and rules.wheel_expected_return() == Fraction(23, 24)
    assert sum(1 for m in rules.WHEEL if m > 1) == 5                 # five winning slices: 4 x 1.5 and the 10x
    assert max(rules.WHEEL) == 10 and min(rules.WHEEL) == 0
    for stake in (10, 11, 15, 99, 12_345):                           # every stake pays an exact whole number of candy
        for i in range(24):
            assert isinstance(rules.wheel_payout(stake, i), int)
    assert rules.wheel_payout(15, rules.WHEEL.index(Fraction(1, 2))) == 7      # an odd half rounds down
    # exact return over all slices for one stake that divides evenly
    assert sum(rules.wheel_payout(24, i) for i in range(24)) == 23 * 24


# ---------------------------------------------------------------- the money


def test_candy_play_is_atomic_and_never_spends_candy_that_isnt_there():
    async def body(db):
        await db.candy_get(G, 1)
        assert await db.candy_play(G, 1, stake=100, payout=250) == START + 150
        assert await db.candy_play(G, 1, stake=START + 150, payout=0) == 0           # exactly everything: allowed
        assert await db.candy_play(G, 1, stake=1, payout=100) is None               # broke: nothing changes, no free payout
        row = await db.candy_get(G, 1)
        assert row["candy"] == 0 and row["gambling_count"] == 2 and row["minigame_net"] == 150 - (START + 150)
        # concurrent games can't spend the same candy twice
        await db.candy_update(G, 2, candy=0)
        results = await asyncio.gather(*[db.candy_play(G, 2, stake=START, payout=0) for _ in range(5)])
        assert sorted(r is None for r in results) == [False] + [True] * 4

    scenario(body)


# ---------------------------------------------------------------- the commands


class Ctx:
    """The candy tests' fake context, but recording sends (content, kwargs) and with a mentionable author."""

    def __init__(self, base):
        self.__dict__.update(base.__dict__)
        self.author = types.SimpleNamespace(**{**base.author.__dict__, "mention": f"<@{base.author.id}>"})
        self.sent = []

        async def send(content=None, **kw):
            self.sent.append((content, kw))
        self.send = send


def games(cog_ctx, rolls=None, spin=None):
    cog, ctx, sent = cog_ctx
    bot = types.SimpleNamespace(db=cog.bot.db, cfg=cog.bot.cfg, get_cog=lambda name: cog)
    g = candy_games.CandyGamesCog(bot)
    if rolls is not None:
        it = iter(rolls)
        g.roll = lambda: next(it)
    if spin is not None:
        g.spin = lambda: spin
    c = Ctx(ctx)
    return g, c


def embed_of(c):
    return c.sent[-1][1]["embed"]


def test_dice_win_lose_push_pay_exactly_and_show_the_table():
    async def body(db):
        for (mine, theirs), delta, word in (
            (((6, 5), (1, 2)), +100, "win"), (((1, 2), (6, 6)), -100, "lose"), (((3, 3), (2, 4)), 0, "return"),
        ):
            base = build(db)
            before = int((await db.candy_get(G, 1))["candy"])
            g, c = games(base, rolls=[mine, theirs])
            await g.dice.callback(g, c, 100)
            now = int((await db.candy_get(G, 1))["candy"])
            e = embed_of(c)
            assert now - before == delta                                      # exact: no goal is reachable from here
            assert word in e.description and e.image.url == "attachment://dice.png"
            assert c.sent[-1][1]["file"].filename == "dice.png" and "Dice duel" in c.sent[-1][1]["file"].description
            assert e.footer.text.startswith("Balance: ")

    scenario(body)


def test_wheel_pays_the_slice_it_lands_on():
    async def body(db):
        for slice_value, want_profit, word in ((Fraction(10), 900, "win"), (Fraction(0), -100, "lose"),
                                               (Fraction(1, 2), -50, "lose"), (Fraction(1), 0, "back")):
            base = build(db)
            await db.candy_get(G, 1)
            await db.execute("UPDATE candy_users SET candy=3000, gambling_count=0 WHERE user_id='1'")
            await db.commit()
            g, c = games(base, spin=rules.WHEEL.index(slice_value))
            await g.wheel.callback(g, c, 100)
            row = await db.candy_get(G, 1)
            e = embed_of(c)
            assert int(row["candy"]) == 3000 + want_profit                    # exact: no goal is reachable from here
            assert word in e.description and e.image.url == "attachment://wheel.png"
            assert rules.multiple_label(slice_value) in e.description

    scenario(body)


def test_a_player_who_cannot_cover_the_bet_loses_nothing_and_is_told_how_much_is_missing():
    async def body(db):
        base = build(db)
        await db.candy_get(G, 1)
        await db.execute("UPDATE candy_users SET candy=40 WHERE user_id='1'")
        await db.commit()
        for name in ("dice", "wheel"):
            g, c = games(base, rolls=[(6, 6), (1, 1)], spin=rules.WHEEL.index(Fraction(10)))
            await getattr(g, name).callback(g, c, 100)
            text, kw = c.sent[-1]
            assert text == "You need **60** more candy to play that (100 needed, you have 40)." and kw["ephemeral"] is True
            assert int((await db.candy_get(G, 1))["candy"]) == 40            # no stake taken, no free winnings

    scenario(body)


def test_channel_rules_apply_and_nothing_is_taken_when_blocked():
    async def body(db):
        base = build(db)
        base[0].bot.cfg.CANDY_COMMAND_CHANNEL_IDS = [999]
        await db.candy_get(G, 1)
        g, c = games(base, rolls=[(6, 6), (1, 1)])
        await g.dice.callback(g, c, 100)
        assert "only works in" in c.sent[-1][0]
        assert int((await db.candy_get(G, 1))["candy"]) == START

    scenario(body)


def test_a_failing_picture_does_not_stop_the_result_or_cost_anything(monkeypatch):
    # the game is settled before anything is drawn, so even if sending fails the balance is already right
    async def body(db):
        base = build(db)
        g, c = games(base, rolls=[(6, 5), (1, 2)])
        monkeypatch.setattr(candy_games, "dice_attachment", lambda *a: (_ for _ in ()).throw(RuntimeError("no font")))
        with pytest.raises(RuntimeError):
            await g.dice.callback(g, c, 100)
        assert int((await db.candy_get(G, 1))["candy"]) >= START + 100          # paid once, regardless

    scenario(body)


# ---------------------------------------------------------------- the pictures


def test_pictures_render_for_every_state():
    for banner in ("WIN", "LOSE", "PUSH"):
        f = candy_games_art.dice_attachment((6, 6), (1, 2), banner)
        assert f.fp.read(8) == b"\x89PNG\r\n\x1a\n"
    for i in range(len(rules.WHEEL)):
        f = candy_games_art.wheel_attachment(i)
        assert f.fp.read(8) == b"\x89PNG\r\n\x1a\n" and rules.multiple_label(rules.WHEEL[i]) in f.description
