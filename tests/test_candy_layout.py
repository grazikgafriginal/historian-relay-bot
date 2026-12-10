"""Readable layouts: goals, shop items and leaderboard rows put the key fact first and the small print beneath."""
from historian_relay_bot.cogs import candy

from test_candy_qol import build, scenario


def test_goals_spell_out_only_the_next_goal_and_keep_the_rest_to_one_short_line():
    async def body(db):
        cog, ctx, sent = build(db)
        await db.candy_get(1, 1)
        await cog.goals.callback(cog, ctx)
        desc = sent[0][0].description
        lines = [l for l in desc.split("\n") if l]
        first = candy.GOALS[0]
        assert lines[0] == f"▶ **{first.name}** · **+{first.reward:,}** candy"
        assert lines[1].startswith(f"↳ {first.hint} (0/")                       # the hint and progress sit under it
        later = lines[2:]
        assert later == [f"☐ {g.name} · +{g.reward:,}" for g in candy.GOALS[1:]]  # everything else: one short line
        assert all("hint" not in l and "0/" not in l for l in later)

    scenario(body)


def test_a_shop_item_is_a_headline_with_the_description_and_small_print_beneath():
    row = {"id": 3, "name": "Lucky Charm", "price": 500, "stock": 12, "role_id": 77, "available_until": 1_800_000_000,
           "description": "Brings luck"}
    lines = candy.CandyCog._item_line(row).split("\n")
    assert lines[0] == "**#3 · Lucky Charm** — **500** candy"
    assert lines[1] == "↳ Brings luck"
    assert lines[2] == "↳ 12 left · grants <@&77> · ends <t:1800000000:R>"
    plain = dict(row, stock=None, role_id=None, available_until=None, description="")
    assert candy.CandyCog._item_line(plain) == "**#3 · Lucky Charm** — **500** candy"          # nothing extra, nothing empty
    assert candy.CandyCog._item_line(dict(plain, stock=0)).endswith("↳ SOLD OUT")


def test_gift_drops_move_around_and_never_repeat_the_last_channel():
    import random
    ids = [10, 20, 30]
    picks = []
    last = None
    for _ in range(200):
        last = candy.CandyCog._pick_drop_channel(ids, last)
        picks.append(last)
    assert all(a != b for a, b in zip(picks, picks[1:]))               # never the same channel twice running
    assert set(picks) == set(ids)                                     # and all of them get used
    assert candy.CandyCog._pick_drop_channel([10], 10) == 10          # a single channel is still allowed to repeat
    assert candy.CandyCog._pick_drop_channel([10, 20], 10) == 20


def test_a_failed_steal_fines_in_proportion_to_the_attempt_not_a_flat_300():
    import types
    from historian_relay_bot.db import CANDY_STARTING_BALANCE as START
    from test_candy_qol import G, member

    async def body(db):
        cog, ctx, sent = build(db)
        await db.candy_get(G, 1)
        await db.candy_get(G, 2)
        import random
        real = candy.random.random
        candy.random.random = lambda: 0.9999                              # force every attempt to fail
        try:
            async def fail(amount):
                before = int((await db.candy_get(G, 1))["candy"])
                await cog.steal.callback(cog, ctx, member(2), amount)
                return before - int((await db.candy_get(G, 1))["candy"])

            assert await fail(10) == 20                                   # a 10-candy try costs 20
            assert await fail(1) == candy.FAILED_STEAL_FINE_MIN           # tiny tries still cost something
            assert await fail(500) == candy.FAILED_STEAL_FINE             # big ones are capped at 300
            await db.execute("UPDATE candy_users SET candy=15 WHERE user_id='1'")
            await db.commit()
            assert await fail(10) == 15                                   # and never more than they have
        finally:
            candy.random.random = real

    scenario(body)


def test_a_lost_flip_and_a_failed_steal_are_public_but_errors_stay_private():
    from test_candy_qol import G, member

    async def body(db):
        cog, ctx, sent = build(db)
        await db.candy_get(G, 1)
        await db.candy_get(G, 2)
        real = candy.random.random
        candy.random.random = lambda: 0.9999                               # lose the flip, fail the steal
        try:
            await cog.coinflip.callback(cog, ctx, 10)
            assert "You lost 10 candy" in sent[-1][0].title and sent[-1][1] is False      # an outcome: everyone sees it
            await cog.steal.callback(cog, ctx, member(2), 10)
            assert "You failed and had to pay a fine" in sent[-1][0].title and sent[-1][1] is False
        finally:
            candy.random.random = real
        await cog.coinflip.callback(cog, ctx, 10_000_000)                  # can't afford it: that is an error
        assert "more candy" in sent[-1][0].title
        assert sent[-1][1] is True                                         # errors stay private

    scenario(body)
