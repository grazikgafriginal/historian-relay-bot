"""The Golden Ticket and the Mystery Crate.

**Golden Ticket**: a rare drop in the gift-drop channels. The first person to press the button gets x2 on /work, /daily and
worker pay for GOLDEN_HOURS hours (the effect is read in cogs/candy.py and db.candy_pay_workers). Only one ticket is on the
board at a time and a player can't hold two at once. Server managers can drop one with /goldendrop.

**Mystery Crate** (/crate): pay CRATE_PRICE for a random prize, at most CRATE_MAX_PER_DAY a day. The table is tuned so the
average prize is a bit under the price (see CRATE_PRIZES), so it is a candy sink with the odd big win.
"""
from __future__ import annotations

import logging
import random
from dataclasses import dataclass
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from historian_relay_bot.db import now_ts

from .candy import MAX_WORKERS, SECRET_CARD_NAME, _GOLD, _GREEN, _RED, _SAFE_MENTIONS, _utc_day

log = logging.getLogger(__name__)

GOLDEN_HOURS = 24
GOLDEN_MEAN_DAYS = 3                 # on average one ticket every this many days
CHECK_EVERY_MINUTES = 10
CLAIM_TIMEOUT_S = 3600               # an unclaimed ticket is gone after this long

CRATE_PRICE = 1000
CRATE_MAX_PER_DAY = 10


@dataclass(frozen=True)
class Prize:
    weight: int          # out of TOTAL_WEIGHT
    kind: str            # "candy" | "worker" | "card"
    amount: int
    label: str


CRATE_PRIZES = (
    Prize(440, "candy", 300, "A few crumbs"),
    Prize(300, "candy", 700, "A small bag of candy"),
    Prize(150, "candy", 1_500, "A big bag of candy"),
    Prize(50, "candy", 3_500, "A treasure chest"),
    Prize(10, "candy", 10_000, "JACKPOT"),
    Prize(25, "worker", 1, "A free worker"),
    Prize(25, "card", 1, f"A {SECRET_CARD_NAME} card"),
)
TOTAL_WEIGHT = sum(p.weight for p in CRATE_PRIZES)
CARD_FALLBACK_CANDY = 1_500          # a card prize pays this instead if the player already holds one


def roll_prize(rng: random.Random | None = None) -> Prize:
    r = (rng or random).randrange(TOTAL_WEIGHT)
    for p in CRATE_PRIZES:
        if r < p.weight:
            return p
        r -= p.weight
    return CRATE_PRIZES[-1]       # unreachable


def golden_drop_chance() -> float:
    """Chance per check, so a ticket appears about every GOLDEN_MEAN_DAYS days."""
    return CHECK_EVERY_MINUTES / (GOLDEN_MEAN_DAYS * 24 * 60)


