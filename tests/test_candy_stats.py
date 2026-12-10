"""The mod-only /candystats summary."""
from historian_relay_bot.cogs import candy

from test_candy_qol import G, build, member, scenario
import types


def test_candystats_is_for_managers_only_and_reports_the_economy():
    async def body(db):
        cog, ctx, sent = build(db)
        await db.candy_get(G, 1)
        await db.candy_get(G, 2)
        await db.execute("UPDATE candy_users SET candy=5000, worker_count=4, coinflip_net=-300, gambling_count=7, "
                         "blackjack_net=150, blackjack_hands=3, last_work_ts=? WHERE user_id='1'", (candy.now_ts(),))
        await db.commit()
        await cog.candystats.callback(cog, ctx)                                 # an ordinary member
        assert sent[-1][2] == "Only server managers can use this command." and sent[-1][1] is True

        ctx.author.guild_permissions = types.SimpleNamespace(manage_guild=True)
        await cog.candystats.callback(cog, ctx)
        embed, ephemeral = sent[-1][0], sent[-1][1]
        assert ephemeral is True
        desc = embed.description
        assert "**2** players · **1** active" in desc                           # only player 1 worked in the last day
        assert f"**{5000 + 1000:,}** candy in circulation · average **3,000** · richest **5,000**" in desc
        assert "**4** workers" in desc
        from test_candy_qol import sections
        found = sections(embed)
        gambling = found["Gambling (+ means the bot won)"]
        assert "7 flips · +300" in gambling and "3 hands · -150" in gambling   # the house won the flips, lost at blackjack
        assert "<@1>" in found["Richest five"]

    scenario(body)


def test_candystats_with_no_players_says_so():
    async def body(db):
        cog, ctx, sent = build(db)
        ctx.author.guild_permissions = types.SimpleNamespace(manage_guild=True)
        await cog.candystats.callback(cog, ctx)
        assert sent[-1][2] == "Nobody has a candy account yet."

    scenario(body)
