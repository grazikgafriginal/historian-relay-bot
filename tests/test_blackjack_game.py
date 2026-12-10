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
    response = FakeResponse()

    async def followup_send(content=None, **kw):          # replies sent after the click was acknowledged
        response.sent.append(content)

    return types.SimpleNamespace(user=user, guild_id=G, response=response, followup=types.SimpleNamespace(send=followup_send))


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
    game = next((g for g in cog._games.values() if g.user.id == user.id), None)
    return game, ctx


def fields(embed):
    return {f.name: f.value for f in embed.fields}


def alt(shown):
    """What the table picture shows, as its alt text: the cards are no longer repeated as text fields in the embed."""
    file = shown["file"] if "file" in shown else shown["attachments"][0]
    return file.description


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
        assert "showing 10♥" in alt(first) and "6♣" not in alt(first)   # the hole card is hidden
        assert first["embed"].fields == []                            # and the cards are not repeated as text
        assert first["embed"].image.url == "attachment://blackjack.png" and first["file"].filename == "blackjack.png"

        await game.on_stand(click(u))
        assert await bal(db, 1) == START + 100
        final = ctx.msg.last()
        assert "Dealer busts, you win" in fields(final)["Result"] and "You win **100**" in fields(final)["Result"]
        assert final.colour == discord.Colour.green()
        assert ctx.msg.edits[-1]["view"] is None                     # no buttons left on a finished hand
        assert "Balance: 1,100" in final.footer.text and final.footer.text.endswith("again: /bj 100")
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
        dealer_views = [alt(e) for e in ctx.msg.edits]
        assert dealer_views[0].endswith("dealer has 10♥ 2♣.")
        assert dealer_views[1].endswith("dealer has 10♥ 2♣ 3♠.")
        assert dealer_views[2].endswith("dealer has 10♥ 2♣ 3♠ 5♦.")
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
        assert alt(ctx.msg.edits[-1]).endswith("dealer has 9♥ 7♣.")        # no draw: the player was already out
        assert game.done and cog._busy == set()

    scenario(body)


def test_a_hit_that_does_not_bust_keeps_the_hand_going_without_the_double_button():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "5♠ 10♥ 4♦ 7♣ 2♠ 9♦")   # player 9, hits a 2 -> 11
        await game.on_hit(click(u))
        edit = ctx.msg.edits[-1]
        assert labels(edit["view"]) == ["Hit", "Stand"]          # doubling is a first-move option only
        assert "your hand 5♠ 4♦ 2♠ (total 11)" in alt(edit)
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


def test_a_natural_blackjack_pays_eight_to_five_immediately():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "A♠ 9♥ K♦ 7♣")
        assert ctx.sent[0][1]["view"] is None                       # no buttons: nothing left to decide
        assert await bal(db, 1) == START + 160                         # 8:5 on a 100 bet
        final = ctx.msg.last()
        assert "Blackjack" in fields(final)["Result"] and final.colour == discord.Colour.gold()
        row = await db.candy_get(G, 1)
        assert (row["blackjack_naturals"], row["blackjack_net"]) == (1, 160)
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
        assert "doubled" in final.description and "your hand 5♠ 6♦ 10♠ (total 21)" in alt(ctx.msg.edits[-1])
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
        assert ix.response.sent[0] == "You need **50** more candy to double down (100 needed, you have 50)."
        assert not game.done and game.round.total_stake == 100 and await bal(db, 1) == 50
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
        splits = 0
        for _ in range(40):
            ctx = Ctx(u)
            await cog.blackjack.callback(cog, ctx, 100)
            game = next(iter(cog._games.values()), None)
            while game is not None and not game.done:
                move = "split" if game.round.can_split() and rng.random() < 0.6 else rng.choice(["hit", "stand", "double"])
                splits += move == "split"
                ix = click(u)
                await {"hit": game.on_hit, "stand": game.on_stand, "double": game.on_double, "split": game.on_split}[move](ix)
        row = await db.candy_get(G, 1)
        assert row["blackjack_hands"] == 40
        assert await bal(db, 1) - before == row["blackjack_net"]
        assert await db.fetchall("SELECT * FROM candy_blackjack_hands") == [] and cog._busy == set()

    scenario(body)


