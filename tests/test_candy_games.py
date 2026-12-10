"""/wheel: exact odds, atomic settlement, and the commands end to end."""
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
        self.edits = []

        async def send(content=None, **kw):
            self.sent.append((content, kw))
            outer = self

            class Message:
                async def edit(self, **kw):
                    outer.edits.append(kw)
            return Message()
        self.send = send


def games(cog_ctx, spin=None):
    cog, ctx, sent = cog_ctx
    bot = types.SimpleNamespace(db=cog.bot.db, cfg=cog.bot.cfg, get_cog=lambda name: cog)
    g = candy_games.CandyGamesCog(bot)
    if spin is not None:
        g.spin = lambda: spin
    c = Ctx(ctx)
    return g, c


def embed_of(c):
    """The embed the player ends up looking at: the last edit if the message was edited (the wheel reveal), else the last send."""
    return c.edits[-1]["embed"] if c.edits else c.sent[-1][1]["embed"]


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(candy_games, "WHEEL_REVEAL_S", 0)


def test_wheel_pays_the_slice_it_lands_on_and_only_reveals_it_after_the_spin():
    async def body(db):
        for slice_value, want_profit, word in ((Fraction(10), 900, "win"), (Fraction(0), -100, "lose"),
                                               (Fraction(1, 2), -50, "lose"), (Fraction(1), 0, "back")):
            base = build(db)
            await db.candy_get(G, 1)
            await db.execute("UPDATE candy_users SET candy=3000, gambling_count=0 WHERE user_id='1'")
            await db.commit()
            g, c = games(base, spin=rules.WHEEL.index(slice_value))
            await g.wheel.callback(g, c, 100)
            assert int((await db.candy_get(G, 1))["candy"]) == 3000 + want_profit       # exact: no goal is reachable from here
            # first message: the spinning picture and no result, so the text can't spoil the animation...
            first = c.sent[-1][1]["embed"]
            assert "spinning" in first.description and rules.multiple_label(slice_value) not in first.description
            assert first.footer.text is None and c.sent[-1][1]["file"].filename == "wheel.gif"
            # ...then the same message is edited to show what it landed on
            e = embed_of(c)
            assert word in e.description and rules.multiple_label(slice_value) in e.description
            assert e.image.url == "attachment://wheel.gif" and e.footer.text.startswith("Balance: ")

    scenario(body)


def test_if_the_animation_cannot_be_built_the_result_is_shown_straight_away_with_a_still_picture(monkeypatch):
    async def body(db):
        monkeypatch.setattr(candy_games, "_wheel_gif", lambda i: (_ for _ in ()).throw(RuntimeError("no encoder")))
        base = build(db)
        g, c = games(base, spin=rules.WHEEL.index(Fraction(10)))
        await g.wheel.callback(g, c, 100)
        assert c.sent[-1][1]["file"].filename == "wheel.png" and "10x" in embed_of(c).description and not c.edits

    scenario(body)


def test_a_player_who_cannot_cover_the_bet_loses_nothing_and_is_told_how_much_is_missing():
    async def body(db):
        base = build(db)
        await db.candy_get(G, 1)
        await db.execute("UPDATE candy_users SET candy=40 WHERE user_id='1'")
        await db.commit()
        g, c = games(base, spin=rules.WHEEL.index(Fraction(10)))
        await g.wheel.callback(g, c, 100)
        text, kw = c.sent[-1]
        assert text == "You need **60** more candy to play that (100 needed, you have 40)." and kw["ephemeral"] is True
        assert int((await db.candy_get(G, 1))["candy"]) == 40                # no stake taken, no free winnings

    scenario(body)


def test_channel_rules_apply_and_nothing_is_taken_when_blocked():
    async def body(db):
        base = build(db)
        base[0].bot.cfg.CANDY_COMMAND_CHANNEL_IDS = [999]
        await db.candy_get(G, 1)
        g, c = games(base)
        await g.wheel.callback(g, c, 100)
        assert "only works in" in c.sent[-1][0]
        assert int((await db.candy_get(G, 1))["candy"]) == START

    scenario(body)


# ---------------------------------------------------------------- the pictures


def test_pictures_render_for_every_state():
    for i in range(len(rules.WHEEL)):
        still = candy_games_art.wheel_attachment(i, animated=False)
        assert still.fp.read(8) == b"\x89PNG\r\n\x1a\n" and rules.multiple_label(rules.WHEEL[i]) in still.description


def test_the_wheel_animation_spins_down_and_stops_exactly_on_the_result():
    from PIL import Image

    frames = candy_games_art.spin_frames()
    offsets = [o for o, _ in frames]
    assert offsets[-1] == 0 and offsets == sorted(offsets, reverse=True)               # always slowing down, ends on the slice
    jumps = [a - b for a, b in zip(offsets, offsets[1:])]
    assert jumps == sorted(jumps, reverse=True)                                        # each step smaller than the last
    delays = [d for _, d in frames[:-1]]
    assert delays == sorted(delays) and 2 <= candy_games_art.spin_duration_s() <= 4
    for index in (0, 8, 23):
        gif = candy_games_art.wheel_attachment(index)
        assert gif.filename == "wheel.gif" and rules.multiple_label(rules.WHEEL[index]) in gif.description
        data = gif.fp.read()
        assert data[:6] == b"GIF89a" and len(data) < 1_000_000                         # far below Discord's upload limit
        import io
        img = Image.open(io.BytesIO(data))
        assert img.n_frames == len(frames) and img.info.get("loop") is None            # plays once, then stays on the last frame


def test_no_game_has_a_betting_limit_below_a_quadrillion_and_huge_bets_still_settle_exactly():
    import typing

    from historian_relay_bot.cogs import blackjack, candy_rps

    for name, fn, param in (
        ("wheel", candy_games.CandyGamesCog.wheel.callback, "bet"),
        ("blackjack", blackjack.BlackjackCog.blackjack.callback, "bet"),
        ("coinflip", candy.CandyCog.coinflip.callback, "amount"),
        ("rps", candy_rps.RPSCog.rps.callback, "bet"),
    ):
        rng = typing.get_type_hints(fn)[param]
        assert rng.max == 10**15, (name, rng.max)                  # a technical ceiling, not a game rule (was 100,000 to 1e9)

    async def body(db):
        big = 10**15
        await db.candy_update(G, 1, candy=big)
        # a 10x win on the largest bet: the balance goes to ~1e16, far inside SQLite's 9.2e18
        assert await db.candy_play(G, 1, stake=big, payout=10 * big) == START + 10 * big
        assert (await db.candy_get(G, 1))["candy"] == START + 10 * big

    scenario(body)
