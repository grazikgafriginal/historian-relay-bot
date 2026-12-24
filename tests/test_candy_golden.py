"""Golden Ticket (x2 income for a day, one at a time) and Mystery Crate (a candy sink with the odd big prize)."""
import asyncio
import random
import time
import types

from historian_relay_bot.cogs import candy, candy_golden
from historian_relay_bot.db import CANDY_STARTING_BALANCE as START

from test_candy_qol import G, build, scenario
from test_candy_secret import Click, state, give

DAY = 20_000


async def balance(db, uid):
    return int((await db.candy_get(G, uid))["candy"])


async def set_candy(db, uid, amount):
    await db.candy_get(G, uid)
    await db.execute("UPDATE candy_users SET candy=? WHERE guild_id=? AND user_id=?", (amount, str(G), str(uid)))
    await db.commit()


def golden_cog(db, channels=None):
    bot = types.SimpleNamespace(
        db=db, cfg=types.SimpleNamespace(CANDY_DROP_CHANNEL_IDS=list(channels or {}), GUILD_ID=G),
        get_channel=lambda cid: (channels or {}).get(cid),
    )
    return candy_golden.CandyGoldenCog(bot)


# ---------------------------------------------------------------- golden ticket


def test_a_ticket_doubles_worker_pay_only_while_it_runs():
    async def body(db):
        now = int(time.time())
        await give(db, 1, workers=10)
        await give(db, 2, workers=10)
        await set_candy(db, 1, 0)
        await set_candy(db, 2, 0)
        assert await db.candy_golden_grant(G, 1, now + 3600)
        await db.candy_pay_workers(50, now)
        assert await balance(db, 1) == 10 * 50 * 2 and await balance(db, 2) == 10 * 50
        await db.candy_pay_workers(50, now + 7200)                                      # ticket over
        assert await balance(db, 1) == 1000 + 500 and await balance(db, 2) == 1000
    scenario(body)


def test_a_player_cannot_stack_tickets_and_can_take_another_after_it_ends():
    async def body(db):
        now = int(time.time())
        assert await db.candy_golden_grant(G, 1, now + 3600) is True
        assert await db.candy_golden_grant(G, 1, now + 9999) is False
        assert int((await db.candy_get(G, 1))["golden_until"]) == now + 3600
        await db.execute("UPDATE candy_users SET golden_until=? WHERE user_id='1'", (now - 1,)); await db.commit()
        assert await db.candy_golden_grant(G, 1, now + 100) is True
    scenario(body)


def test_work_and_daily_are_doubled_by_a_ticket():
    assert candy._golden_x({"golden_until": 200}, 100) == 2
    assert candy._golden_x({"golden_until": 100}, 100) == 1
    assert candy._golden_x({"golden_until": 0}, 100) == 1


def test_the_first_press_wins_the_ticket_and_a_holder_must_leave_it_for_others():
    async def body(db):
        cog = golden_cog(db)
        view = candy_golden._TicketView(cog)
        cog._open = view
        a, b = Click(1), Click(2)
        await asyncio.gather(view.grab.callback(a), view.grab.callback(b))
        winners = [c for c in (a, b) if c.edited]
        assert len(winners) == 1 and "doubled" in winners[0].edited[0]["embed"].description
        assert cog._open is None
        assert int((await db.candy_get(G, winners[0].user.id))["golden_until"]) > time.time()
        # a player already holding one presses a new ticket: refused, ticket stays up for others
        view2 = candy_golden._TicketView(cog)
        again = Click(winners[0].user.id)
        await view2.grab.callback(again)
        assert "already have" in again.sent[0][0] and not again.edited and view2.claimed is False
        other = Click(3)
        await view2.grab.callback(other)
        assert other.edited
    scenario(body)


def test_only_one_unclaimed_ticket_at_a_time_and_the_chance_is_small():
    class Ch:
        def __init__(self): self.sent = []
        async def send(self, **kw):
            self.sent.append(kw); return types.SimpleNamespace(edit=None)

    async def body(db):
        ch = Ch()
        cog = golden_cog(db, {111: ch})
        always = types.SimpleNamespace(random=lambda: 0.0)
        assert await cog.run_check(always) is True and len(ch.sent) == 1
        assert await cog.run_check(always) is False and len(ch.sent) == 1        # one is still unclaimed
        cog._open = None
        never = types.SimpleNamespace(random=lambda: 0.99)
        assert await cog.run_check(never) is False
    scenario(body)
    assert 0 < candy_golden.golden_drop_chance() < 0.005