# ---------------------------------------------------------------- splitting


def test_splitting_a_pair_plays_two_hands_and_pays_each_one_separately():
    async def body(db, cog):
        u = member(1)
        # 8+8 vs dealer 10+7=17. Split: hand 1 gets 3 (=11), hand 2 gets K (=18). Hand 1 doubles into a 10 -> 21.
        game, ctx = await deal(cog, u, "8♠ 10♥ 8♦ 7♣ 3♥ K♣ 10♣")
        assert labels(ctx.sent[0][1]["view"]) == ["Hit", "Stand", "Double Down (+100)", "Split (+100)"]
        assert await bal(db, 1) == START - 100

        await game.on_split(click(u))
        assert await bal(db, 1) == START - 200                          # the second stake was taken
        live = ctx.msg.edits[-1]
        assert "hand 1: 8♠ 3♥ (total 11); hand 2: 8♦ K♣ (total 18)" in alt(live)
        assert "200" in live["embed"].description and "2 hands" in live["embed"].description
        assert labels(live["view"]) == ["Hit", "Stand", "Double Down (+100)"]   # no second split
        assert game.round.active == 0 and not game.done

        await game.on_double(click(u))                                  # hand 1: stake 200, draws a 10 -> 21
        assert await bal(db, 1) == START - 300
        assert game.round.active == 1 and "hand 2: 8♦ K♣ (total 18)" in alt(ctx.msg.edits[-1])   # on to hand 2
        await game.on_stand(click(u))

        final = ctx.msg.last()
        result = fields(final)["Result"]
        assert "Hand 1: Won **200**" in result and "Hand 2: Won **100**" in result and "Net +300" in result
        assert final.colour == discord.Colour.green()
        assert await bal(db, 1) == START + 300                          # 600 back on 300 staked
        row = await db.candy_get(G, 1)
        assert (row["blackjack_hands"], row["blackjack_wins"], row["blackjack_naturals"], row["blackjack_net"]) == (1, 1, 0, 300)
        assert cog._busy == set() and cog._games == {}
        assert ctx.msg.edits[-1]["view"] is None

    scenario(body)


def test_a_split_with_one_win_and_one_loss_nets_to_zero():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "9♠ 10♥ 9♦ 7♣ 9♥ 8♣")           # 9+9 vs 17; hands 18 and 17
        await game.on_split(click(u))
        await game.on_stand(click(u))                                    # 18 beats 17
        await game.on_stand(click(u))                                    # 17 pushes 17
        result = fields(ctx.msg.last())["Result"]
        assert "Hand 1: Won" in result and "Hand 2: Push" in result and "Net +100" in result
        assert await bal(db, 1) == START + 100

    scenario(body)


def test_an_even_split_says_so_and_is_grey():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "9♠ 10♥ 9♦ 7♣ 9♥ 6♣")           # hands 18 and 15 vs a 17
        await game.on_split(click(u))
        await game.on_stand(click(u))
        await game.on_stand(click(u))
        final = ctx.msg.last()
        assert "Even" in fields(final)["Result"] and final.colour == discord.Colour.light_grey()
        assert await bal(db, 1) == START

    scenario(body)


def test_split_aces_get_one_card_each_and_a_21_pays_even_money_not_the_natural_bonus():
    async def body(db, cog):
        u = member(1)
        # A+A vs 10+7: the aces get a K (21) and a 5 (16) and both stand on their own
        game, ctx = await deal(cog, u, "A♠ 10♥ A♦ 7♣ K♠ 5♣")
        await game.on_split(click(u))
        assert game.done and cog._busy == set()                         # no decisions left, the dealer played at once
        result = fields(ctx.msg.last())["Result"]
        assert "Hand 1: Won **100**" in result and "Hand 2: Dealer" in result and "Even" in result
        assert await bal(db, 1) == START
        row = await db.candy_get(G, 1)
        assert row["blackjack_naturals"] == 0 and row["blackjack_hands"] == 1

    scenario(body)


