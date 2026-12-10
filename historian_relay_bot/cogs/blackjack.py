"""/blackjack: a hand of blackjack against the bot's dealer, played with buttons on a drawn table.

The money is handled in three atomic steps so nothing can be lost or paid twice (see the candy_bj_* methods in db.py):
  start    the stake is taken from the balance and recorded as an open hand, in one transaction
  double   a second, equal stake is taken the same way (only on the first move, only if affordable)
  settle   the hand's row is deleted and the payout credited in one transaction, so a hand pays exactly once

The result is decided and paid *before* the dealer's cards are animated onto the table, so a failed message edit or a
crash during the animation can't affect anyone's candy. Hands that are still open when the bot restarts are refunded.
Rules are in utils/blackjack.py.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
import uuid
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from historian_relay_bot.utils.blackjack import (
    Card,
    Result,
    hand_value,
    is_blackjack,
    new_shoe,
    play_dealer,
    resolve,
)

from .blackjack_art import table_attachment

log = logging.getLogger("historian_relay.blackjack")

# --- Tunables (module-level so tests can shrink the timers) ---
IDLE_TIMEOUT_S = 60  # no button pressed for this long: the hand stands automatically
DEAL_DELAY_S = 1.0  # pause between the dealer's cards
MIN_BET = 10
MAX_BET = 100_000  # a single hand can't swing the economy

_BLUE = discord.Colour.blue()
_GREEN = discord.Colour.green()
_RED = discord.Colour.red()
_GOLD = discord.Colour.gold()
_GREY = discord.Colour.light_grey()

# outcome -> (banner on the table, embed colour, headline)
_LOOKS = {
    "blackjack": ("BLACKJACK!", _GOLD, "🃏 **Blackjack!** Pays 3:2"),
    "win": ("WIN", _GREEN, "🏆 **You win!**"),
    "push": ("PUSH", _GREY, "🤝 **Push.** Your stake is returned"),
    "lose": ("LOSE", _RED, "💸 **The dealer wins.**"),
    "bust": ("BUST", _RED, "💥 **Bust!**"),
}


def _cards(cards: list[Card]) -> str:
    return " ".join(f"`{c}`" for c in cards)


def _total(cards: list[Card]) -> str:
    total, soft = hand_value(cards)
    return f"**{total}**" + (" (soft)" if soft and total != 21 else "")


class _GameView(discord.ui.View):
    """Hit / Stand / Double Down. Double only exists on the first move."""

    def __init__(self, game: "BlackjackGame"):
        super().__init__(timeout=None)  # the game runs its own idle timer
        self.game = game
        hit = discord.ui.Button(label="Hit", emoji="➕", style=discord.ButtonStyle.primary)
        stand = discord.ui.Button(label="Stand", emoji="✋", style=discord.ButtonStyle.secondary)
        hit.callback, stand.callback = game.on_hit, game.on_stand
        self.add_item(hit)
        self.add_item(stand)
        if len(game.player) == 2:
            double = discord.ui.Button(label=f"Double Down (+{game.stake:,})", emoji="💰", style=discord.ButtonStyle.success)
            double.callback = game.on_double
            self.add_item(double)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.game.user.id:
            await interaction.response.send_message("This isn't your hand. Start your own with `/blackjack`.", ephemeral=True)
            return False
        return True


class BlackjackGame:
    """One hand, from the deal to the payout."""

    def __init__(self, cog: "BlackjackCog", ctx: commands.Context, user: discord.Member, stake: int):
        self.cog, self.db = cog, cog.bot.db
        self.guild_id = ctx.guild.id
        self.user = user
        self.stake = stake
        self.hand_id = uuid.uuid4().hex
        self.shoe = cog.make_shoe()
        self.player: list[Card] = []
        self.dealer: list[Card] = []
        self.doubled = False
        self.done = False
        self.message: Optional[discord.Message] = None
        self.lock = asyncio.Lock()
        self._deadline = 0.0
        self._idle_task: Optional[asyncio.Task] = None

    # ------------------------------------------------------------------ display

    def _render(self, dealer: list[Card], *, hide_hole: bool, banner: str = "") -> Optional[discord.File]:
        try:
            return table_attachment(self.player, dealer, hide_hole=hide_hole, banner=banner)
        except Exception:  # a drawing problem must never cost anyone a hand: fall back to the text-only card display
            log.exception("Could not draw the blackjack table")
            return None

    def _payload(
        self, *, dealer: Optional[list[Card]] = None, hide_hole: bool = True, result: Optional[Result] = None,
        footer: str = "", live: bool = False,
    ) -> dict:
        dealer = self.dealer if dealer is None else dealer
        banner, colour, headline = _LOOKS[result.outcome] if result else ("", _BLUE, "")
        embed = discord.Embed(title="🃏 Blackjack", colour=colour)
        bet = f"**{self.stake:,}** 🍬" + (" (doubled)" if self.doubled else "")
        embed.description = f"{self.user.mention} is playing for {bet}"
        shown_total = f"showing **{hand_value(dealer[:1])[0]}**" if hide_hole else _total(dealer)
        embed.add_field(name="Dealer", value=f"{_cards(dealer[:1])} `??`" if hide_hole else f"{_cards(dealer)} · {shown_total}")
        embed.add_field(name="You", value=f"{_cards(self.player)} · {_total(self.player)}")
        if result:
            if result.outcome == "bust":
                detail = f"You lose **{result.stake:,}** 🍬."
            elif result.outcome == "lose":
                detail = f"Dealer has **{hand_value(dealer)[0]}**. You lose **{result.stake:,}** 🍬."
            elif result.outcome == "push":
                detail = f"Both on **{hand_value(dealer)[0]}**." if not is_blackjack(self.player) else "Both have blackjack."
            else:
                detail = f"You win **{result.profit:,}** 🍬."
                if result.outcome == "win" and hand_value(dealer)[0] > 21:
                    banner, headline = "DEALER BUST", "🏆 **Dealer busts, you win!**"
            embed.add_field(name="Result", value=f"{headline}\n{detail}", inline=False)
        elif live:
            embed.set_footer(text=f"Hit, Stand or Double Down · {IDLE_TIMEOUT_S}s to decide")
        if footer:
            embed.set_footer(text=footer)
        payload: dict = {"embed": embed, "view": _GameView(self) if live else None}
        art = self._render(dealer, hide_hole=hide_hole, banner=banner)
        if art is not None:
            embed.set_image(url="attachment://blackjack.png")
            payload["attachments"] = [art]
        return payload

    async def _edit(self, **kwargs) -> None:
        """Edit the table message; a failed edit (deleted message, rate limit) must never break the hand."""
        if self.message is None:
            return
        try:
            await self.message.edit(**kwargs)
        except discord.HTTPException:
            log.warning("Could not edit a blackjack message", exc_info=True)

    # ------------------------------------------------------------------ lifecycle

    async def start(self, ctx: commands.Context) -> None:
        """Deal, post the table, and either hand control to the buttons or finish straight away on a natural."""
        for _ in range(2):
            self.player.append(self.shoe.pop())
            self.dealer.append(self.shoe.pop())
        natural = is_blackjack(self.player) or is_blackjack(self.dealer)
        payload = self._payload(live=not natural)
        send = {"embed": payload["embed"], "view": payload["view"]}
        if "attachments" in payload:
            send["file"] = payload["attachments"][0]
        self.message = await ctx.send(**send)
        self._touch()
        if natural:
            async with self.lock:
                await self._finish()
        else:
            self._idle_task = asyncio.create_task(self._idle())

    def _touch(self) -> None:
        self._deadline = time.monotonic() + IDLE_TIMEOUT_S

    async def _idle(self) -> None:
        while True:
            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.sleep(remaining)
        async with self.lock:
            if not self.done:
                await self._finish(auto=True)

    async def _finish(self, *, auto: bool = False) -> None:
        """Play out the dealer, pay the player, then animate the result. Must be called holding self.lock."""
        self.done = True
        if self._idle_task is not None and self._idle_task is not asyncio.current_task():
            self._idle_task.cancel()
        try:
            player_total = hand_value(self.player)[0]
            natural = is_blackjack(self.player) and not self.doubled
            drawn: list[Card] = []
            if player_total <= 21 and not natural and not is_blackjack(self.dealer):
                drawn = play_dealer(self.shoe, self.dealer)
            result = resolve(self.stake, self.player, self.dealer, doubled=self.doubled)

            # Money first: settle (exactly once) before any cosmetic work.
            settled = await self.db.candy_bj_settle(self.hand_id, result.payout, natural=result.outcome == "blackjack")
            balance = (await self.db.candy_get(self.guild_id, self.user.id))["candy"]
            note = "⏱️ Out of time, so you stood automatically. " if auto else ""
            if settled is None:  # the hand was refunded behind our back (e.g. the bot was shutting down)
                await self._edit(**self._payload(
                    hide_hole=False, footer=f"This hand was cancelled and your stake was returned. Balance: {balance:,} 🍬"))
                return

            # The reveal: hole card first, then each card the dealer draws, then the verdict.
            base = self.dealer[: len(self.dealer) - len(drawn)]
            await self._edit(**self._payload(dealer=base, hide_hole=False, footer=note))
            for i in range(1, len(drawn) + 1):
                await asyncio.sleep(DEAL_DELAY_S)
                await self._edit(**self._payload(dealer=base + drawn[:i], hide_hole=False, footer=note))
            if drawn or auto:
                await asyncio.sleep(DEAL_DELAY_S / 2)
            await self._edit(**self._payload(hide_hole=False, result=result, footer=f"{note}Balance: {balance:,} 🍬"))
        finally:
            self.cog.forget(self)

    # ------------------------------------------------------------------ button handlers

    async def _too_late(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message("This hand is already finished.", ephemeral=True)

    async def on_hit(self, interaction: discord.Interaction) -> None:
        async with self.lock:
            if self.done:
                return await self._too_late(interaction)
            self.player.append(self.shoe.pop())
            await interaction.response.defer()
            self._touch()
            if hand_value(self.player)[0] >= 21:  # bust, or 21 (nothing better to do): the hand is over
                return await self._finish()
            await self._edit(**self._payload(live=True))

    async def on_stand(self, interaction: discord.Interaction) -> None:
        async with self.lock:
            if self.done:
                return await self._too_late(interaction)
            await interaction.response.defer()
            await self._finish()

    async def on_double(self, interaction: discord.Interaction) -> None:
        async with self.lock:
            if self.done:
                return await self._too_late(interaction)
            if len(self.player) != 2 or self.doubled:
                return await interaction.response.send_message("You can only double down on your first move.", ephemeral=True)
            new_stake = await self.db.candy_bj_double(self.hand_id)
            if new_stake is None:
                return await interaction.response.send_message(
                    f"You need {self.stake:,} more candy to double down.", ephemeral=True)
            self.stake, self.doubled = new_stake, True
            self.player.append(self.shoe.pop())  # exactly one more card, then the hand stands
            await interaction.response.defer()
            await self._finish()


class BlackjackCog(commands.Cog):
    """The /blackjack command and the bookkeeping around it (who is playing, refunds on restart)."""

    def __init__(self, bot):
        self.bot = bot
        self._games: dict[str, BlackjackGame] = {}
        self._busy: set[tuple[int, int]] = set()
        self._rng = random.SystemRandom()

    def make_shoe(self) -> list[Card]:
        """A fresh shuffled shoe for one hand (a method so tests can deal a rigged one)."""
        return new_shoe(self._rng)

    async def cog_load(self):
        refunded = await self.bot.db.candy_bj_refund_all()  # hands can't survive a restart: give the stakes back
        if refunded:
            log.info("Refunded %d stranded blackjack hand(s) after a restart", refunded)

    async def cog_unload(self):
        for game in list(self._games.values()):
            if game._idle_task is not None:
                game._idle_task.cancel()
        await self.bot.db.candy_bj_refund_all()
        self._games.clear()
        self._busy.clear()

    def forget(self, game: BlackjackGame) -> None:
        self._games.pop(game.hand_id, None)
        self._busy.discard((game.guild_id, game.user.id))

    @commands.hybrid_command(
        name="blackjack", description="Play a hand of blackjack against the dealer. Blackjack pays 3:2!"
    )
    @app_commands.describe(bet=f"Candy to bet ({MIN_BET:,} to {MAX_BET:,})")
    @commands.guild_only()
    async def blackjack(self, ctx: commands.Context, bet: commands.Range[int, MIN_BET, MAX_BET]):
        candy = self.bot.get_cog("CandyCog")
        if candy is not None and not await candy._gate(ctx):  # same channel rules as the rest of the candy event
            return
        key = (ctx.guild.id, ctx.author.id)
        if key in self._busy:
            return await ctx.send("You're already playing a hand. Finish it first.", ephemeral=True)
        self._busy.add(key)
        game = BlackjackGame(self, ctx, ctx.author, bet)
        try:
            if not await self.bot.db.candy_bj_start(ctx.guild.id, ctx.author.id, game.hand_id, bet):
                self._busy.discard(key)
                return await ctx.send(f"You need {bet:,} candy to bet that much.", ephemeral=True)
            self._games[game.hand_id] = game
            await game.start(ctx)
        except BaseException:
            await self.bot.db.candy_bj_refund(game.hand_id)  # never keep a stake for a hand nobody can play
            self.forget(game)
            raise


async def setup(bot):
    await bot.add_cog(BlackjackCog(bot))
