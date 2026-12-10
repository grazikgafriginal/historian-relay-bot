"""/dice and /wheel: two instant candy games. Each is settled in one atomic step (see Database.candy_play) *before* the result
is shown, so a failed message can never cost or earn anyone candy. Rules and odds live in utils/candy_games.py."""
from __future__ import annotations

import asyncio
import logging
from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

from historian_relay_bot.utils import candy_games as rules
from historian_relay_bot.utils.candy_text import need_more

from .candy import _BLUE, _GOLD, _GREEN, _RED, _section
from .candy_games_art import _wheel_gif, dice_attachment, spin_duration_s, wheel_attachment

log = logging.getLogger(__name__)

MIN_BET = 10
MAX_BET = 100_000
WHEEL_REVEAL_S: Optional[float] = None  # seconds to wait for the animation; None = its real length (tests set 0)


class CandyGamesCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    # Overridable in tests: the dice and the wheel.
    def roll(self) -> int:
        return rules.roll()

    def spin(self) -> int:
        return rules.spin()

    async def _gate(self, ctx: commands.Context):
        """The candy cog (or None if it isn't loaded) when the channel rules allow the command; False when they don't."""
        candy = self.bot.get_cog("CandyCog")
        if candy is not None and not await candy._gate(ctx):  # same channel rules as the rest of the event
            return False
        return candy

    async def _finish(self, ctx, candy, embed: discord.Embed, art: Optional[discord.File], balance: int, won_goals: list) -> None:
        if won_goals:
            _section(embed, "Goal complete!", "\n".join(f"**{x.name}** — +{x.reward:,} candy" for x in won_goals))
        embed.set_footer(text=f"Balance: {balance:,} candy")
        send = {"embed": embed}
        if art is not None:
            embed.set_image(url=f"attachment://{art.filename}")
            send["file"] = art
        await ctx.send(**send)

    async def _settle(self, ctx, bet: int, payout: int) -> Optional[int]:
        new_balance = await self.bot.db.candy_play(ctx.guild.id, ctx.author.id, stake=bet, payout=payout)
        if new_balance is None:
            have = int((await self.bot.db.candy_get(ctx.guild.id, ctx.author.id))["candy"])
            await ctx.send(need_more(have, bet, "to play that"), ephemeral=True)
        return new_balance

    async def _goals(self, candy, ctx) -> list:
        try:
            return await candy._award_goals(ctx.guild.id, ctx.author.id) if candy is not None else []
        except Exception:  # goals are a bonus; they must never get in the way of a settled game
            log.exception("Could not settle goals after a quick game")
            return []

    # ------------------------------------------------------------------ /dice

    @commands.hybrid_command(
        name="dice",
        description="Roll a 12-sided die. Bet on one number, or on rolling over or under a number. Rarer bets pay more.",
    )
    @app_commands.describe(
        bet=f"Candy to bet ({MIN_BET:,} to {MAX_BET:,})",
        mode="exact = that number · over = higher than the number · under = lower than the number",
        number="The number to bet on, 1 to 12",
    )
    @commands.guild_only()
    async def dice(
        self, ctx: commands.Context, bet: commands.Range[int, MIN_BET, MAX_BET],
        mode: Literal["exact", "over", "under"], number: commands.Range[int, 1, rules.FACES],
    ):
        candy = await self._gate(ctx)
        if candy is False:
            return
        problem = rules.bet_problem(mode, number)
        if problem:
            await ctx.send(problem, ephemeral=True)
            return
        face = self.roll()
        payout = rules.payout(bet, mode, number, face)
        balance = await self._settle(ctx, bet, payout)
        if balance is None:
            return
        winning = rules.winning_faces(mode, number)
        times = rules.multiplier_text(mode, number)
        headline = f"{mode.upper()} {number} · pays {times}"
        won = payout > 0
        banner, colour = ("WIN", _GREEN) if won else ("LOSE", _RED)
        line = (f"It rolled **{face}**: you win **{payout - bet:,}** candy." if won
                else f"It rolled **{face}**: you lose **{bet:,}** candy.")
        embed = discord.Embed(
            title="Dice",
            description=f"{ctx.author.mention} bets **{bet:,}** candy on **{mode} {number}** (pays **{times}**)\n{line}",
            colour=colour,
        )
        await self._finish(ctx, candy, embed, dice_attachment(face, winning, headline, banner), balance, await self._goals(candy, ctx))

    # ------------------------------------------------------------------ /wheel

    @commands.hybrid_command(name="wheel", description="Spin the prize wheel: from nothing back up to 10 times your bet.")
    @app_commands.describe(bet=f"Candy to bet ({MIN_BET:,} to {MAX_BET:,})")
    @commands.guild_only()
    async def wheel(self, ctx: commands.Context, bet: commands.Range[int, MIN_BET, MAX_BET]):
        candy = await self._gate(ctx)
        if candy is False:
            return
        index = self.spin()
        payout = rules.wheel_payout(bet, index)
        balance = await self._settle(ctx, bet, payout)
        if balance is None:
            return
        label = rules.multiple_label(rules.WHEEL[index])
        if payout > bet:
            colour, line = (_GOLD if float(rules.WHEEL[index]) >= 10 else _GREEN), f"**{label}**: you win **{payout - bet:,}** candy."
        elif payout == bet:
            colour, line = _BLUE, f"**{label}**: you get your **{bet:,}** candy back."
        elif payout > 0:
            colour, line = _RED, f"**{label}**: you get **{payout:,}** back and lose **{bet - payout:,}** candy."
        else:
            colour, line = _RED, f"**{label}**: you lose **{bet:,}** candy."
        spins = f"{ctx.author.mention} spins for **{bet:,}** candy"
        final = discord.Embed(title="Prize wheel", description=f"{spins}\n{line}", colour=colour)

        # The game is already settled. The picture is an animated GIF that spins and stops on the result, so the message first
        # goes out without the result (otherwise the text would give it away) and is edited once the wheel has stopped.
        art = await self._wheel_art(index)
        if art.filename != "wheel.gif":      # no animation available: just show the result straight away
            await self._finish(ctx, candy, final, art, balance, await self._goals(candy, ctx))
            return
        pending = discord.Embed(title="Prize wheel", description=f"{spins}\nThe wheel is spinning…", colour=_BLUE)
        pending.set_image(url="attachment://wheel.gif")
        message = await ctx.send(embed=pending, file=art)
        won_goals = await self._goals(candy, ctx)
        await asyncio.sleep(WHEEL_REVEAL_S if WHEEL_REVEAL_S is not None else spin_duration_s() + 0.4)
        if won_goals:
            _section(final, "Goal complete!", "\n".join(f"**{x.name}** — +{x.reward:,} candy" for x in won_goals))
        final.set_footer(text=f"Balance: {balance:,} candy")
        final.set_image(url="attachment://wheel.gif")
        try:
            await message.edit(embed=final)
        except (discord.HTTPException, AttributeError):
            log.warning("Could not reveal the wheel result by editing; sending it as a new message", exc_info=True)
            await ctx.send(embed=final)

    async def _wheel_art(self, index: int) -> discord.File:
        """The spinning GIF, built off the event loop (encoding takes a few tenths of a second, then it is cached per slice).
        Falls back to the still picture if the animation can't be made."""
        try:
            await asyncio.to_thread(_wheel_gif, index)
            return wheel_attachment(index)
        except Exception:
            log.exception("Could not build the wheel animation")
            return wheel_attachment(index, animated=False)


async def setup(bot):
    await bot.add_cog(CandyGamesCog(bot))