class _TicketView(discord.ui.View):
    def __init__(self, cog: "CandyGoldenCog"):
        super().__init__(timeout=CLAIM_TIMEOUT_S)
        self.cog = cog
        self.claimed = False
        self.message: Optional[discord.Message] = None

    @discord.ui.button(label="Grab it", style=discord.ButtonStyle.success)
    async def grab(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.claimed:
            await interaction.response.send_message("Too late, somebody already grabbed it!", ephemeral=True)
            return
        self.claimed = True  # before any await: the first press wins
        until = now_ts() + GOLDEN_HOURS * 3600
        try:
            given = await self.cog.bot.db.candy_golden_grant(interaction.guild_id, interaction.user.id, until)
        except Exception:
            self.claimed = False
            raise
        if not given:
            self.claimed = False
            await interaction.response.send_message(
                "You already have a Golden Ticket running. Wait until it ends, then grab the next one.", ephemeral=True
            )
            return
        self.stop()
        self.cog._open = None
        embed = discord.Embed(
            title="Golden Ticket claimed!",
            description=(
                f"{interaction.user.mention} grabbed it! Their **work, daily and worker income is doubled** until <t:{until}:R>."
            ),
            colour=_GOLD,
        )
        await interaction.response.edit_message(embed=embed, view=None)

    async def on_timeout(self) -> None:
        if self.cog._open is self:
            self.cog._open = None
        if self.claimed or self.message is None:
            return
        embed = discord.Embed(title="The Golden Ticket vanished", description="Nobody grabbed it in time.", colour=_RED)
        try:
            await self.message.edit(embed=embed, view=None)
        except discord.HTTPException:
            pass


def ticket_embed() -> discord.Embed:
    return discord.Embed(
        title="A Golden Ticket has appeared!",
        description=(
            f"Be the first to press the button. The winner's **work, daily and worker income is doubled for {GOLDEN_HOURS} hours**. "
            "These are rare."
        ),
        colour=_GOLD,
    )


class CandyGoldenCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._open: Optional[_TicketView] = None
        self._last_channel: Optional[int] = None

    async def cog_load(self):
        if self.bot.cfg.CANDY_DROP_CHANNEL_IDS:
            self._loop.start()

    async def cog_unload(self):
        self._loop.cancel()

    # ------------------------------------------------------------------ the ticket drop

    async def drop_ticket(self, channel) -> bool:
        view = _TicketView(self)
        try:
            view.message = await channel.send(embed=ticket_embed(), view=view)
        except discord.HTTPException:
            log.warning("Could not post the Golden Ticket", exc_info=True)
            return False
        self._open = view
        return True

    async def run_check(self, rng: random.Random | None = None) -> bool:
        """Maybe drop a ticket (never while one is still unclaimed). True if one was posted."""
        cfg = self.bot.cfg
        if not cfg.CANDY_DROP_CHANNEL_IDS or self._open is not None:
            return False
        if (rng or random).random() >= golden_drop_chance():
            return False
        from .candy import CandyCog
        cid = CandyCog._pick_drop_channel(cfg.CANDY_DROP_CHANNEL_IDS, self._last_channel)
        channel = self.bot.get_channel(cid)
        if channel is None:
            return False
        self._last_channel = cid
        return await self.drop_ticket(channel)

    @tasks.loop(minutes=CHECK_EVERY_MINUTES)
    async def _loop(self):
        try:
            await self.run_check()
        except Exception:
            log.exception("Golden Ticket check failed")

    @_loop.before_loop
    async def _before_loop(self):
        await self.bot.wait_until_ready()

    @commands.hybrid_command(name="goldendrop", description="(Server managers) Drop a Golden Ticket right now.")
    @app_commands.describe(channel="Where to drop it (default: this channel)")
    @app_commands.default_permissions(manage_guild=True)
    @commands.guild_only()
    async def goldendrop(self, ctx: commands.Context, channel: Optional[discord.TextChannel] = None):
        if not ctx.author.guild_permissions.manage_guild:
            await ctx.send("Only server managers can use this command.", ephemeral=True)
            return
        target = channel or ctx.channel
        if await self.drop_ticket(target):
            where = "here" if target == ctx.channel else target.mention
            await ctx.send(f"Dropped {where}.", ephemeral=True)
        else:
            await ctx.send(f"I couldn't post in {target.mention}. Check that I can send messages there.", ephemeral=True)

    # ------------------------------------------------------------------ the crate

    @commands.hybrid_command(name="crate", aliases=["mystery"], description=f"Open a Mystery Crate for {CRATE_PRICE:,} candy.")
    @commands.guild_only()
    async def crate(self, ctx: commands.Context):
        candy = self.bot.get_cog("CandyCog")
        if candy is not None and not await candy._gate(ctx):
            return
        db, g, u = self.bot.db, ctx.guild.id, ctx.author.id
        status = await db.candy_crate_buy(g, u, price=CRATE_PRICE, day=_utc_day(now_ts()), max_per_day=CRATE_MAX_PER_DAY)
        if status == "funds":
            await ctx.send(f"A crate costs **{CRATE_PRICE:,}** candy and you don't have enough.", ephemeral=True)
            return
        if status == "limit":
            await ctx.send(f"You've opened {CRATE_MAX_PER_DAY} crates today. Come back tomorrow (UTC).", ephemeral=True)
            return
        prize = roll_prize()
        text, colour = await self._award(g, u, prize)
        embed = discord.Embed(title=f"Mystery Crate: {prize.label}", description=f"{ctx.author.mention} {text}", colour=colour)
        embed.set_footer(text=f"Crates cost {CRATE_PRICE:,} candy · up to {CRATE_MAX_PER_DAY} a day")
        await ctx.send(embed=embed, allowed_mentions=_SAFE_MENTIONS)

    async def _award(self, g: int, u: int, prize: Prize) -> tuple[str, discord.Colour]:
        db = self.bot.db
        if prize.kind == "worker":
            await db.candy_grant_workers(g, u, prize.amount, max_workers=MAX_WORKERS)
            return "got **1 free worker**!", _GOLD
        if prize.kind == "card":
            if await db.candy_secret_add(g, u, 1):
                return f"got a **{SECRET_CARD_NAME} card**! Use it with `/secret @member`.", _GOLD
            await db.candy_update(g, u, candy=CARD_FALLBACK_CANDY)
            return (
                f"found a {SECRET_CARD_NAME} card, but you already hold one, so it turned into **{CARD_FALLBACK_CANDY:,}** candy.",
                _GOLD,
            )
        await db.candy_update(g, u, candy=prize.amount)
        net = prize.amount - CRATE_PRICE
        colour = _GOLD if prize.amount >= 3_500 else (_GREEN if net >= 0 else _RED)
        return f"won **{prize.amount:,}** candy ({net:+,}).", colour


async def setup(bot):
    await bot.add_cog(CandyGoldenCog(bot))
