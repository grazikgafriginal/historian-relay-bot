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
        assert lines[0] == f"▶️ **{first.name}** · **+{first.reward:,}** 🍬"
        assert lines[1].startswith(f"↳ {first.hint} (0/")                       # the hint and progress sit under it
        later = lines[2:]
        assert later == [f"⬜ {g.name} · +{g.reward:,}" for g in candy.GOALS[1:]]  # everything else: one short line
        assert all("hint" not in l and "0/" not in l for l in later)

    scenario(body)


def test_a_shop_item_is_a_headline_with_the_description_and_small_print_beneath():
    row = {"id": 3, "name": "Lucky Charm", "price": 500, "stock": 12, "role_id": 77, "available_until": 1_800_000_000,
           "description": "Brings luck"}
    lines = candy.CandyCog._item_line(row).split("\n")
    assert lines[0] == "**#3 · Lucky Charm** — **500** 🍬"
    assert lines[1] == "↳ Brings luck"
    assert lines[2] == "↳ 12 left · grants <@&77> · ⏳ ends <t:1800000000:R>"
    plain = dict(row, stock=None, role_id=None, available_until=None, description="")
    assert candy.CandyCog._item_line(plain) == "**#3 · Lucky Charm** — **500** 🍬"          # nothing extra, nothing empty
    assert candy.CandyCog._item_line(dict(plain, stock=0)).endswith("↳ SOLD OUT")
