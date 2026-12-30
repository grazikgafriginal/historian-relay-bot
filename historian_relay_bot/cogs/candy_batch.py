"""``/grantmany`` (``!grantmany``): give the same amount of candy to many members at once.

Grants can't be taken back, so the command first shows who is about to be paid (by name, since a pasted list of IDs says
nothing to a human) and waits for the manager who ran it to confirm. Anything in the list that can't be matched to a
member stops the whole batch: nobody is paid until the list is right.
"""
from __future__ import annotations

import re

import discord
from discord import app_commands
from discord.ext import commands

from .candy import MAX_AMOUNT, CandyCog

BATCH_MAX = 50
CONFIRM_TIMEOUT_S = 60
_MEMBER_REF = re.compile(r"<@!?(\d{15,20})>|\b(\d{15,20})\b")  # a mention, or a bare user ID
_GREEN = discord.Colour.green()
_BLUE = discord.Colour.blurple()


def parse_members(text: str) -> tuple[list[int], list[str]]:
    """(user IDs in the order given, repeats included; the pieces that are neither a mention nor an ID)."""
    ids: list[int] = []

    def take(match: re.Match) -> str:
        ids.append(int(match[1] or match[2]))
        return " "

    rest = _MEMBER_REF.sub(take, text)
    return ids, rest.replace(",", " ").split()


def _names(targets) -> str:
    return "\n".join(f"• {discord.utils.escape_markdown(m.display_name)}" for m in targets)


class _ConfirmView(discord.ui.View):
    def __init__(self, bot, guild_id: int, manager_id: int, targets: list, amount: int):
        super().__init__(timeout=CONFIRM_TIMEOUT_S)
        self.bot, self.guild_id, self.manager_id = bot, guild_id, manager_id
        self.targets, self.amount = targets, amount
        self.done = False
        self.message = None

    async def _may_press(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.manager_id:
            await interaction.response.send_message("Only the manager who ran the command can do that.", ephemeral=True)
            return False
        if self.done:
            await interaction.response.send_message("This batch is already finished.", ephemeral=True)
            return False
        self.done = True  # set before anything is awaited, so a double press can't pay twice
        self.stop()
        return True

    @discord.ui.button(label="Give candy", emoji="🍬", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._may_press(interaction):
            return
        await self.bot.db.candy_grant_many(self.guild_id, [m.id for m in self.targets], self.amount)
        embed = discord.Embed(
            title=f"Gave {self.amount:,} candy to each of {len(self.targets)} members",
            description=_names(self.targets), colour=_GREEN,
        )
        await interaction.response.edit_message(embed=embed, view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._may_press(interaction):
            return
        await interaction.response.edit_message(
            embed=discord.Embed(title="Cancelled", description="Nobody got any candy.", colour=_BLUE), view=None
        )

    async def on_timeout(self) -> None:
        if self.done or self.message is None:
            return
        self.done = True
        embed = discord.Embed(title="Timed out", description="Nobody got any candy. Run the command again.", colour=_BLUE)
        try:
            await self.message.edit(embed=embed, view=None)
        except discord.HTTPException:
            pass


class CandyBatch(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command(
        name="grantmany", aliases=["givemany"], description="(Server managers) Give the same candy to several members at once."
    )
    @app_commands.default_permissions(manage_guild=True)   # hidden from everyone else in the slash menu; checked again below
    @app_commands.describe(amount="Candy for EACH member", members="Mentions or user IDs, separated by spaces")
    @commands.guild_only()
    async def grantmany(self, ctx: commands.Context, amount: commands.Range[int, 1, MAX_AMOUNT], *, members: str):
        if not CandyCog._is_admin(ctx):
            await ctx.send("Only server managers can use this command.", ephemeral=True)
            return
        ids, unknown = parse_members(members)
        unique = list(dict.fromkeys(ids))
        if len(unique) > BATCH_MAX:
            await ctx.send(f"That's {len(unique)} members. Send at most {BATCH_MAX} at a time.", ephemeral=True)
            return

        targets = []
        for uid in unique:
            member = ctx.guild.get_member(uid)
            if member is None:
                try:
                    member = await ctx.guild.fetch_member(uid)
                except discord.NotFound:
                    unknown.append(f"{uid} (not in this server)")
                    continue
            if member.bot:
                unknown.append(f"{member.display_name} (a bot)")
                continue
            targets.append(member)

        if unknown or not targets:
            listed = discord.utils.escape_markdown(", ".join(unknown[:10])) if unknown else "no members"
            await ctx.send(
                f"Nobody got any candy. I can't use: {listed}. Fix the list and run it again (mentions or user IDs).",
                ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        repeats = len(ids) - len(unique)
        embed = discord.Embed(
            title=f"Give candy to {len(targets)} members?",
            description=_names(targets),
            colour=_BLUE,
        )
        embed.add_field(name="Each", value=f"{amount:,}")
        embed.add_field(name="Total", value=f"{amount * len(targets):,}")
        if repeats:
            embed.set_footer(text="Someone was listed more than once; they are only paid once.")
        view = _ConfirmView(self.bot, ctx.guild.id, ctx.author.id, targets, amount)
        view.message = await ctx.send(embed=embed, view=view)


async def setup(bot):
    await bot.add_cog(CandyBatch(bot))
