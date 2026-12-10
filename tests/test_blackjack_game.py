"""End-to-end blackjack hands: the real cog and database, a rigged shoe, and fake Discord buttons."""
import asyncio
import tempfile
import time
import types
from pathlib import Path

import discord
import pytest

from historian_relay_bot.cogs import blackjack
from historian_relay_bot.cogs.blackjack import BlackjackCog
from historian_relay_bot.db import CANDY_STARTING_BALANCE as START
from historian_relay_bot.db import Database
from historian_relay_bot.utils.blackjack import Card

SCHEMA = str(Path(__file__).resolve().parent.parent / "schema.sql")
G = 1


def cards(text):
    return [Card(t[:-1], t[-1]) for t in text.split()]


class FakeMessage:
    def __init__(self, fail=False):
        self.edits, self.fail = [], fail

    async def edit(self, **kw):
        if self.fail:
            raise discord.HTTPException(types.SimpleNamespace(status=500, reason="boom"), "boom")
        self.edits.append(kw)

    def last(self):
        return self.edits[-1]["embed"]


class FakeResponse:
    def __init__(self):
        self.sent, self.deferred = [], False

    async def send_message(self, content=None, **kw):
        self.sent.append(content)

    async def defer(self):
        self.deferred = True


def member(uid):
    return types.SimpleNamespace(id=uid, display_name=f"P{uid}", mention=f"<@{uid}>", bot=False)


def click(user):
    return types.SimpleNamespace(user=user, guild_id=G, response=FakeResponse())


class Ctx:
    def __init__(self, author, message=None):
        self.guild = types.SimpleNamespace(id=G)
        self.author = author
        self.channel = types.SimpleNamespace(id=5, parent_id=None)
        self.msg = message or FakeMessage()
        self.sent = []

    async def send(self, content=None, **kw):
        self.sent.append((content, kw))
        return self.msg if "embed" in kw else None


@pytest.fixture(autouse=True)
def fast_timers(monkeypatch):
    monkeypatch.setattr(blackjack, "DEAL_DELAY_S", 0.001)
    monkeypatch.setattr(blackjack, "IDLE_TIMEOUT_S", 0.4)


def scenario(body):
    async def runner():
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(str(Path(tmp) / "t.db"))
            await db.connect()
            await db.init_schema(SCHEMA)
            try:
                cog = BlackjackCog(types.SimpleNamespace(db=db, get_cog=lambda name: None))
                await body(db, cog)
                await cog.cog_unload()
            finally:
                await db.close()

    asyncio.run(runner())


def rig(cog, text):
    """Deal exactly these cards, in order: player, dealer, player, dealer, then whatever each draw needs."""
    deck = cards(text)
    cog.make_shoe = lambda: list(reversed(deck))  # the game deals with .pop(), i.e. from the end


async def bal(db, uid):
    return (await db.candy_get(G, uid))["candy"]


async def deal(cog, user, shoe, bet=100, message=None):
    rig(cog, shoe)
    ctx = Ctx(user, message)
    await cog.blackjack.callback(cog, ctx, bet)
    game = next(iter(cog._games.values()), None)
    return game, ctx


def fields(embed):
    return {f.name: f.value for f in embed.fields}


def labels(view):
    return [c.label for c in view.children]


def test_standing_and_beating_the_dealer_pays_even_money():
    async def body(db, cog):
        u = member(1)
        # player 10+8=18, dealer 10+6=16 and must draw: 9 -> 25 bust
        game, ctx = await deal(cog, u, "10♠ 10♥ 8♦ 6♣ 9♠")
        assert await bal(db, 1) == START - 100                       # the stake is out while the hand is live
        first = ctx.sent[0][1]
        assert labels(first["view"]) == ["Hit", "Stand", "Double Down (+100)"]
        assert fields(first["embed"])["Dealer"] == "`10♥` `??`"      # the hole card is hidden
        assert first["embed"].image.url == "attachment://blackjack.png" and first["file"].filename == "blackjack.png"

        await game.on_stand(click(u))
        assert await bal(db, 1) == START + 100
        final = ctx.msg.last()
        assert "Dealer busts, you win" in fields(final)["Result"] and "You win **100**" in fields(final)["Result"]
        assert final.colour == discord.Colour.green()
        assert ctx.msg.edits[-1]["view"] is None                     # no buttons left on a finished hand
        assert "Balance: 1,100" in final.footer.text
        assert cog._busy == set() and cog._games == {}
        row = await db.candy_get(G, 1)
        assert (row["blackjack_hands"], row["blackjack_wins"], row["blackjack_net"]) == (1, 1, 100)

    scenario(body)


