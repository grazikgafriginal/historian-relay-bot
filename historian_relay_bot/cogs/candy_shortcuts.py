"""Short, top-level versions of the everyday candy commands: ``/work`` and ``!work`` instead of ``/candy work``.

Each shortcut only forwards to the real ``/candy`` command, so the rules, cooldowns, channel gates and goal tracking are
exactly the same code path. The long ``/candy ...`` forms keep working.

``/daily`` and ``!daily`` are the candy daily reward (``claim`` also works); GuessYear's daily challenge moved to
``!dailyguess`` (``!dg``) to make room. Turn the whole set off with ``CANDY_SHORTCUTS_ENABLED=false`` (e.g. if another bot in the server answers the
same ``!`` words).
"""
from __future__ import annotations

from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

from .candy import MAX_AMOUNT, MAX_BET, MAX_WORKERS, CandyCog


# `/candy <name>` slash entries that a shortcut replaces. Only the slash side goes: `!candy work` etc. keep working.
_DUPLICATES = ("balance", "work", "daily", "hire", "upgrade", "flip", "pay", "steal", "shop", "buy", "top", "inv", "grant")


class CandyShortcuts(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._hidden: list = []

    async def cog_load(self) -> None:
        """Take the long `/candy work`-style entries out of the slash menu so each command is listed once, short."""
        group = self._candy().candy.app_command
        for name in _DUPLICATES:
            cmd = group.get_command(name)
            if cmd is not None:
                group.remove_command(name)
                self._hidden.append(cmd)

    async def cog_unload(self) -> None:
        group = self._candy().candy.app_command
        for cmd in self._hidden:
            group.add_command(cmd)
        self._hidden.clear()

    def _candy(self) -> CandyCog:
        cog = self.bot.get_cog("CandyCog")
        if cog is None:  # only if the candy cog was unloaded while this one stayed
            raise commands.CommandError("The candy event isn't running right now.")
        return cog

    @commands.hybrid_command(name="work", description="Mine for gems and earn candy (every 5 minutes).")
    @commands.guild_only()
    async def work(self, ctx: commands.Context):
        c = self._candy()
        await c.work.callback(c, ctx)

    @commands.hybrid_command(name="daily", aliases=["claim"], description="Claim your daily candy reward.")
    @commands.guild_only()
    async def daily(self, ctx: commands.Context):
        c = self._candy()
        await c.daily.callback(c, ctx)

    @commands.hybrid_command(name="bal", aliases=["balance"], description="Check your candy balance (or someone else's).")
    @commands.guild_only()
    async def balance(self, ctx: commands.Context, member: Optional[discord.Member] = None):
        c = self._candy()
        await c.candy.callback(c, ctx, member)

    @commands.hybrid_command(name="flip", aliases=["coinflip", "cf"], description="Double your bet or lose it. Jackpots pay triple.")
    @commands.guild_only()
    async def coinflip(self, ctx: commands.Context, amount: commands.Range[int, 1, MAX_BET]):
        c = self._candy()
        await c.coinflip.callback(c, ctx, amount)

    @commands.hybrid_command(name="pay", description="Pay another member some of your candy.")
    @commands.guild_only()
    async def pay(self, ctx: commands.Context, member: discord.Member, amount: commands.Range[int, 1, MAX_AMOUNT]):
        c = self._candy()
        await c.pay.callback(c, ctx, member, amount)

    @commands.hybrid_command(name="steal", description="Try stealing candy from a member. Risky!")
    @commands.guild_only()
    async def steal(self, ctx: commands.Context, member: discord.Member, amount: commands.Range[int, 1, MAX_AMOUNT]):
        c = self._candy()
        await c.steal.callback(c, ctx, member, amount)

    @commands.hybrid_command(name="shop", description="Browse the candy shop.")
    @commands.guild_only()
    async def shop(self, ctx: commands.Context):
        c = self._candy()
        await c.shop.callback(c, ctx)

    @commands.hybrid_command(name="buy", description="Buy something from the candy shop.")
    @app_commands.describe(item="The item's name (or its # number from /shop)")
    @commands.guild_only()
    async def buy(self, ctx: commands.Context, *, item: str):
        c = self._candy()
        await c.buy.callback(c, ctx, item=item)

    @buy.autocomplete("item")
    async def _buy_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self._candy()._item_autocomplete(interaction, current)

    @commands.hybrid_command(name="grant", aliases=["give"], description="(Server managers) Give a member free candy.")
    @app_commands.default_permissions(manage_guild=True)   # hidden from everyone else in the slash menu; the command checks again
    @commands.guild_only()
    async def grant(self, ctx: commands.Context, member: discord.Member, amount: commands.Range[int, 1, MAX_AMOUNT]):
        c = self._candy()
        await c.grant.callback(c, ctx, member, amount)

    @commands.hybrid_command(name="inv", aliases=["inventory"], description="See what you've bought from the shop.")
    @commands.guild_only()
    async def inv(self, ctx: commands.Context, member: Optional[discord.Member] = None):
        c = self._candy()
        await c.inventory.callback(c, ctx, member)

    @commands.hybrid_command(name="top", aliases=["leaderboard", "lb"], description="Top players: candy, coinflip, rps or blackjack.")
    @app_commands.describe(board="candy = richest (default) · coinflip · rps · blackjack")
    @commands.guild_only()
    async def leaderboard(self, ctx: commands.Context, board: Literal["candy", "coinflip", "rps", "blackjack"] = "candy"):
        c = self._candy()
        await c.leaderboard.callback(c, ctx, board)

    @commands.hybrid_command(name="hire", aliases=["buy_worker"], description="Hire workers that earn candy every hour.")
    @commands.guild_only()
    async def buy_worker(self, ctx: commands.Context, number: commands.Range[int, 1, MAX_WORKERS] = 1):
        c = self._candy()
        await c.buy_worker.callback(c, ctx, number)

    @commands.hybrid_command(name="upgrade", description="Raise your candy multiplier by 1.")
    @commands.guild_only()
    async def upgrade(self, ctx: commands.Context):
        c = self._candy()
        await c.upgrade.callback(c, ctx)


async def setup(bot):
    await bot.add_cog(CandyShortcuts(bot))
