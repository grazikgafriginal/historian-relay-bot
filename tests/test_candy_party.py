"""The Candy Pinata (everyone who swings gets a share) and the Candy Jar (fill it together for a Sugar Rush)."""
import asyncio
import time
import types

from historian_relay_bot.cogs import candy, candy_party
from historian_relay_bot.db import CANDY_STARTING_BALANCE as START

from test_candy_qol import G, build, scenario
from test_candy_secret import Click
from test_candy_golden import balance, set_candy

NOW = 1_800_000_000


class Swing(Click):
    """A button press that also supports the defer-then-edit path used when the pinata bursts."""

    def __init__(self, uid):
        super().__init__(uid)
        outer = self

        async def defer(**kw):
            pass

        async def edit_original_response(**kw):
            outer.edited.append(kw)

        self.response.defer = defer
        self.edit_original_response = edit_original_response


def party_cog(db, channels=None, goal=10_000, candy_cog=None):
    cfg = types.SimpleNamespace(
        CANDY_DROP_CHANNEL_IDS=list(channels or {}), CANDY_JAR_GOAL=goal,
        CANDY_COMMAND_CHANNEL_IDS=[], CANDY_WORK_CHANNEL_IDS=[],
    )
    bot = types.SimpleNamespace(db=db, cfg=cfg, get_channel=lambda cid: (channels or {}).get(cid), get_cog=lambda n: candy_cog)
    return candy_party.CandyPartyCog(bot)


# ---------------------------------------------------------------- pinata


def test_the_pinata_pays_everyone_who_hit_it_and_the_final_hit_gets_a_bonus():
    async def body(db):
        cog = party_cog(db)
        clock = [0.0]
        view = candy_party._PinataView(cog, clock=lambda: clock[0])
        cog._open = view
        last = None
        for i in range(candy_party.PINATA_HP):
            clock[0] += candy_party.PINATA_SWING_COOLDOWN_S
            last = Swing(1 + i % 3)
            await view.swing.callback(last)
        share = candy_party.pinata_share(3)
        final = last.user.id
        for uid in (1, 2, 3):
            assert await balance(db, uid) == START + share + (candy_party.PINATA_FINAL_BONUS if uid == final else 0)
        assert int((await db.candy_get(G, 1))["pinata_hits"]) == candy_party.PINATA_HP // 3
        assert view.burst and cog._open is None and "burst" in last.edited[-1]["embed"].title
        late = Swing(4)
        await view.swing.callback(late)
        assert "already burst" in late.sent[0][0] and await db.candy_get(G, 4, create=False) is None
    scenario(body)


def test_a_player_must_wait_between_swings():
    async def body(db):
        clock = [0.0]
        view = candy_party._PinataView(party_cog(db), clock=lambda: clock[0])
        await view.swing.callback(Swing(1))
        again = Swing(1)
        await view.swing.callback(again)
        assert "swing again" in again.sent[0][0] and view.hp == candy_party.PINATA_HP - 1
        other = Swing(2)
        await view.swing.callback(other)
        assert other.edited and view.hp == candy_party.PINATA_HP - 2
    scenario(body)


def test_an_abandoned_pinata_pays_those_who_swung_and_nothing_if_nobody_did():
    async def body(db):
        cog = party_cog(db)
        view = candy_party._PinataView(cog)
        await view.swing.callback(Swing(1))
        await view.on_timeout()
        assert await balance(db, 1) == START + candy_party.pinata_share(1)
        await view.on_timeout()                                                  # never pays twice
        assert await balance(db, 1) == START + candy_party.pinata_share(1)
        empty = candy_party._PinataView(cog)
        cog._open = empty
        await empty.on_timeout()
        assert cog._open is None and empty.burst
    scenario(body)


def test_only_one_pinata_at_a_time():
    class Ch:
        def __init__(self): self.sent = []
        async def send(self, **kw):
            self.sent.append(kw); return types.SimpleNamespace(edit=None)

    async def body(db):
        ch = Ch()
        cog = party_cog(db, {111: ch})
        always = types.SimpleNamespace(random=lambda: 0.0)
        assert await cog.run_check(always) is True
        assert await cog.run_check(always) is False and len(ch.sent) == 1
    scenario(body)
    assert 0 < candy_party.pinata_chance() < 0.05
    assert candy_party.pinata_share(1) > candy_party.pinata_share(10) > candy_party.PINATA_PER_PLAYER


# ---------------------------------------------------------------- jar


def test_the_jar_takes_candy_and_starts_a_rush_when_full():
    async def body(db):
        kw = dict(goal=1000, rush_seconds=3600, now=NOW)
        await set_candy(db, 1, 700)
        await set_candy(db, 2, 5000)
        assert await db.candy_jar_donate(G, 1, 600, **kw) == ("added", 600, 600, 0)
        assert await db.candy_jar_donate(G, 1, 200, **kw) == ("funds", 0, 600, 0) and await balance(db, 1) == 100
        # only what the jar still needs is taken
        assert await db.candy_jar_donate(G, 2, 5000, **kw) == ("filled", 400, 0, NOW + 3600)
        assert await balance(db, 2) == 4600 and await db.candy_jar_get(G) == (0, NOW + 3600, 1)
        # filling it again during a rush makes the rush longer
        assert await db.candy_jar_donate(G, 2, 1000, **kw) == ("filled", 1000, 0, NOW + 7200)
        assert int((await db.candy_get(G, 2))["jar_given"]) == 1400
    scenario(body)


def test_work_pays_double_during_a_sugar_rush_and_the_balance_card_says_so():
    async def body(db):
        cog, ctx, sent = build(db)
        assert await cog._rush_x(G, int(time.time())) == 1
        await set_candy(db, 2, 5000)
        await db.candy_jar_donate(G, 2, 100, goal=100, rush_seconds=3600, now=int(time.time()))
        assert await cog._rush_x(G, int(time.time())) == 2
        await cog.work.callback(cog, ctx)
        assert "Sugar Rush" in sent[-1][0].title
        await cog.candy.callback(cog, ctx, None)
        assert "Sugar Rush" in sent[-1][0].description
    scenario(body)


def test_the_jar_command_shows_the_jar_and_explains_refusals():
    async def body(db):
        cog, ctx, _ = build(db)
        pc = party_cog(db, goal=1000, candy_cog=cog)
        ctx.author.mention = "<@1>"
        out = []

        async def send(content=None, **kw):
            out.append((content, kw))
        ctx.send = send
        await pc.jar.callback(pc, ctx, None)
        assert "1,000" in out[-1][1]["embed"].description
        await set_candy(db, 1, 50)
        await pc.jar.callback(pc, ctx, 500)
        assert out[-1][1]["ephemeral"] is True and await balance(db, 1) == 50
        await set_candy(db, 1, 2000)
        await pc.jar.callback(pc, ctx, 400)
        assert "400" in out[-1][1]["embed"].description and await balance(db, 1) == 1600
        await pc.jar.callback(pc, ctx, 1000)
        assert out[-1][1]["embed"].title == "SUGAR RUSH!" and await balance(db, 1) == 1000
    scenario(body)