def test_the_dealer_draws_one_card_at_a_time_and_the_hole_card_is_revealed_first():
    async def body(db, cog):
        u = member(1)
        # dealer 10+2=12 draws 3 (15), then 5 (20)
        game, ctx = await deal(cog, u, "10♠ 10♥ 8♦ 2♣ 3♠ 5♦")
        await game.on_stand(click(u))
        dealer_views = [fields(e["embed"])["Dealer"] for e in ctx.msg.edits]
        assert dealer_views[0] == "`10♥` `2♣` · **12**"
        assert dealer_views[1] == "`10♥` `2♣` `3♠` · **15**"
        assert dealer_views[2].endswith("**20**")
        assert "Dealer has **20**" in fields(ctx.msg.last())["Result"]
        assert await bal(db, 1) == START - 100

    scenario(body)


def test_hitting_to_a_bust_loses_immediately_and_the_dealer_does_not_draw():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "10♠ 9♥ 6♦ 7♣ K♠")
        await game.on_hit(click(u))
        assert await bal(db, 1) == START - 100
        final = ctx.msg.last()
        assert "Bust" in fields(final)["Result"] and final.colour == discord.Colour.red()
        assert fields(final)["Dealer"] == "`9♥` `7♣` · **16**"        # no draw: the player was already out
        assert game.done and cog._busy == set()

    scenario(body)


def test_a_hit_that_does_not_bust_keeps_the_hand_going_without_the_double_button():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "5♠ 10♥ 4♦ 7♣ 2♠ 9♦")   # player 9, hits a 2 -> 11
        await game.on_hit(click(u))
        edit = ctx.msg.edits[-1]
        assert labels(edit["view"]) == ["Hit", "Stand"]          # doubling is a first-move option only
        assert "`5♠` `4♦` `2♠`" in fields(edit["embed"])["You"]
        assert not game.done and await bal(db, 1) == START - 100
        late = click(u)
        await game.on_double(late)                                 # even a stale Double button is refused
        assert "first move" in late.response.sent[0] and await bal(db, 1) == START - 100

    scenario(body)


def test_reaching_21_stands_automatically():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "5♠ 10♥ 6♦ 8♣ K♠")   # 11 hits a K -> 21; dealer 18 stands
        await game.on_hit(click(u))
        assert game.done and await bal(db, 1) == START + 100

    scenario(body)


def test_a_natural_blackjack_pays_three_to_two_immediately():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "A♠ 9♥ K♦ 7♣")
        assert ctx.sent[0][1]["view"] is None                       # no buttons: nothing left to decide
        assert await bal(db, 1) == START + 150
        final = ctx.msg.last()
        assert "Blackjack" in fields(final)["Result"] and final.colour == discord.Colour.gold()
        row = await db.candy_get(G, 1)
        assert (row["blackjack_naturals"], row["blackjack_net"]) == (1, 150)
        assert cog._busy == set()

    scenario(body)


def test_dealer_blackjack_ends_the_hand_at_once_and_a_double_natural_is_a_push():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "10♠ A♥ 9♦ K♣")             # dealer natural beats the player's 19
        assert await bal(db, 1) == START - 100
        assert "lose" in fields(ctx.msg.last())["Result"] and ctx.sent[0][1]["view"] is None

        game, ctx = await deal(cog, u, "A♠ A♥ K♦ Q♣")              # both naturals
        assert await bal(db, 1) == START - 100                      # stake returned: net unchanged by this hand
        assert "Push" in fields(ctx.msg.last())["Result"] and "Both have blackjack" in fields(ctx.msg.last())["Result"]

    scenario(body)


def test_double_down_takes_one_card_pays_double_and_stands():
    async def body(db, cog):
        u = member(1)
        # player 5+6=11, doubles into a 10 -> 21; dealer 10+8=18 stands
        game, ctx = await deal(cog, u, "5♠ 10♥ 6♦ 8♣ 10♠")
        assert await bal(db, 1) == START - 100
        await game.on_double(click(u))
        assert await bal(db, 1) == START + 200                      # staked 200, got 400 back
        final = ctx.msg.last()
        assert "doubled" in final.description and "`5♠` `6♦` `10♠`" in fields(final)["You"]
        assert (await db.candy_get(G, 1))["blackjack_net"] == 200

        game, ctx = await deal(cog, u, "5♠ 10♥ 6♦ 8♣ 2♠")         # a double that goes wrong costs both stakes
        await game.on_double(click(u))
        assert await bal(db, 1) == START + 200 - 200

    scenario(body)


def test_double_down_without_the_funds_is_refused_and_the_hand_continues():
    async def body(db, cog):
        u = member(1)
        await db.candy_update(G, 1, candy=-(START - 150))          # 150 candy: enough for a 100 bet, not for doubling
        game, ctx = await deal(cog, u, "5♠ 10♥ 6♦ 8♣ 10♠")
        ix = click(u)
        await game.on_double(ix)
        assert "100 more" in ix.response.sent[0]
        assert not game.done and game.stake == 100 and await bal(db, 1) == 50
        await game.on_stand(click(u))                               # the hand can still be played normally
        assert game.done

    scenario(body)


