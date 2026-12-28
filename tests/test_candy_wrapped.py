"""/wrapped: the year-end results, without bots."""
import types

import discord

from historian_relay_bot.cogs import candy_wrapped

from test_candy_qol import G, member, scenario


def test_the_report_ranks_players_leaves_out_bots_and_marks_ties():
    async def body(db):
        people = {uid: member(uid) for uid in (1, 2, 3, 4, 9)}
        people[9].bot = True

        async def fetch_member(uid):
            raise discord.NotFound(types.SimpleNamespace(status=404, reason="nf"), "gone")

        async def fetch_user(uid):
            return types.SimpleNamespace(bot=False, display_name=f"Old{uid}")

        guild = types.SimpleNamespace(id=G, get_member=people.get, fetch_member=fetch_member)
        for uid, candy, steals, robbed, flips, work in (
            (1, 5000, 3, 1, -700, 10), (2, 4000, 3, 0, 900, 10), (3, 3000, 0, 2, -100, 10),
            (4, 100, 1, 0, 0, 10), (5, 9000, 0, 0, 0, 1), (9, 10**6, 99, 99, -10**6, 99),
        ):
            await db.candy_get(G, uid)
            await db.execute(
                "UPDATE candy_users SET candy=?, steals_won=?, stolen_from=?, coinflip_net=?, work_count=? "
                "WHERE guild_id=? AND user_id=?", (candy, steals, robbed, flips, work, str(G), str(uid)),
            )
        await db.commit()
        cog = candy_wrapped.CandyWrappedCog(types.SimpleNamespace(db=db, fetch_user=fetch_user))
        text = await cog.report(guild)
        assert "P9" not in text
        assert "1. Old5 (left the server): 9,000 candy\n2. P1: 5,000 candy\n3. P2: 4,000 candy" in text
        assert "1. P3: 2 times robbed" in text
        assert "1. P1: 700 candy lost" in text and "2. P3: 100 candy lost" in text
        assert "1. P2: 900 candy won" in text
        assert "(1 more tied at 10)" in text
        assert "Total candy in circulation:** 21,100" in text

    scenario(body)
