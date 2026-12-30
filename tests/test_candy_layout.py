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
        cog.bot.cfg.CANDY_STEAL_COOLDOWN_SECONDS = 0                      # this test is about fines, not the wait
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


def test_a_coinflip_shows_the_toss_first_then_swaps_it_for_the_result_card(monkeypatch):
    from test_candy_qol import G

    async def body(db):
        monkeypatch.setattr(candy, "FLIP_ANIMATION", True)
        monkeypatch.setattr(candy, "FLIP_REVEAL_S", 0)
        for win in (False, True):
            cog, ctx, sent = build(db)
            await db.candy_get(G, 1)
            await db.candy_update(G, 1, candy=100)
            monkeypatch.setattr(candy, "flip_coin", lambda win=win: (win, False))
            edits, sends = [], []

            async def send(content=None, **kw):
                sends.append(kw)

                class Message:
                    async def edit(self, **ekw):
                        edits.append(ekw)
                return Message()
            ctx.send = send
            await cog.coinflip.callback(cog, ctx, 10)
            assert len(sends) == 1 and len(edits) == 1                                   # one message, edited
            first = sends[0]
            assert first["file"].filename == "coin.gif" and "Flipping" in first["embed"].title
            assert first["embed"].image.url == "attachment://coin.gif"
            assert "won" not in first["embed"].title and "lost" not in first["embed"].title   # the toss doesn't give it away
            assert ("won" if win else "lost") in edits[0]["embed"].title                 # the result arrives by editing...
            assert edits[0]["attachments"] == []                                         # ...and the picture is removed

    scenario(body)


def test_the_coin_animation_ends_on_the_result_and_falls_back_cleanly(monkeypatch):
    import io
    import math

    from PIL import Image

    from historian_relay_bot.cogs import candy_games_art as art

    frames = art.coin_frames()
    assert art.COIN_HALF_TURNS % 2 == 0                                   # an even number of half-turns: the front side lands up
    assert frames[-1][0] == math.pi * art.COIN_HALF_TURNS and frames[-1][1] == 0      # and it rests flat on the ground
    assert all(f[1] >= 0 for f in frames) and 1.5 <= art.coin_duration_s() <= 4
    for kind, word in (("heads", "heads"), ("tails", "tails"), ("jackpot", "jackpot star")):
        gif = art.coin_attachment(kind)
        data = gif.fp.read()
        assert gif.filename == "coin.gif" and data[:6] == b"GIF89a" and len(data) < 500_000
        assert word in gif.description
        assert Image.open(io.BytesIO(data)).n_frames == len(frames)

    async def body(db):
        monkeypatch.setattr(candy, "FLIP_ANIMATION", True)
        monkeypatch.setattr(candy, "_coin_gif", lambda k: (_ for _ in ()).throw(RuntimeError("no encoder")))
        cog, ctx, sent = build(db)
        await db.candy_get(1, 1)
        monkeypatch.setattr(candy, "flip_coin", lambda: (True, False))
        await cog.coinflip.callback(cog, ctx, 10)
        assert len(sent) == 1 and "You won" in sent[0][0].title                           # no animation: the result still arrives

    scenario(body)


def test_the_coin_is_gold_on_every_side_so_its_colour_never_gives_the_result_away():
    from historian_relay_bot.cogs import candy_games_art as art

    assert art._COINS["heads"] == art._COINS["tails"]                   # a loss is not a different (silver) coin
    # and the jackpot star is gold too, just a touch brighter
    for kind in ("heads", "tails", "jackpot"):
        rim, body, ink = art._COINS[kind]
        r, g, b = (int(body[i:i + 2], 16) for i in (1, 3, 5))
        assert r > 200 and g > 170 and b < 120                           # gold, not grey or blue


def test_the_shield_command_is_capped_at_a_day_priced_by_income_and_followed_by_a_cooldown():
    import typing

    from test_candy_qol import G

    assert typing.get_type_hints(candy.CandyCog.shield.callback)["hours"].max == 24 == candy.SHIELD_MAX_HOURS

    async def body(db):
        cog, ctx, sent = build(db)
        await db.candy_get(G, 1)
        await db.execute("UPDATE candy_users SET candy=100000, worker_count=10, multiplier=2 WHERE user_id='1'")
        await db.commit()
        # 100 + 50% of (10 workers x 2 x 50 = 1,000/hour) = 600 an hour; 24 hours = 14,400
        await cog.shield.callback(cog, ctx, 24)
        assert "shielded against robbers for 24 hour(s) for 14,400 candy" in sent[-1][0].title
        row = await db.candy_get(G, 1)
        assert row["shield_cooldown_until"] - row["shield_until"] == candy.SHIELD_COOLDOWN_S
        await cog.shield.callback(cog, ctx, 1)
        assert "already shielded" in sent[-1][0].title and "can buy another in" in sent[-1][0].title and sent[-1][1] is True
        # the card shows the shield, and after it expires, when the next can be bought
        await db.execute("UPDATE candy_users SET shield_until=1 WHERE user_id='1'")
        await db.commit()
        await cog.shield.callback(cog, ctx, 1)
        assert "on cooldown" in sent[-1][0].title

    scenario(body)