def test_only_the_player_can_press_the_buttons():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "10♠ 10♥ 8♦ 6♣ 9♠")
        view = blackjack._GameView(game)
        stranger = click(member(2))
        assert await view.interaction_check(stranger) is False
        assert "isn't your hand" in stranger.response.sent[0]
        assert await view.interaction_check(click(u)) is True

    scenario(body)


def test_a_player_who_walks_away_stands_automatically_after_the_idle_timeout():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "10♠ 10♥ 9♦ 8♣")          # 19 vs 18
        await asyncio.sleep(0.9)
        assert game.done and await bal(db, 1) == START + 100
        assert "Out of time" in ctx.msg.last().footer.text
        assert cog._busy == set()

    scenario(body)


def test_activity_resets_the_idle_timer(monkeypatch):
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "2♠ 10♥ 3♦ 7♣ 2♦ 2♥ 2♣")  # 5, hits keep it going
        for _ in range(3):
            await asyncio.sleep(0.25)
            await game.on_hit(click(u))
        assert not game.done                                         # 0.75s passed, but each press restarted the clock
        await asyncio.sleep(0.6)
        assert game.done

    scenario(body)


def test_only_one_hand_at_a_time_and_you_need_the_stake():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "10♠ 10♥ 8♦ 6♣ 9♠")
        again = Ctx(u)
        await cog.blackjack.callback(cog, again, 100)
        assert "already playing" in again.sent[0][0] and await bal(db, 1) == START - 100   # nothing extra taken
        await game.on_stand(click(u))

        broke = Ctx(member(2))
        await cog.blackjack.callback(cog, broke, START + 1)
        assert "need" in broke.sent[0][0] and await bal(db, 2) == START and cog._busy == set()

    scenario(body)


def test_two_simultaneous_stands_pay_once():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "10♠ 10♥ 8♦ 6♣ 9♠")
        a, b = click(u), click(u)
        await asyncio.gather(game.on_stand(a), game.on_stand(b))
        assert await bal(db, 1) == START + 100
        assert [r.response.sent for r in (a, b)].count([]) == 1       # the second press was told the hand is over

    scenario(body)


def test_a_restart_refunds_hands_in_progress():
    async def body(db, cog):
        game, _ = await deal(cog, member(1), "10♠ 10♥ 8♦ 6♣ 9♠", bet=300)
        assert await bal(db, 1) == START - 300
        await cog.cog_unload()                                        # a clean shutdown
        assert await bal(db, 1) == START and cog._games == {} and cog._busy == set()

        await db.candy_bj_start(G, 2, "stranded", 500)               # a crash left this behind
        await BlackjackCog(types.SimpleNamespace(db=db)).cog_load()
        assert await bal(db, 2) == START

    scenario(body)


def test_a_late_press_after_a_refund_pays_nothing():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "10♠ 10♥ 9♦ 8♣")
        await cog.cog_unload()
        await game.on_stand(click(u))
        assert await bal(db, 1) == START                             # refunded once, never paid on top
        assert "cancelled" in ctx.msg.last().footer.text

    scenario(body)


def test_a_failing_drawing_or_message_edit_never_costs_the_player_a_payout(monkeypatch):
    async def body(db, cog):
        monkeypatch.setattr(blackjack, "table_attachment", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no font")))
        u = member(1)
        game, ctx = await deal(cog, u, "10♠ 10♥ 9♦ 8♣")               # no picture can be drawn: text-only fallback
        assert "file" not in ctx.sent[0][1] and ctx.sent[0][1]["embed"].image.url is None
        await game.on_stand(click(u))
        assert await bal(db, 1) == START + 100 and "`9♦`" in fields(ctx.msg.last())["You"]

    scenario(body)

    async def broken_edits(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "10♠ 10♥ 9♦ 8♣", message=FakeMessage(fail=True))
        await game.on_stand(click(u))                                 # every edit raises, the hand still pays
        assert await bal(db, 1) == START + 100 and cog._busy == set()

    scenario(broken_edits)


def test_candy_is_conserved_over_many_random_hands():
    """Whatever happens, the player's balance moves by exactly the sum of the recorded profits."""
    import random

    async def body(db, cog):
        u = member(1)
        rng = random.Random(7)
        cog.make_shoe = lambda: __import__("historian_relay_bot.utils.blackjack", fromlist=["x"]).new_shoe(rng)
        await db.candy_update(G, 1, candy=10_000_000)
        before = await bal(db, 1)
        for _ in range(40):
            ctx = Ctx(u)
            await cog.blackjack.callback(cog, ctx, 100)
            game = next(iter(cog._games.values()), None)
            while game is not None and not game.done:
                move = rng.choice(["hit", "stand", "double"])
                ix = click(u)
                await {"hit": game.on_hit, "stand": game.on_stand, "double": game.on_double}[move](ix)
        row = await db.candy_get(G, 1)
        assert row["blackjack_hands"] == 40
        assert await bal(db, 1) - before == row["blackjack_net"]
        assert await db.fetchall("SELECT * FROM candy_blackjack_hands") == [] and cog._busy == set()

    scenario(body)
