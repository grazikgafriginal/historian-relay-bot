"""/blackjack: a hand of blackjack against the bot's dealer, played with buttons on a drawn table.

The money is handled in three atomic steps so nothing can be lost or paid twice (see the candy_bj_* methods in db.py):
  start    the stake is taken from the balance and recorded as an open hand, in one transaction
  extra    a double down or a split takes more stake the same way (only if affordable), growing the same open hand
  settle   the hand's row is deleted and the payout credited in one transaction, so a round pays exactly once

The result is decided and paid *before* the dealer's cards are animated onto the table, so a failed message edit or a
crash during the animation can't affect anyone's candy. Hands that are still open when the bot restarts are refunded.
Rules and the state of the table (hands, splitting, turn order, dealer) are in utils/blackjack.py; this file is the Discord and
money side of it.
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

from historian_relay_bot.utils.candy_text import need_more
from historian_relay_bot.utils.blackjack import (
    NATURAL_LABEL,
    Card,
    Result,
    Round,
    hand_value,
    is_blackjack,
    new_shoe,
)

from .blackjack_art import table_attachment

log = logging.getLogger("historian_relay.blackjack")

# --- Tunables (module-level so tests can shrink the timers) ---
IDLE_TIMEOUT_S = 60  # no button pressed for this long: the hand stands automatically
DEAL_DELAY_S = 1.0  # pause between the dealer's cards
MIN_BET = 10
MAX_BET = 10**15  # no betting limit but your balance; this is just a technical ceiling (see candy.MAX_BET)

_BLUE = discord.Colour.blue()
_GREEN = discord.Colour.green()
_RED = discord.Colour.red()
_GOLD = discord.Colour.gold()
_GREY = discord.Colour.light_grey()

# outcome -> (banner on the table, embed colour, headline)
_LOOKS = {
    "blackjack": ("BLACKJACK!", _GOLD, f"**Blackjack!** Pays {NATURAL_LABEL.replace(' to ', ':')}"),
    "win": ("WIN", _GREEN, "**You win!**"),
    "push": ("PUSH", _GREY, "**Push.** Your stake is returned"),
    "lose": ("LOSE", _RED, "**The dealer wins.**"),
    "bust": ("BUST", _RED, "**Bust!**"),
}


def _cards(cards: list[Card]) -> str:
    return " ".join(f"`{c}`" for c in cards)


def _total(cards: list[Card]) -> str:
    total, soft = hand_value(cards)
    return f"**{total}**" + (" (soft)" if soft and total != 21 else "")


def _hand_line(result: Result, dealer_total: int) -> str:
    """One line describing how a single hand ended (used when there are two hands)."""
    if result.outcome == "bust":
        return f"Bust. Lost **{result.stake:,}**"
    if result.outcome == "lose":
        return f"Dealer's **{dealer_total}** wins. Lost **{result.stake:,}**"
    if result.outcome == "push":
        return "Push. Stake returned"
    return f"Won **{result.profit:,}**" + (" (dealer bust)" if dealer_total > 21 else "")


class _GameView(discord.ui.View):
    """Hit / Stand, plus Double Down and Split while they are allowed."""

    def __init__(self, game: "BlackjackGame"):
        super().__init__(timeout=None)  # the game runs its own idle timer
        self.game = game
        rnd, hand = game.round, game.round.current
        hit = discord.ui.Button(label="Hit", emoji="➕", style=discord.ButtonStyle.primary)
        stand = discord.ui.Button(label="Stand", emoji="✋", style=discord.ButtonStyle.secondary)
        hit.callback, stand.callback = game.on_hit, game.on_stand
        self.add_item(hit)
        self.add_item(stand)
        if rnd.can_double():
            double = discord.ui.Button(label=f"Double Down (+{hand.stake:,})", emoji="💰", style=discord.ButtonStyle.success)
            double.callback = game.on_double
            self.add_item(double)
        if rnd.can_split():
            split = discord.ui.Button(label=f"Split (+{hand.stake:,})", emoji="✂️", style=discord.ButtonStyle.success)
            split.callback = game.on_split
            self.add_item(split)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.game.user.id:
            await interaction.response.send_message("This isn't your hand. Start your own with `/bj`.", ephemeral=True)
            return False
        return True


class BlackjackGame:
    """One round, from the deal to the payout: the table state (Round) plus the money and the Discord message."""

    def __init__(self, cog: "BlackjackCog", ctx: commands.Context, user: discord.Member, stake: int):
        self.cog, self.db = cog, cog.bot.db
        self.guild_id = ctx.guild.id
        self.user = user
        self.hand_id = uuid.uuid4().hex
        self.round = Round(cog.make_shoe(), stake)
        self.done = False
        self.message: Optional[discord.Message] = None
        self.lock = asyncio.Lock()
        self._deadline = 0.0
        self._idle_task: Optional[asyncio.Task] = None

    # ------------------------------------------------------------------ display

    def _render(self, dealer: list[Card], *, hide_hole: bool, banners: list[str], active: Optional[int]) -> Optional[discord.File]:
        try:
            return table_attachment([h.cards for h in self.round.hands], dealer, hide_hole=hide_hole, banners=banners, active=active)
        except Exception:  # a drawing problem must never cost anyone a hand: fall back to the text-only card display
            log.exception("Could not draw the blackjack table")
            return None

    def _payload(
        self, *, dealer: Optional[list[Card]] = None, hide_hole: bool = True, results: Optional[list[Result]] = None,
        footer: str = "", live: bool = False,
    ) -> dict:
        rnd = self.round
        hands = rnd.hands
        split = len(hands) > 1
        dealer = rnd.dealer if dealer is None else dealer
        dealer_total = hand_value(dealer)[0]

        banners: list[str] = []
        colour = _BLUE
        result_field: Optional[str] = None
        if results:
            if not split:
                result = results[0]
                banner, colour, headline = _LOOKS[result.outcome]
                if result.outcome == "bust":
                    detail = f"You lose **{result.stake:,}** candy."
                elif result.outcome == "lose":
                    detail = f"Dealer has **{dealer_total}**. You lose **{result.stake:,}** candy."
                elif result.outcome == "push":
                    detail = f"Both on **{dealer_total}**." if not is_blackjack(hands[0].cards) else "Both have blackjack."
                else:
                    detail = f"You win **{result.profit:,}** candy."
                    if result.outcome == "win" and dealer_total > 21:
                        banner, headline = "DEALER BUST", "**Dealer busts, you win!**"
                banners = [banner]
                result_field = f"{headline}\n{detail}"
            else:
                net = sum(r.profit for r in results)
                colour = _GREEN if net > 0 else _RED if net < 0 else _GREY
                banners = [_LOOKS[r.outcome][0] for r in results]
                verdict = f"**Net {net:+,}** candy" if net else "**Even**: nothing won or lost"
                result_field = "\n".join([f"Hand {i + 1}: {_hand_line(r, dealer_total)}" for i, r in enumerate(results)] + [verdict])

        embed = discord.Embed(title="Blackjack", colour=colour)
        total_stake = rnd.total_stake
        if split:
            bet = f"**{total_stake:,}** candy over {len(hands)} hands"
        else:
            bet = f"**{total_stake:,}** candy" + (" (doubled)" if hands[0].doubled else "")
        embed.description = f"{self.user.mention} is playing for {bet}"
        art = self._render(dealer, hide_hole=hide_hole, banners=banners, active=rnd.active if live else None)
        if art is None:
            # No picture (drawing failed): the cards go in the embed as text. With the table image they would only repeat it.
            embed.add_field(
                name="Dealer",
                value=f"{_cards(dealer[:1])} `??`" if hide_hole else f"{_cards(dealer)} · {_total(dealer)}",
            )
            if not split:
                embed.add_field(name="You", value=f"{_cards(hands[0].cards)} · {_total(hands[0].cards)}")
            else:
                for i, h in enumerate(hands):
                    marker = " ▶" if live and rnd.active == i else ""
                    note = " (doubled)" if h.doubled else ""
                    embed.add_field(name=f"Hand {i + 1}{marker}", value=f"{_cards(h.cards)} · {_total(h.cards)}{note}")
        if result_field:
            embed.add_field(name="Result", value=result_field, inline=False)
        elif live:
            hint = "Hit, Stand" + (", Double Down" if rnd.can_double() else "") + (" or Split" if rnd.can_split() else "")
            embed.set_footer(text=f"{hint} · {IDLE_TIMEOUT_S}s to decide")
        if footer:
            embed.set_footer(text=footer)

        payload: dict = {"embed": embed, "view": _GameView(self) if live else None}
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
        """Post the dealt table, and either hand control to the buttons or finish straight away on a natural."""
        payload = self._payload(live=not self.round.over)
        send = {"embed": payload["embed"], "view": payload["view"]}
        if "attachments" in payload:
            send["file"] = payload["attachments"][0]
        self.message = await ctx.send(**send)
        self._touch()
        if self.round.over:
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
        rnd = self.round
        try:
            drawn = rnd.play_dealer()  # anything unfinished stands, then the dealer draws if it needs to
            results = rnd.results()
            payout = sum(r.payout for r in results)

            # Money first: settle (exactly once) before any cosmetic work.
            natural = len(results) == 1 and results[0].outcome == "blackjack"
            settled = await self.db.candy_bj_settle(self.hand_id, payout, natural=natural)
            balance = (await self.db.candy_get(self.guild_id, self.user.id))["candy"]
            if settled is not None and settled != rnd.total_stake:  # can't happen; if it ever does, someone needs to see it
                log.error("Blackjack stake mismatch: recorded %s, table %s", settled, rnd.total_stake)
            note = "Out of time, so you stood automatically. " if auto else ""
            stake0 = rnd.opening_stake
            again = f" · again: /bj {stake0}" if balance >= stake0 else ""   # the same bet, ready to retype
            if settled is None:  # the hand was refunded behind our back (e.g. the bot was shutting down)
                await self._edit(**self._payload(
                    hide_hole=False, footer=f"This hand was cancelled and your stake was returned. Balance: {balance:,} candy"))
                return

            # The reveal: hole card first, then each card the dealer draws, then the verdict.
            base = rnd.dealer[: len(rnd.dealer) - len(drawn)]
            await self._edit(**self._payload(dealer=base, hide_hole=False, footer=note))
            for i in range(1, len(drawn) + 1):
                await asyncio.sleep(DEAL_DELAY_S)
                await self._edit(**self._payload(dealer=base + drawn[:i], hide_hole=False, footer=note))
            if drawn or auto:
                await asyncio.sleep(DEAL_DELAY_S / 2)
            await self._edit(**self._payload(hide_hole=False, results=results, footer=f"{note}Balance: {balance:,} candy{again}"))
        finally:
            self.cog.forget(self)

    async def _continue(self) -> None:
        """After a move: on to the next hand, or the dealer's turn if the player is done."""
        self._touch()
        if self.round.over:
            await self._finish()
        else:
            await self._edit(**self._payload(live=True))

    # ------------------------------------------------------------------ button handlers

    async def _too_late(self, interaction: discord.Interaction) -> None:
        await interaction.followup.send("This hand is already finished.", ephemeral=True)

    # Every handler acknowledges the click FIRST, before waiting for the table lock or touching the database. Discord gives
    # three seconds to answer; a click that queued behind the dealer's animation (which holds the lock) used to miss that
    # window and showed "The application did not respond". Replies after the acknowledgement go out as follow-ups.

    async def on_hit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        async with self.lock:
            if self.done:
                return await self._too_late(interaction)
            self.round.hit()
            await self._continue()

    async def on_stand(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        async with self.lock:
            if self.done:
                return await self._too_late(interaction)
            self.round.stand()
            await self._continue()

    async def on_double(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        async with self.lock:
            if self.done:
                return await self._too_late(interaction)
            if not self.round.can_double():
                return await interaction.followup.send("You can only double down on the first move of a hand.", ephemeral=True)
            cost = self.round.current.stake  # the extra stake equals this hand's stake
            if await self.db.candy_bj_add_stake(self.hand_id, cost) is None:
                have = int((await self.db.candy_get(self.guild_id, self.user.id))["candy"])
                return await interaction.followup.send(need_more(have, cost, "to double down"), ephemeral=True)
            self.round.double()  # exactly one more card, then this hand stands
            await self._continue()

    async def on_split(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        async with self.lock:
            if self.done:
                return await self._too_late(interaction)
            if not self.round.can_split():
                return await interaction.followup.send(
                    "You can only split a pair on your first move, and only once.", ephemeral=True)
            cost = self.round.current.stake  # the second hand gets a stake equal to the first
            if await self.db.candy_bj_add_stake(self.hand_id, cost) is None:
                have = int((await self.db.candy_get(self.guild_id, self.user.id))["candy"])
                return await interaction.followup.send(need_more(have, cost, "to split"), ephemeral=True)
            self.round.split()
            await self._continue()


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
        name="bj", aliases=["blackjack"], description=f"Play a hand of blackjack against the dealer. Blackjack pays {NATURAL_LABEL.replace(' to ', ':')}!"
    )
    @app_commands.describe(bet=f"Candy to bet (at least {MIN_BET:,}; no maximum)")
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
                have = int((await self.bot.db.candy_get(ctx.guild.id, ctx.author.id))["candy"])
                return await ctx.send(need_more(have, bet, "to bet that much"), ephemeral=True)
            self._games[game.hand_id] = game
            await game.start(ctx)
        except BaseException:
            await self.bot.db.candy_bj_refund(game.hand_id)  # never keep a stake for a hand nobody can play
            self.forget(game)
            raise


async def setup(bot):
    await bot.add_cog(BlackjackCog(bot))
