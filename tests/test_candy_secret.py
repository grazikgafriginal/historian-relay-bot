"""The daily card: exactly one drop a day, first press wins, and spending it takes the target's workers atomically."""
import asyncio
import types

import discord

from historian_relay_bot.cogs import candy, candy_secret
from historian_relay_bot.db import CANDY_STARTING_BALANCE as START

from test_candy_qol import G, build, member, scenario

NOW = 1_800_000_000 - (1_800_000_000 % 86400) + 13 * 3600     # 13:00 UTC on some day


async def give(db, uid, *, workers=0, cards=0, shield=0):
    await db.candy_get(G, uid)
    await db.execute("UPDATE candy_users SET worker_count=?, secret_cards=?, shield_until=? WHERE guild_id=? AND user_id=?",
                     (workers, cards, shield, str(G), str(uid)))
    await db.commit()


async def state(db, uid):
    r = await db.candy_get(G, uid)
    return int(r["worker_count"]), int(r["secret_cards"])


# ---------------------------------------------------------------- spending the card


def test_using_a_card_moves_half_the_workers_and_uses_up_the_card():
    async def body(db):
        await give(db, 1, workers=5, cards=1)
        await give(db, 2, workers=40)
        assert await db.candy_secret_use(G, 1, 2, max_workers=10**6, now=NOW) == ("ok", 20, 20)     # half of 40
        assert await state(db, 1) == (25, 0) and await state(db, 2) == (20, 0)
        assert (await db.candy_get(G, 2))["stolen_from"] == 1
        # the card is gone, so a second use does nothing
        await give(db, 3, workers=7)
        assert await db.candy_secret_use(G, 1, 3, max_workers=10**6, now=NOW) == ("no_card", 0, 0)
        assert await state(db, 3) == (7, 0)

    scenario(body)


def test_half_rounds_down_but_always_takes_at_least_one_worker():
    async def body(db):
        for workers, want in ((1, 1), (2, 1), (3, 1), (4, 2), (9, 4), (101, 50)):
            await give(db, 1, workers=0, cards=1)
            await db.execute("UPDATE candy_users SET secret_last_target=NULL WHERE user_id='1'"); await db.commit()
            await give(db, 2, workers=workers)
            status, moved, left = await db.candy_secret_use(G, 1, 2, max_workers=10**6, now=NOW)
            assert (status, moved, left) == ("ok", want, workers - want), workers

    scenario(body)


def test_nothing_is_taken_and_the_card_is_kept_when_it_cannot_work():
    async def body(db):
        await give(db, 1, workers=0, cards=1)
        await give(db, 2, workers=10, shield=NOW + 600)             # shielded
        await give(db, 3, workers=0)                                  # nothing to take
        for target, want in ((2, "shielded"), (3, "no_workers"), (99, "no_target")):
            assert (await db.candy_secret_use(G, 1, target, max_workers=10**6, now=NOW))[0] == want
        assert await state(db, 1) == (0, 1) and await state(db, 2) == (10, 0)      # card kept, workers untouched
        assert await db.candy_get(G, 99, create=False) is None                    # and a missing target is not created
        # an expired shield no longer protects
        await db.execute("UPDATE candy_users SET shield_until=? WHERE user_id='2'", (NOW - 1,))
        await db.commit()
        assert (await db.candy_secret_use(G, 1, 2, max_workers=10**6, now=NOW))[:2] == ("ok", 5)

    scenario(body)


def test_the_same_person_cannot_be_hit_twice_in_a_row_but_can_be_hit_again_after_someone_else():
    async def body(db):
        await give(db, 1, workers=0, cards=3)
        await give(db, 2, workers=40)
        await give(db, 3, workers=40)
        assert (await db.candy_secret_use(G, 1, 2, max_workers=10**6, now=NOW))[:2] == ("ok", 20)
        assert await db.candy_secret_use(G, 1, 2, max_workers=10**6, now=NOW) == ("repeat", 0, 20)   # same target again: refused
        assert await state(db, 1) == (20, 2) and await state(db, 2) == (20, 0)                       # nothing moved, card kept
        assert (await db.candy_secret_use(G, 1, 3, max_workers=10**6, now=NOW))[:2] == ("ok", 20)    # someone else is fine...
        assert (await db.candy_secret_use(G, 1, 2, max_workers=10**6, now=NOW))[:2] == ("ok", 10)    # ...and then the first again
        # the rule is per card holder: someone else may hit the same target straight away
        await give(db, 4, workers=0, cards=1)
        assert (await db.candy_secret_use(G, 4, 2, max_workers=10**6, now=NOW))[0] == "ok"

    scenario(body)


