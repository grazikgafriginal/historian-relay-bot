"""The two things players do together: the Candy Piñata and the Candy Jar.

**Candy Piñata**: a drop in the gift-drop channels that takes PINATA_HP hits to burst. Anyone can swing (once every
PINATA_SWING_COOLDOWN_S seconds); the candy is split evenly between everyone who hit it, and the final hit gets a bonus.
The pot grows with the number of players, so calling friends over is worth it. If nobody swings for PINATA_TIMEOUT_S it
splits between those who did (no final bonus). Server managers can drop one with /pinatadrop.

**Candy Jar** (/jar): members pour candy into one jar for the whole server. When it reaches CANDY_JAR_GOAL it empties and a
Sugar Rush starts: /work and /daily pay double for everyone for SUGAR_RUSH_MINUTES (read in cogs/candy.py). The candy put
in is gone, so the jar is also a candy sink.
"""
from __future__ import annotations

import logging
import random
import time
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from historian_relay_bot.db import now_ts

from .candy import MAX_AMOUNT, _BLUE, _GOLD, _GREEN, _RED, _SAFE_MENTIONS

log = logging.getLogger(__name__)

PINATA_MEAN_HOURS = 8                # on average one piñata every this many hours
CHECK_EVERY_MINUTES = 10
PINATA_HP = 15
PINATA_SWING_COOLDOWN_S = 5
PINATA_TIMEOUT_S = 600               # this long with no swings and it ends
PINATA_BASE = 2_000
PINATA_PER_PLAYER = 300
PINATA_FINAL_BONUS = 500

JAR_GOAL_DEFAULT = 100_000           # override with CANDY_JAR_GOAL
SUGAR_RUSH_MINUTES = 60


def pinata_chance() -> float:
    """Chance per check, so a piñata appears about every PINATA_MEAN_HOURS hours."""
    return CHECK_EVERY_MINUTES / (PINATA_MEAN_HOURS * 60)


def pinata_share(players: int) -> int:
    """What each player gets when a piñata bursts (before the final-hit bonus)."""
    return (PINATA_BASE + PINATA_PER_PLAYER * players) // players


