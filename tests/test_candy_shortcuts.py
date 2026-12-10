"""Short forms of the candy commands (/work, !balance, ...) forward to the real /candy commands."""
import asyncio
import types

import discord
from discord.ext import commands

from historian_relay_bot.cogs import candy, candy_shortcuts

from historian_relay_bot.db import CANDY_STARTING_BALANCE as START
from test_candy_qol import build, member, scenario

SHORT = ["work", "daily", "bal", "flip", "pay", "steal", "shop", "buy", "top", "inv", "hire", "upgrade"]


def _bot():
    return commands.Bot(command_prefix="!", intents=discord.Intents.none())


def test_every_shortcut_registers_without_clashing_with_the_bot_s_other_commands():
    async def body():
        bot = _bot()
        bot.cfg = types.SimpleNamespace(CANDY_COMMAND_CHANNEL_IDS=[], CANDY_WORK_CHANNEL_IDS=[], CANDY_DROP_CHANNEL_IDS=[])
        bot.db = None
        await bot.add_cog(candy.CandyCog(bot))
        await bot.add_cog(candy_shortcuts.CandyShortcuts(bot))
        top = {c.name for c in bot.tree.get_commands()}
        assert set(SHORT) <= top                                          # slash: /work, /balance, ...
        prefix = {c.name for c in bot.commands}
        assert set(SHORT) <= prefix and {"candy"} <= prefix               # prefix: !work, !balance, ... and !candy still works
        assert {"balance", "lb", "leaderboard", "cf", "coinflip", "inventory", "buy_worker"} <= {a for c in bot.commands for a in c.aliases}   # the old names still work with !
        assert "claim" not in top and "claim" in {a for c in bot.commands for a in c.aliases}   # /daily is the candy one; !claim still works
        slash_sub = {c.name for c in bot.tree.get_command("candy").commands}
        assert not slash_sub & set(candy_shortcuts._DUPLICATES)           # each command is listed once in the slash menu...
        assert {"goals", "help", "shield", "ticket", "pot", "pardon"} <= slash_sub   # ...and the rest of /candy is untouched
        prefix_sub = {c.name for c in bot.get_command("candy").commands}
        assert set(candy_shortcuts._DUPLICATES) - {"balance"} <= prefix_sub          # !candy work etc. still work

        await bot.remove_cog("CandyShortcuts")                            # unloading puts the long forms back
        assert set(candy_shortcuts._DUPLICATES) <= {c.name for c in bot.tree.get_command("candy").commands}
        await bot.remove_cog("CandyCog")                                  # stop its background loops before the test ends
        await bot.close()

    asyncio.run(body())


def test_shortcuts_run_the_real_command_and_pass_arguments_through():
    async def body(db):
        cog, ctx, sent = build(db)
        short = candy_shortcuts.CandyShortcuts(types.SimpleNamespace(get_cog=lambda name: cog))

        await short.work.callback(short, ctx)                              # same cooldown, same goals, same card
        assert "mined for gems" in sent[-1][0].title or "rare gem" in sent[-1][0].title
        await short.work.callback(short, ctx)
        assert "You can work again in" in sent[-1][0].title and sent[-1][1] is True   # cooldown, ephemeral like /candy work

        await short.balance.callback(short, ctx, None)
        assert sent[-1][0].title.startswith("You have")
        await short.balance.callback(short, ctx, member(2))                # someone who has no account yet
        assert "doesn't have an account" in sent[-1][2] or "don't have an account" in sent[-1][2]

        before = int((await db.candy_get(1, 1))["candy"])
        await db.candy_get(1, 2)
        await short.pay.callback(short, ctx, member(2), 40)
        assert int((await db.candy_get(1, 1))["candy"]) == before - 40
        assert int((await db.candy_get(1, 2))["candy"]) == START + 40

        await short.daily.callback(short, ctx)
        assert "earned" in sent[-1][0].title
        await short.shop.callback(short, ctx)
        await short.leaderboard.callback(short, ctx, "candy")
        assert "Leaderboard" in sent[-1][0].title or "leaderboard" in sent[-1][0].title.lower()

    scenario(body)


def test_channel_restrictions_still_apply_through_a_shortcut():
    async def body(db):
        cog, ctx, sent = build(db)
        cog.bot.cfg.CANDY_COMMAND_CHANNEL_IDS = [999]                      # not the channel the command is used in
        short = candy_shortcuts.CandyShortcuts(types.SimpleNamespace(get_cog=lambda name: cog))
        await short.work.callback(short, ctx)
        assert "only works in" in sent[-1][2] and sent[-1][1] is True
        assert await db.candy_get(1, 1, create=False) is None             # nothing was earned or even created

    scenario(body)


def test_grant_gives_free_candy_to_managers_only():
    async def body(db):
        cog, ctx, sent = build(db)
        short = candy_shortcuts.CandyShortcuts(types.SimpleNamespace(get_cog=lambda name: cog))
        await db.candy_get(1, 2)
        await short.grant.callback(short, ctx, member(2), 500)              # an ordinary member
        assert sent[-1][2] == "Only server managers can use this command." and sent[-1][1] is True
        assert int((await db.candy_get(1, 2))["candy"]) == START               # nothing was given

        ctx.author.guild_permissions = types.SimpleNamespace(manage_guild=True)
        await short.grant.callback(short, ctx, member(2), 500)
        assert int((await db.candy_get(1, 2))["candy"]) == START + 500
        assert "Granted 500 candy to P2" in sent[-1][0].title

    scenario(body)