def test_the_technical_worker_ceiling_is_respected_and_nothing_is_destroyed():
    async def body(db):
        await give(db, 1, workers=95, cards=1)
        await give(db, 2, workers=30)
        assert await db.candy_secret_use(G, 1, 2, max_workers=100, now=NOW) == ("ok", 5, 25)      # half is 15 but only 5 fit
        assert await state(db, 1) == (100, 0) and await state(db, 2) == (25, 0)                   # 125 before, 125 after
        await give(db, 1, workers=100, cards=1)
        await db.execute("UPDATE candy_users SET secret_last_target=NULL WHERE user_id='1'"); await db.commit()
        assert (await db.candy_secret_use(G, 1, 2, max_workers=100, now=NOW))[0] == "full"
        assert await state(db, 1) == (100, 1)

    scenario(body)


def test_one_card_cannot_be_spent_twice_at_once():
    async def body(db):
        await give(db, 1, workers=0, cards=1)
        for uid in (2, 3, 4, 5):
            await give(db, uid, workers=10)
        results = await asyncio.gather(*[db.candy_secret_use(G, 1, uid, max_workers=10**6, now=NOW) for uid in (2, 3, 4, 5)])
        assert [r[0] for r in results].count("ok") == 1 and [r[0] for r in results].count("no_card") == 3
        assert (await state(db, 1))[0] == 5                           # only one target was robbed, of half its workers

    scenario(body)


# ---------------------------------------------------------------- the command


def secret_cog(base):
    cog, ctx, sent = base
    bot = types.SimpleNamespace(db=cog.bot.db, cfg=cog.bot.cfg, get_cog=lambda name: cog)
    out = []

    async def send(content=None, **kw):
        out.append((content, kw))
    ctx.send = send
    ctx.author.mention = f"<@{ctx.author.id}>"
    return candy_secret.CandySecretCog(bot), ctx, out


def test_the_secret_command_announces_the_theft_publicly_and_explains_every_refusal():
    async def body(db):
        sc, ctx, out = secret_cog(build(db))
        for uid in (2, 3):
            await db.candy_get(G, uid)
        m2, m3 = member(2), member(3)
        m2.mention, m3.mention = "<@2>", "<@3>"

        await sc.secret.callback(sc, ctx, m2)
        assert "don't have" in out[-1][0] and out[-1][1]["ephemeral"] is True            # no card yet
        await give(db, 1, workers=2, cards=1)
        await give(db, 2, workers=8)
        await sc.secret.callback(sc, ctx, member(1))
        assert "yourself" in out[-1][0]
        await sc.secret.callback(sc, ctx, m2)
        embed = out[-1][1]["embed"]
        assert "took **4** workers" in embed.description and "now have **6**" in embed.description and "ephemeral" not in out[-1][1]
        assert "keeps 4" in embed.description
        assert await state(db, 1) == (6, 0) and await state(db, 2) == (4, 0)
        await give(db, 1, workers=6, cards=1)                                          # another card, same target
        await sc.secret.callback(sc, ctx, m2)
        assert "twice in a row" in out[-1][0] and out[-1][1]["ephemeral"] is True
        assert await state(db, 2) == (4, 0)

    scenario(body)


def test_a_held_card_shows_on_the_balance_card():
    async def body(db):
        cog, ctx, sent = build(db)
        await give(db, 1, cards=2)
        await cog.candy.callback(cog, ctx, None)
        assert f"Holding **2** {candy.SECRET_CARD_NAME} card(s)" in sent[-1][0].description

    scenario(body)


# ---------------------------------------------------------------- the daily drop


def test_the_drop_time_is_stable_within_a_day_inside_the_window_and_varies_between_days():
    offsets = {candy_secret.drop_offset_s(d) for d in range(20000, 20060)}
    assert len(offsets) > 30                                              # not the same time every day
    assert all(10 * 3600 <= o < 22 * 3600 for o in offsets)
    assert candy_secret.drop_offset_s(20000) == candy_secret.drop_offset_s(20000)
    day = 20000
    start = day * 86400 + candy_secret.drop_offset_s(day)
    assert not candy_secret.drop_is_due(start - 1) and candy_secret.drop_is_due(start)


class FakeChannel:
    def __init__(self):
        self.sent = []

    async def send(self, **kw):
        self.sent.append(kw)
        return types.SimpleNamespace(**kw)


def drop_cog(db, channels):
    bot = types.SimpleNamespace(
        db=db, cfg=types.SimpleNamespace(CANDY_DROP_CHANNEL_IDS=list(channels), GUILD_ID=G),
        get_channel=lambda cid: channels.get(cid),
    )
    return candy_secret.CandySecretCog(bot)