def test_the_balance_card_shows_a_running_ticket():
    async def body(db):
        cog, ctx, sent = build(db)
        await db.candy_get(G, 1)
        await db.candy_golden_grant(G, 1, int(time.time()) + 5000)
        await cog.candy.callback(cog, ctx, None)
        assert "Golden Ticket" in sent[-1][0].description
    scenario(body)


# ---------------------------------------------------------------- crate


def test_the_crate_table_is_a_candy_sink_and_the_odds_add_up():
    P = candy_golden
    assert sum(p.weight for p in P.CRATE_PRIZES) == P.TOTAL_WEIGHT == 1000
    ev = sum(p.weight * (p.amount if p.kind == "candy" else P.CARD_FALLBACK_CANDY if p.kind == "card" else 500)
             for p in P.CRATE_PRIZES) / P.TOTAL_WEIGHT
    assert 0.8 * P.CRATE_PRICE <= ev < P.CRATE_PRICE, ev
    rng = random.Random(1)
    n = 100_000
    seen = {}
    for _ in range(n):
        p = P.roll_prize(rng)
        seen[p.label] = seen.get(p.label, 0) + 1
    for p in P.CRATE_PRIZES:
        assert abs(seen[p.label] / n - p.weight / 1000) < 0.006, p.label


def test_buying_a_crate_charges_once_checks_funds_and_enforces_the_daily_cap():
    async def body(db):
        await set_candy(db, 1, 2500)
        kw = dict(price=1000, day=DAY, max_per_day=2)
        assert await db.candy_crate_buy(G, 1, **kw) == "ok" and await balance(db, 1) == 1500
        assert await db.candy_crate_buy(G, 1, **kw) == "ok" and await balance(db, 1) == 500
        assert await db.candy_crate_buy(G, 1, **kw) == "limit" and await balance(db, 1) == 500
        assert await db.candy_crate_buy(G, 1, price=1000, day=DAY + 1, max_per_day=2) == "funds"
        await set_candy(db, 1, 5000)
        assert await db.candy_crate_buy(G, 1, price=1000, day=DAY + 1, max_per_day=2) == "ok"      # a new day resets the count
    scenario(body)


def test_the_crate_command_pays_out_the_prize_and_explains_refusals():
    async def body(db):
        cog, ctx, sent = build(db)
        gc = candy_golden.CandyGoldenCog(types.SimpleNamespace(db=db, cfg=cog.bot.cfg, get_cog=lambda n: cog))
        ctx.author.mention = "<@1>"
        out = []

        async def send(content=None, **kw):
            out.append((content, kw))
        ctx.send = send
        await set_candy(db, 1, 100)
        await gc.crate.callback(gc, ctx)
        assert "don't have enough" in out[-1][0] and out[-1][1]["ephemeral"] is True and await balance(db, 1) == 100

        prizes = {"candy": candy_golden.CRATE_PRIZES[1], "worker": candy_golden.CRATE_PRIZES[5], "card": candy_golden.CRATE_PRIZES[6]}
        await set_candy(db, 1, 10_000)
        orig = candy_golden.roll_prize
        try:
            candy_golden.roll_prize = lambda rng=None: prizes["candy"]
            await gc.crate.callback(gc, ctx)
            assert await balance(db, 1) == 10_000 - 1000 + 700 and "700" in out[-1][1]["embed"].description
            candy_golden.roll_prize = lambda rng=None: prizes["worker"]
            await gc.crate.callback(gc, ctx)
            assert (await state(db, 1))[0] == 1
            candy_golden.roll_prize = lambda rng=None: prizes["card"]
            await gc.crate.callback(gc, ctx)
            assert (await state(db, 1))[1] == 1
            before = await balance(db, 1)
            await gc.crate.callback(gc, ctx)                                           # already holds a card: paid in candy instead
            assert (await state(db, 1))[1] == 1 and await balance(db, 1) == before - 1000 + candy_golden.CARD_FALLBACK_CANDY
        finally:
            candy_golden.roll_prize = orig
    scenario(body)