def test_both_split_hands_busting_ends_the_round_without_the_dealer_drawing():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "8♠ 10♥ 8♦ 6♣ 6♥ 6♦ K♠ K♦ 9♣")   # hands 8+6=14, 8+6=14, each hits a K
        await game.on_split(click(u))
        await game.on_hit(click(u))
        await game.on_hit(click(u))
        final = ctx.msg.last()
        assert "Hand 1: Bust" in fields(final)["Result"] and "Hand 2: Bust" in fields(final)["Result"]
        assert alt(ctx.msg.edits[-1]).endswith("dealer has 10♥ 6♣.")          # it never drew
        assert await bal(db, 1) == START - 200 and final.colour == discord.Colour.red()

    scenario(body)


def test_split_needs_the_second_stake_and_a_pair_and_only_works_once():
    async def body(db, cog):
        u = member(1)
        await db.candy_update(G, 1, candy=-(START - 150))               # 150 candy: a 100 bet, but no money to split
        game, ctx = await deal(cog, u, "8♠ 10♥ 8♦ 7♣ 3♥ K♣")
        ix = click(u)
        await game.on_split(ix)
        assert ix.response.sent[0] == "You need **50** more candy to split (100 needed, you have 50)."
        assert len(game.round.hands) == 1 and await bal(db, 1) == 50 and not game.done   # nothing changed

        game2, ctx2 = await deal(cog, member(2), "10♠ 9♥ 9♦ 7♣ 2♠")  # not a pair
        ix = click(member(2))
        await game2.on_split(ix)
        assert "only split a pair" in ix.response.sent[0] and len(game2.round.hands) == 1 and await bal(db, 2) == START - 100

        game3, ctx3 = await deal(cog, member(3), "8♠ 10♥ 8♦ 7♣ 3♥ K♣ 2♠")
        await game3.on_split(click(member(3)))
        ix = click(member(3))
        await game3.on_split(ix)                                          # a stale Split button after splitting
        assert "only once" in ix.response.sent[0] and await bal(db, 3) == START - 200

    scenario(body)


def test_doubling_the_second_split_hand_needs_its_own_funds():
    async def body(db, cog):
        u = member(1)
        await db.candy_update(G, 1, candy=-(START - 250))               # 250: bet 100, split 100, leaves 50
        game, ctx = await deal(cog, u, "8♠ 10♥ 8♦ 7♣ 3♥ 3♣ 9♠ 9♦")
        await game.on_split(click(u))
        ix = click(u)
        await game.on_double(ix)                                          # hand 1 would need another 100
        assert ix.response.sent[0] == "You need **50** more candy to double down (100 needed, you have 50)." and game.round.hands[0].stake == 100 and await bal(db, 1) == 50

    scenario(body)


def test_walking_away_mid_split_stands_every_hand_and_still_settles():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "9♠ 10♥ 9♦ 7♣ 9♥ 8♣")           # hands 18 and 17 vs 17
        await game.on_split(click(u))
        await asyncio.sleep(0.9)                                         # nobody presses anything
        assert game.done and await bal(db, 1) == START + 100
        assert "Out of time" in ctx.msg.last().footer.text and cog._busy == set()

    scenario(body)


def test_a_restart_in_the_middle_of_a_split_returns_both_stakes():
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "9♠ 10♥ 9♦ 7♣ 9♥ 8♣", bet=250)
        await game.on_split(click(u))
        assert await bal(db, 1) == START - 500
        await cog.cog_unload()
        assert await bal(db, 1) == START
        await game.on_stand(click(u))                                    # a late press pays nothing
        assert await bal(db, 1) == START

    scenario(body)


def test_a_click_is_acknowledged_at_once_even_while_the_table_is_busy():
    """Discord gives 3 seconds to answer a click. One that waited behind the dealer's animation used to miss that and showed
    'The application did not respond', so every handler must acknowledge before it waits for the table lock."""
    async def body(db, cog):
        u = member(1)
        game, ctx = await deal(cog, u, "10♠ 6♥ 5♦ 7♣ 9♠ 4♠")
        for handler in (game.on_hit, game.on_stand, game.on_double):
            game_ix = click(u)
            await game.lock.acquire()                              # the table is busy (e.g. mid-animation)
            task = asyncio.create_task(handler(game_ix))
            await asyncio.sleep(0.05)
            assert game_ix.response.deferred is True and not task.done()   # answered already, still waiting its turn
            game.lock.release()
            await task
            if game.done:
                break

    scenario(body)