def test_the_card_drops_once_a_day_even_if_checked_repeatedly_or_after_a_restart():
    async def body(db):
        ch = FakeChannel()
        cog = drop_cog(db, {111: ch})
        day = NOW // 86400
        due = day * 86400 + candy_secret.drop_offset_s(day)
        assert await cog.run_daily_check(due - 5) is False and ch.sent == []          # not yet
        assert await cog.run_daily_check(due + 5) is True and len(ch.sent) == 1        # now
        for later in (due + 600, due + 3 * 3600):
            assert await cog.run_daily_check(later) is False
        again = drop_cog(db, {111: ch})                                                # "restart": a fresh cog, same database
        assert await again.run_daily_check(due + 7200) is False and len(ch.sent) == 1
        tomorrow_due = (day + 1) * 86400 + candy_secret.drop_offset_s(day + 1)
        assert await cog.run_daily_check(tomorrow_due + 5) is True and len(ch.sent) == 2   # and again tomorrow
        e = ch.sent[0]["embed"]
        assert candy.SECRET_CARD_NAME in e.title and "workers" in e.description

    scenario(body)


def test_no_drop_without_channels_and_none_lost_when_the_channel_is_missing():
    async def body(db):
        day = NOW // 86400
        due = day * 86400 + candy_secret.drop_offset_s(day) + 5
        assert await drop_cog(db, {}).run_daily_check(due) is False
        missing = drop_cog(db, {})
        missing.bot.cfg.CANDY_DROP_CHANNEL_IDS = [555]                                  # configured, but the bot can't see it
        assert await missing.run_daily_check(due) is False
        assert not await db.candy_secret_dropped(G, day)                               # so it is tried again later, not skipped
        ch = FakeChannel()
        assert await drop_cog(db, {555: ch}).run_daily_check(due + 600) is True

    scenario(body)


class Click:
    def __init__(self, uid):
        self.user = types.SimpleNamespace(id=uid, mention=f"<@{uid}>", display_name=f"P{uid}")
        self.guild_id = G
        self.sent, self.edited = [], []
        outer = self

        class Response:
            async def send_message(self, content=None, **kw):
                outer.sent.append((content, kw))

            async def edit_message(self, **kw):
                outer.edited.append(kw)
        self.response = Response()


def test_the_first_press_takes_the_card_and_everyone_else_is_too_late():
    async def body(db):
        cog = drop_cog(db, {})
        view = candy_secret._CardClaimView(cog)
        a, b = Click(1), Click(2)
        await asyncio.gather(view.take.callback(a), view.take.callback(b))
        winners = [c for c in (a, b) if c.edited]
        losers = [c for c in (a, b) if c.sent]
        assert len(winners) == 1 and len(losers) == 1 and "Too late" in losers[0].sent[0][0]
        assert await state(db, winners[0].user.id) == (0, 1)                           # exactly one card was created
        assert await state(db, losers[0].user.id) == (0, 0)
        assert "took it" in winners[0].edited[0]["embed"].description and winners[0].edited[0]["view"] is None

    scenario(body)


def test_secretdrop_is_for_managers_and_drops_where_asked_without_using_up_the_days_drop():
    async def body(db):
        sc, ctx, out = secret_cog(build(db))
        here, there = FakeChannel(), FakeChannel()
        here.mention, there.mention = "#here", "#there"
        ctx.channel = here
        await sc.secretdrop.callback(sc, ctx)                                    # an ordinary member
        assert "Only server managers" in out[-1][0] and here.sent == []
        ctx.author.guild_permissions = types.SimpleNamespace(manage_guild=True)
        await sc.secretdrop.callback(sc, ctx)
        assert len(here.sent) == 1 and "Dropped here" in out[-1][0] and out[-1][1]["ephemeral"] is True
        await sc.secretdrop.callback(sc, ctx, there)
        assert len(there.sent) == 1 and "#there" in out[-1][0]
        assert not await db.candy_secret_dropped(G, NOW // 86400)                # the scheduled drop is unaffected
        assert candy.SECRET_CARD_NAME in there.sent[0]["embed"].title

    scenario(body)


def test_a_player_can_hold_only_one_card_at_a_time():
    async def body(db):
        await give(db, 1)
        assert await db.candy_secret_add(G, 1) is True
        assert await db.candy_secret_add(G, 1) is False        # already holding one
        assert (await state(db, 1))[1] == 1
        await give(db, 1, workers=0, cards=1)
        await give(db, 2, workers=10)
        assert (await db.candy_secret_use(G, 1, 2, max_workers=10**6, now=NOW))[0] == "ok"
        assert await db.candy_secret_add(G, 1) is True         # spent it, so can take another
    scenario(body)
