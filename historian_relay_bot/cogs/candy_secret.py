"""The daily card. Once a day a card drops in one of the gift-drop channels; the first person to press the button takes it. A card
holder can spend it on another member to take HALF of that member's workers (rounded down, at least one). Shields stop it, and
the same holder can't hit the same person twice in a row.

The name is SECRET_CARD_NAME in cogs/candy.py. Where "once a day" falls is derived from the date, so a restart neither
skips the day's drop nor repeats it, and what holds the card and the workers is all in the database (see candy_secret_* in db.py).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import random
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from historian_relay_bot.db import now_ts

from .candy import MAX_WORKERS, SECRET_CARD_NAME, _GOLD, _GREEN, _RED, _SAFE_MENTIONS, _utc_day, CandyCog

log = logging.getLogger(__name__)

CHECK_EVERY_MINUTES = 10
DROP_WINDOW_START_H, DROP_WINDOW_HOURS = 10, 12     # the card drops between 10:00 and 22:00 UTC
CLAIM_TIMEOUT_S = 2 * 3600                          # an unclaimed card is gone after this long


def drop_offset_s(day: int) -> int:
    """Seconds after midnight UTC at which `day`'s card drops: stable for a given day (so restarts agree), different each day."""
    h = int.from_bytes(hashlib.sha256(f"secret-card:{day}".encode()).digest()[:4], "big")
    return DROP_WINDOW_START_H * 3600 + h % (DROP_WINDOW_HOURS * 3600)


def drop_is_due(now: int) -> bool:
    day = _utc_day(now)
    return now >= day * 86400 + drop_offset_s(day)