def _bar(done: int, total: int, width: int) -> str:
    filled = max(0, min(width, done * width // total))
    return "█" * filled + "░" * (width - filled)


def pinata_embed(hp: int, players: int) -> discord.Embed:
    joined = f"**{players}** player(s) in" if players else "Nobody has swung yet"
    return discord.Embed(
        title="A Candy Piñata appeared!",
        description=(
            f"Everyone take a swing! It bursts after **{PINATA_HP}** hits, and the candy is split between everyone who hit it.\n\n"
            f"`{_bar(hp, PINATA_HP, PINATA_HP)}` {hp} hits left · {joined}\n"
            f"The final hit gets **+{PINATA_FINAL_BONUS:,}**. One swing every {PINATA_SWING_COOLDOWN_S} seconds."
        ),
        colour=_GOLD,
    )


class _PinataView(discord.ui.View):
    def __init__(self, cog: "CandyPartyCog", clock=time.monotonic):
        super().__init__(timeout=PINATA_TIMEOUT_S)
        self.cog = cog
        self.clock = clock
        self.hp = PINATA_HP
        self.swings: dict[int, int] = {}          # user id -> hits landed, in the order they joined
        self._last: dict[int, float] = {}
        self.burst = False
        self.guild_id: Optional[int] = None
        self.message: Optional[discord.Message] = None

    @discord.ui.button(label="Swing!", emoji="🪅", style=discord.ButtonStyle.success)
    async def swing(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.burst:
            await interaction.response.send_message("It already burst!", ephemeral=True)
            return
        uid, now = interaction.user.id, self.clock()
        wait = self._last.get(uid, -PINATA_SWING_COOLDOWN_S) + PINATA_SWING_COOLDOWN_S - now
        if wait > 0:
            await interaction.response.send_message(f"Catch your breath: swing again in {int(wait) + 1}s.", ephemeral=True)
            return
        # Everything up to here and the hit itself happen with no await, so two presses can't land the same hit.
        self._last[uid] = now
        self.guild_id = interaction.guild_id
        self.swings[uid] = self.swings.get(uid, 0) + 1
        self.hp -= 1
        if self.hp > 0:
            await interaction.response.edit_message(embed=pinata_embed(self.hp, len(self.swings)), view=self)
            return
        self._close()
        await interaction.response.defer()
        embed = await self._pay_out(final=uid)
        await interaction.edit_original_response(embed=embed, view=None)

    def _close(self) -> None:
        self.burst = True
        self.stop()
        if self.cog._open is self:
            self.cog._open = None

    async def _pay_out(self, final: Optional[int]) -> discord.Embed:
        players = len(self.swings)
        share = pinata_share(players)
        awards = {
            uid: (share + (PINATA_FINAL_BONUS if uid == final else 0), hits) for uid, hits in self.swings.items()
        }
        await self.cog.bot.db.candy_pinata_pay(self.guild_id, awards)
        names = ", ".join(f"<@{uid}>" for uid in list(self.swings)[:30])
        if players > 30:
            names += f" and {players - 30} more"
        text = f"**{players}** player(s) get **{share:,}** candy each: {names}"
        if final is not None:
            text += f"\n<@{final}> landed the final hit: **+{PINATA_FINAL_BONUS:,}**"
        return discord.Embed(title="The piñata burst!", description=text, colour=_GREEN)

    async def on_timeout(self) -> None:
        if self.burst:
            return
        self._close()
        if self.swings:
            embed = await self._pay_out(final=None)
        else:
            embed = discord.Embed(title="The piñata floated away", description="Nobody swung at it.", colour=_RED)
        if self.message is not None:
            try:
                await self.message.edit(embed=embed, view=None)
            except discord.HTTPException:
                pass


class CandyPartyCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._open: Optional[_PinataView] = None
        self._last_channel: Optional[int] = None

    async def cog_load(self):
        if self.bot.cfg.CANDY_DROP_CHANNEL_IDS:
            self._loop.start()

    async def cog_unload(self):
        self._loop.cancel()

    # ------------------------------------------------------------------ the piñata

    async def drop_pinata(self, channel) -> bool:
        view = _PinataView(self)
        try:
            view.message = await channel.send(embed=pinata_embed(view.hp, 0), view=view)
        except discord.HTTPException:
            log.warning("Could not post the piñata", exc_info=True)
            return False
        self._open = view
        return True

    async def run_check(self, rng: random.Random | None = None) -> bool:
        """Maybe drop a piñata (never while one is still up). True if one was posted."""
        cfg = self.bot.cfg
        if not cfg.CANDY_DROP_CHANNEL_IDS or self._open is not None:
            return False
        if (rng or random).random() >= pinata_chance():
            return False
        from .candy import CandyCog
        cid = CandyCog._pick_drop_channel(cfg.CANDY_DROP_CHANNEL_IDS, self._last_channel)
        channel = self.bot.get_channel(cid)
        if channel is None:
            return False
        self._last_channel = cid
        return await self.drop_pinata(channel)

    @tasks.loop(minutes=CHECK_EVERY_MINUTES)
    async def _loop(self):
        try:
            await self.run_check()
        except Exception:
            log.exception("Piñata check failed")

    @_loop.before_loop
    async def _before_loop(self):
        await self.bot.wait_until_ready()

    @commands.hybrid_command(name="pinatadrop", description="(Server managers) Drop a Candy Piñata right now.")
    @app_commands.describe(channel="Where to drop it (default: this channel)")
    @app_commands.default_permissions(manage_guild=True)
    @commands.guild_only()
    async def pinatadrop(self, ctx: commands.Context, channel: Optional[discord.TextChannel] = None):
        if not ctx.author.guild_permissions.manage_guild:
            await ctx.send("Only server managers can use this command.", ephemeral=True)
            return
        target = channel or ctx.channel
        if await self.drop_pinata(target):
            where = "here" if target == ctx.channel else target.mention
            await ctx.send(f"Dropped {where}.", ephemeral=True)
        else:
            await ctx.send(f"I couldn't post in {target.mention}. Check that I can send messages there.", ephemeral=True)

    # ------------------------------------------------------------------ the jar

    @property
    def jar_goal(self) -> int:
        return getattr(self.bot.cfg, "CANDY_JAR_GOAL", JAR_GOAL_DEFAULT)

    @commands.hybrid_command(name="jar", description="The server's Candy Jar: fill it together to start a Sugar Rush.")
    @app_commands.describe(amount="Candy to put in (leave empty to see the jar)")
    @commands.guild_only()
    async def jar(self, ctx: commands.Context, amount: Optional[commands.Range[int, 1, MAX_AMOUNT]] = None):
        candy = self.bot.get_cog("CandyCog")
        if candy is not None and not await candy._gate(ctx):
            return
        db, g, u, goal = self.bot.db, ctx.guild.id, ctx.author.id, self.jar_goal
        if amount is None:
            held, rush_until, fills = await db.candy_jar_get(g)
            lines = [
                f"`{_bar(held, goal, 20)}` **{held:,}** / **{goal:,}** candy",
                f"Fill it to start a **Sugar Rush**: `/work` and `/daily` pay double for everyone for {SUGAR_RUSH_MINUTES} minutes.",
                "Add to it with `/jar <amount>`.",
            ]
            if rush_until > now_ts():
                lines.append(f"**Sugar Rush is on** until <t:{rush_until}:R>!")
            embed = discord.Embed(title="Candy Jar", description="\n".join(lines), colour=_BLUE)
            embed.set_footer(text=f"Filled {fills} time(s) so far")
            await ctx.send(embed=embed)
            return

        status, given, held, rush_until = await db.candy_jar_donate(
            g, u, amount, goal=goal, rush_seconds=SUGAR_RUSH_MINUTES * 60, now=now_ts()
        )
        if status == "funds":
            await ctx.send("You don't have that much candy.", ephemeral=True)
            return
        if status == "filled":
            embed = discord.Embed(
                title="SUGAR RUSH!",
                description=(
                    f"{ctx.author.mention} poured in the last **{given:,}** candy and filled the jar!\n\n"
                    f"**`/work` and `/daily` pay double for everyone** until <t:{rush_until}:R>. Go!"
                ),
                colour=_GOLD,
            )
        else:
            embed = discord.Embed(
                title="Candy Jar",
                description=(
                    f"{ctx.author.mention} put in **{given:,}** candy.\n"
                    f"`{_bar(held, goal, 20)}` **{held:,}** / **{goal:,}**"
                ),
                colour=_GREEN,
            )
        await ctx.send(embed=embed, allowed_mentions=_SAFE_MENTIONS)


async def setup(bot):
    await bot.add_cog(CandyPartyCog(bot))
