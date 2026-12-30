"""Stealing has a per-thief cooldown: only real attempts start it, and 0 turns it off."""
from historian_relay_bot.cogs import candy
from tests.test_candy_golden import set_candy
from tests.test_candy_qol import build, member, scenario, G


async def attempts(db, uid):
    return int((await db.candy_get(G, uid))["stealing_attempts"])


def test_a_second_attempt_has_to_wait(monkeypatch):
    async def body(db):
        clock = [1_800_000_000]
        monkeypatch.setattr(candy, "now_ts", lambda: clock[0])
        cog, ctx, sent = build(db)
        await set_candy(db, 2, 10_000)
        await cog.steal.callback(cog, ctx, member(2), 10)
        await cog.steal.callback(cog, ctx, member(2), 10)
        assert await attempts(db, 1) == 1
        assert "You can steal again in" in sent[-1][0].title and sent[-1][1]  # ephemeral on slash
        clock[0] += candy.STEAL_COOLDOWN_S
        await cog.steal.callback(cog, ctx, member(2), 10)
        assert await attempts(db, 1) == 2

    scenario(body)


def test_a_refused_attempt_does_not_start_the_wait():
    async def body(db):
        cog, ctx, sent = build(db)
        await set_candy(db, 2, 100)
        await cog.steal.callback(cog, ctx, member(2), 500)  # more than they have
        await cog.steal.callback(cog, ctx, member(2), 10)
        assert await attempts(db, 1) == 1

    scenario(body)


def test_zero_turns_the_cooldown_off():
    async def body(db):
        cog, ctx, sent = build(db)
        cog.bot.cfg.CANDY_STEAL_COOLDOWN_SECONDS = 0
        await set_candy(db, 2, 10_000)
        for _ in range(3):
            await cog.steal.callback(cog, ctx, member(2), 10)
        assert await attempts(db, 1) == 3

    scenario(body)