class _CardClaimView(discord.ui.View):
    """The drop. The first press takes the card."""

    def __init__(self, cog: "CandySecretCog"):
        super().__init__(timeout=CLAIM_TIMEOUT_S)
        self.cog = cog
        self.claimed = False
        self.message: Optional[discord.Message] = None

    @discord.ui.button(label="Take it", style=discord.ButtonStyle.danger)
    async def take(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.claimed:
            await interaction.response.send_message("Too late, somebody already took it!", ephemeral=True)
            return
        self.claimed = True  # before any await: the first press wins
        try:
            given = await self.cog.bot.db.candy_secret_add(interaction.guild_id, interaction.user.id, 1)
        except Exception:
            self.claimed = False
            raise
        if not given:  # you may hold only one card: leave it for somebody else
            self.claimed = False
            await interaction.response.send_message(
                "You already hold a card. Use it with `/secret @member` first, then you can take another.", ephemeral=True
            )
            return
        self.stop()
        embed = discord.Embed(
            title=f"{SECRET_CARD_NAME} taken",
            description=f"{interaction.user.mention} took it. Spend it with `/secret @member` to take half of their workers.",
            colour=_GREEN,
        )
        await interaction.response.edit_message(embed=embed, view=None)

    async def on_timeout(self) -> None:
        if self.claimed or self.message is None:
            return
        embed = discord.Embed(title=f"{SECRET_CARD_NAME} vanished", description="Nobody took it in time.", colour=_RED)
        try:
            await self.message.edit(embed=embed, view=None)
        except discord.HTTPException:
            pass


def drop_embed() -> discord.Embed:
    return discord.Embed(
        title=f"{SECRET_CARD_NAME} has appeared!",
        description=(
            "Press the button to take it. Whoever holds it can spend it on another member with `/secret @member` "
            "to **take half of that member's workers**. A shield protects against it, and you can't hit the same person twice in a row. One card drops per day."
        ),
        colour=_GOLD,
    )


class CandySecretCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._last_channel: Optional[int] = None

    async def cog_load(self):
        if self.bot.cfg.CANDY_DROP_CHANNEL_IDS:
            self._daily.start()

    async def cog_unload(self):
        self._daily.cancel()

    # ------------------------------------------------------------------ the daily drop

    async def drop_card(self, channel) -> bool:
        view = _CardClaimView(self)
        try:
            view.message = await channel.send(embed=drop_embed(), view=view)
            return True
        except discord.HTTPException:
            log.warning("Could not post the daily card", exc_info=True)
            return False

    async def run_daily_check(self, now: Optional[int] = None) -> bool:
        """Drop today's card if it is due and hasn't dropped yet. True if one was posted."""
        now = now_ts() if now is None else now
        cfg = self.bot.cfg
        if not cfg.CANDY_DROP_CHANNEL_IDS or not drop_is_due(now):
            return False
        guild_id = cfg.GUILD_ID
        day = _utc_day(now)
        if await self.bot.db.candy_secret_dropped(guild_id, day):
            return False
        cid = CandyCog._pick_drop_channel(cfg.CANDY_DROP_CHANNEL_IDS, self._last_channel)
        channel = self.bot.get_channel(cid)
        if channel is None:
            log.warning("Daily card: channel %s not found", cid)
            return False
        if not await self.bot.db.candy_secret_mark_drop(guild_id, day):   # somebody else got there first
            return False
        self._last_channel = cid
        return await self.drop_card(channel)

    @tasks.loop(minutes=CHECK_EVERY_MINUTES)
    async def _daily(self):
        try:
            await self.run_daily_check()
        except Exception:
            log.exception("Daily card check failed")

    @_daily.before_loop
    async def _before_daily(self):
        await self.bot.wait_until_ready()

    @commands.hybrid_command(name="secretdrop", description=f"(Server managers) Drop a {SECRET_CARD_NAME} card right now.")
    @app_commands.describe(channel="Where to drop it (default: this channel)")
    @app_commands.default_permissions(manage_guild=True)
    @commands.guild_only()
    async def secretdrop(self, ctx: commands.Context, channel: Optional[discord.TextChannel] = None):
        if not ctx.author.guild_permissions.manage_guild:
            await ctx.send("Only server managers can use this command.", ephemeral=True)
            return
        target = channel or ctx.channel
        if await self.drop_card(target):
            where = "here" if target == ctx.channel else target.mention
            await ctx.send(f"Dropped {where}. (This one doesn't count as today's drop.)", ephemeral=True)
        else:
            await ctx.send(f"I couldn't post in {target.mention}. Check that I can send messages there.", ephemeral=True)

    # ------------------------------------------------------------------ using it

    @commands.hybrid_command(
        name="secret", aliases=["secrethitler", "sh"],
        description=f"Spend a {SECRET_CARD_NAME} card to take half of another member's workers.",
    )
    @app_commands.describe(member="Whose workers to take")
    @commands.guild_only()
    async def secret(self, ctx: commands.Context, member: discord.Member):
        candy = self.bot.get_cog("CandyCog")
        if candy is not None and not await candy._gate(ctx):
            return
        if member.id == ctx.author.id:
            await ctx.send("You can't use it on yourself.", ephemeral=True)
            return
        if member.bot:
            await ctx.send("Bots have no workers.", ephemeral=True)
            return
        status, moved, left = await self.bot.db.candy_secret_use(
            ctx.guild.id, ctx.author.id, member.id, max_workers=MAX_WORKERS, now=now_ts()
        )
        problem = {
            "no_card": f"You don't have a {SECRET_CARD_NAME} card. One drops each day: watch the drop channels.",
            "no_target": f"{member.display_name} hasn't joined the candy event yet.",
            "shielded": f"{member.display_name} is shielded, so it can't touch them. Your card is kept.",
            "no_workers": f"{member.display_name} has no workers to take. Your card is kept.",
            "full": "You can't hold any more workers. Your card is kept.",
            "repeat": f"You can't use it on {member.display_name} twice in a row. Pick someone else first. Your card is kept.",
        }.get(status)
        if problem:
            await ctx.send(problem, ephemeral=True)
            return
        mine = int((await self.bot.db.candy_get(ctx.guild.id, ctx.author.id))["worker_count"])
        extra = f" {member.display_name} keeps {left}."
        embed = discord.Embed(
            title=f"{SECRET_CARD_NAME} strikes!",
            description=(
                f"{ctx.author.mention} used it on {member.mention} and took **{moved}** worker{'s' if moved != 1 else ''}. "
                f"They now have **{mine}**.{extra}"
            ),
            colour=_RED,
        )
        await ctx.send(embed=embed, allowed_mentions=_SAFE_MENTIONS)


async def setup(bot):
    await bot.add_cog(CandySecretCog(bot))
