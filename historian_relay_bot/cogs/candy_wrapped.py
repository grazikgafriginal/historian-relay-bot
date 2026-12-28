"""/wrapped: the candy event's year-end results, as plain text a server manager can copy.

The counters are running totals with no date on each event, so run it on 31 December: anything played afterwards is
included too. Bots are left out. Names are server display names; someone who has left is marked as such.
"""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from historian_relay_bot.db import now_ts

# title, how many places, column, direction (1 = highest first, -1 = most negative first), unit
CATEGORIES = (
    ("Richest players", 3, "candy", 1, "candy"),
    ("Most successful steals", 3, "steals_won", 1, "steals"),
    ("Most robbed player", 1, "stolen_from", 1, "times robbed (steals and Secret Hitler hits)"),
    ("Biggest coinflip losers", 3, "coinflip_net", -1, "candy lost (net of their wins)"),
    ("Biggest coinflip winner", 1, "coinflip_net", 1, "candy won (net of their losses)"),
    ("Most /work shifts", 3, "work_count", 1, "shifts"),
)


class CandyWrappedCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def _name(self, guild, user_id: int) -> str | None:
        """The display name to print, or None for a bot."""
        member = guild.get_member(user_id)
        if member is None:
            try:
                member = await guild.fetch_member(user_id)
            except discord.NotFound:
                try:
                    user = await self.bot.fetch_user(user_id)
                except discord.NotFound:
                    return f"Deleted user {user_id}"
                if user.bot:
                    return None
                return f"{discord.utils.escape_markdown(user.display_name)} (left the server)"
        return None if member.bot else discord.utils.escape_markdown(member.display_name)

    async def report(self, guild) -> str:
        rows = await self.bot.db.candy_wrapped_rows(guild.id)
        lines = [f"**HoE Wrapped 2026: candy event** (as of <t:{now_ts()}:f>)"]
        for title, places, column, sign, unit in CATEGORIES:
            ranked = sorted((r for r in rows if r[column] * sign > 0), key=lambda r: -r[column] * sign)
            picked: list[tuple[str, int]] = []
            tied = 0
            for r in ranked:
                value = abs(int(r[column]))
                if len(picked) >= places:
                    if value != picked[-1][1]:
                        break
                    if await self._name(guild, int(r["user_id"])) is not None:
                        tied += 1
                    continue
                name = await self._name(guild, int(r["user_id"]))
                if name is not None:
                    picked.append((name, value))
            lines.append(f"\n**{title}**")
            lines += [f"{i}. {name}: {value:,} {unit}" for i, (name, value) in enumerate(picked, start=1)] or ["Nobody yet."]
            if tied:
                lines.append(f"({tied} more tied at {picked[-1][1]:,})")
        total = 0
        for r in rows:
            member = guild.get_member(int(r["user_id"]))
            if member is None or not member.bot:
                total += int(r["candy"])
        lines.append(f"\n**Total candy in circulation:** {total:,}")
        return "\n".join(lines)

    @commands.hybrid_command(name="wrapped", description="(Server managers) The candy event's 2026 results.")
    @app_commands.default_permissions(manage_guild=True)
    @commands.guild_only()
    async def wrapped(self, ctx: commands.Context):
        if not ctx.author.guild_permissions.manage_guild:
            await ctx.send("Only server managers can use this command.", ephemeral=True)
            return
        await ctx.defer(ephemeral=True)  # looking up names can take longer than Discord's three seconds
        await ctx.send(await self.report(ctx.guild), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(CandyWrappedCog(bot))
