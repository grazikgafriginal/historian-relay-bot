"""/dice and /wheel: two instant candy games. Each is settled in one atomic step (see Database.candy_play) *before* the result
is shown, so a failed message can never cost or earn anyone candy. Rules and odds live in utils/candy_games.py."""
from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from historian_relay_bot.utils import candy_games as rules
from historian_relay_bot.utils.candy_text import need_more

from .candy import _BLUE, _GOLD, _GREEN, _RED, _section
from .candy_games_art import dice_attachment, wheel_attachment

log = logging.getLogger(__name__)

MIN_BET = 10
MAX_BET = 100_000
_GREY = discord.Colour.light_grey()

_DICE_LOOK = {"win": ("WIN", _GREEN), "lose": ("LOSE", _RED), "push": ("PUSH", _GREY)}


class CandyGamesCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    # Overridable in tests: the dice and the wheel.
    def roll(self) -> tuple[int, int]:
        return rules.roll_pair()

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

    @commands.hybrid_command(name="dice", description="Roll two dice against the dealer: the higher total wins. A tie returns your bet.")
    @app_commands.describe(bet=f"Candy to bet ({MIN_BET:,} to {MAX_BET:,})")
    @commands.guild_only()
    async def dice(self, ctx: commands.Context, bet: commands.Range[int, MIN_BET, MAX_BET]):
        candy = await self._gate(ctx)
        if candy is False:
            return
        mine, theirs = self.roll(), self.roll()
        outcome = rules.duel_outcome(mine, theirs)
        payout = rules.duel_payout(bet, outcome)
        balance = await self._settle(ctx, bet, payout)
        if balance is None:
            return
        banner, colour = _DICE_LOOK[outcome]
        line = {
            "win": f"You rolled **{sum(mine)}** against **{sum(theirs)}** and win **{bet:,}** candy.",
            "lose": f"You rolled **{sum(mine)}** against **{sum(theirs)}** and lose **{bet:,}** candy.",
            "push": f"Both rolled **{sum(mine)}**. Your bet of **{bet:,}** candy is returned.",
        }[outcome]
        embed = discord.Embed(title="Dice duel", description=f"{ctx.author.mention} bets **{bet:,}** candy\n{line}", colour=colour)
        await self._finish(ctx, candy, embed, dice_attachment(mine, theirs, banner), balance, await self._goals(candy, ctx))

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
        embed = discord.Embed(title="Prize wheel", description=f"{ctx.author.mention} spins for **{bet:,}** candy\n{line}", colour=colour)
        await self._finish(ctx, candy, embed, wheel_attachment(index), balance, await self._goals(candy, ctx))


async def setup(bot):
    await bot.add_cog(CandyGamesCog(bot))
