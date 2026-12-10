"""/rps: rock-paper-scissors duels for candy, with spectator betting.

Flow of one match (see RPSMatch.run):

  lobby    A player posts a challenge (open to anyone, or aimed at one member) and their stake is escrowed.
           Another member accepts and matches the stake.
  betting  For BET_WINDOW_S seconds spectators can bet on either player with the buttons. Bets are escrowed
           immediately, and betting closes before the first throw, so nobody can bet on a known result.
  playing  Best of 3: first to WINS_NEEDED round wins. Each round both players secretly pick with buttons (only
           you see your own pick). Ties replay. A player who doesn't pick in time forfeits the match.
  settled  Payouts come out of escrow in one database transaction (see utils/rps.py for the money model).

Every candy that is staked or bet is held in the candy_rps_escrow table until the match settles or is refunded, so a
crash or restart can't lose anyone's candy: leftovers are refunded when the cog loads.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from historian_relay_bot.utils.candy_text import need_more
from historian_relay_bot.utils.rps import (
    EMOJI,
    MOVES,
    resolve_round,
    spectator_return_multiple,
)

log = logging.getLogger("historian_relay.candy_rps")

# --- Tunables (module-level so tests can shrink the timers) ---
LOBBY_TIMEOUT_S = 120  # how long an unanswered challenge stays open
BET_WINDOW_S = 15  # spectators can bet during this window, before the first throw
ROUND_TIMEOUT_S = 45  # a player who hasn't picked by then forfeits
ROUND_REVEAL_S = 3  # pause showing a round's result before the next one
# Private one-line replies to button clicks clear themselves, so a match doesn't leave a trail of "Locked in" messages.
LOCKED_TTL_S = 3
NOTICE_TTL_S = 8
WINS_NEEDED = 2  # best of 3
MAX_ROUNDS = 9  # safety net against endless ties: refund everyone
MIN_BET = 10  # per player
SPECTATOR_MIN_BET = 10
SPECTATOR_MAX_X_STAKE = 2  # a spectator can wager at most this many times the players' stake in total
FEE_PCT = 5  # removed from the economy: 5% of the duel pot and of the losing spectators' pool
PERFORMANCE_PCT = 10  # of the losing spectators' pool, to the winning player (rewards a show worth betting on)
MAX_AMOUNT = 10**15  # no betting limit but your balance; a technical ceiling only (see candy.MAX_BET)

# Moderator log (CANDY_RPS_LOG_CHANNEL_ID): matches get flagged when they look like they might be fixed.
REPEAT_PAIR_WINDOW_S = 24 * 3600  # "the same two players keep meeting" is the classic sign of a staged match...
REPEAT_PAIR_FLAG = 3  # ...so flag it once they've played this many matches within the window
BIG_POOL_FLAG_X = 5  # flag when spectators wagered at least this many times the players' stake
DEFAULT_MAX_PAIR_MATCHES = 5  # hard limit per pair per REPEAT_PAIR_WINDOW_S; CANDY_RPS_MAX_PAIR_MATCHES overrides (0 = off)
HISTORY_SHOWN = 10  # matches listed by /rpslog

_NO_MENTIONS = discord.AllowedMentions.none()
_BLUE = discord.Colour.blue()
_GREEN = discord.Colour.green()
_RED = discord.Colour.red()
_GOLD = discord.Colour.gold()


class _LobbyView(discord.ui.View):
    def __init__(self, match: "RPSMatch"):
        super().__init__(timeout=None)
        self.match = match

    @discord.ui.button(label="Accept", emoji="⚔️", style=discord.ButtonStyle.success)
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.match.on_accept(interaction)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.match.on_cancel(interaction)


class _BetModal(discord.ui.Modal):
    def __init__(self, match: "RPSMatch", side: discord.Member):
        super().__init__(title=f"Bet on {side.display_name}"[:45])
        self.match, self.side = match, side
        self.amount = discord.ui.TextInput(label="How much candy?", placeholder="e.g. 100", min_length=1, max_length=12)
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction):
        await self.match.on_bet_submit(interaction, self.side, str(self.amount.value))


class _BetView(discord.ui.View):
    def __init__(self, match: "RPSMatch"):
        super().__init__(timeout=None)
        for player in match.players:
            button = discord.ui.Button(
                label=f"Bet on {player.display_name}"[:80], emoji="🎟️", style=discord.ButtonStyle.primary
            )
            button.callback = self._make_callback(match, player)
            self.add_item(button)

    @staticmethod
    def _make_callback(match: "RPSMatch", player: discord.Member):
        async def callback(interaction: discord.Interaction):
            await match.on_bet_click(interaction, player)

        return callback


class _MoveView(discord.ui.View):
    def __init__(self, match: "RPSMatch"):
        super().__init__(timeout=None)
        for move in MOVES:
            button = discord.ui.Button(label=move.title(), emoji=EMOJI[move], style=discord.ButtonStyle.secondary)
            button.callback = self._make_callback(match, move)
            self.add_item(button)

    @staticmethod
    def _make_callback(match: "RPSMatch", move: str):
        async def callback(interaction: discord.Interaction):
            await match.on_move(interaction, move)

        return callback


class RPSMatch:
    """One duel, from challenge to payout. Everything the buttons do is a method here, which keeps it testable."""

    def __init__(self, cog: "RPSCog", ctx: commands.Context, challenger: discord.Member,
                 target: Optional[discord.Member], bet: int):
        self.cog, self.db = cog, cog.bot.db
        self.guild_id = ctx.guild.id
        self.match_id = uuid.uuid4().hex
        self.challenger, self.target, self.opponent = challenger, target, None
        self.bet = bet
        self.phase = "lobby"  # lobby -> betting -> playing -> done
        self.message: Optional[discord.Message] = None
        self.task: Optional[asyncio.Task] = None
        self._settled = False  # the winner has been paid and announced: nothing may overwrite that

        self.accepted = asyncio.Event()
        self.cancelled = False
        self._accepting = False  # set synchronously so two simultaneous accepts can't both win

        self.records: dict[int, object] = {}  # player id -> account row (for the win-rate display)
        self.bets: dict[int, tuple[int, int]] = {}  # spectator id -> (player they back, their total bet)
        self.betting_ends = 0

        self.moves: dict[int, str] = {}
        self.accepting_moves = False
        self.both_moved = asyncio.Event()
        self.scores: dict[int, int] = {}
        self.round_no = 0
        self.history: list[str] = []

    # ------------------------------------------------------------------ helpers

    @property
    def players(self) -> list[discord.Member]:
        return [self.challenger] + ([self.opponent] if self.opponent else [])

    def _is_player(self, user_id: int) -> bool:
        return any(p.id == user_id for p in self.players)

    @property
    def prize(self) -> int:
        return 2 * self.bet - 2 * self.bet * FEE_PCT // 100

    def _pool(self, player_id: int) -> int:
        return sum(total for backing, total in self.bets.values() if backing == player_id)

    def _record(self, user_id: int) -> str:
        r = self.records.get(user_id)
        if r is None:
            return "new player"
        wins, losses = r["rps_wins"], r["rps_losses"]
        if wins + losses == 0:
            return "no matches yet"
        text = f"{wins}W-{losses}L ({wins / (wins + losses):.0%})"
        return text + (f" · streak W{r['rps_streak']}" if r["rps_streak"] >= 2 else "")

    async def _edit(self, **kwargs) -> None:
        """Edit the match message; a failed edit (deleted message, rate limit) must never break the match."""
        if self.message is None:
            return
        try:
            await self.message.edit(allowed_mentions=_NO_MENTIONS, **kwargs)
        except discord.HTTPException:
            log.warning("Could not edit RPS message", exc_info=True)

    # ------------------------------------------------------------------ embeds

    def lobby_embed(self) -> discord.Embed:
        who = self.target.mention if self.target else "anyone"
        embed = discord.Embed(
            title="Rock-Paper-Scissors challenge",
            description=(
                f"{self.challenger.mention} challenges {who}\n"
                f"Best of 3 · **{self.bet:,}** candy each · winner takes **{self.prize:,}**"
            ),
            colour=_BLUE,
        )
        embed.set_footer(text=f"Open for {LOBBY_TIMEOUT_S}s · spectators can bet once it starts")
        return embed

    def betting_embed(self) -> discord.Embed:
        a, b = self.players
        pa, pb = self._pool(a.id), self._pool(b.id)
        embed = discord.Embed(
            title="Place your bets",
            description=(
                f"**{a.display_name}** vs **{b.display_name}**\n"
                f"**{self.bet:,}** candy each · winner takes **{self.prize:,}**\n"
                f"Spectator betting closes <t:{self.betting_ends}:R>"
            ),
            colour=_GOLD,
        )
        for p, mine, other in ((a, pa, pb), (b, pb, pa)):
            odds = spectator_return_multiple(mine, other, FEE_PCT, PERFORMANCE_PCT)
            returns = f"~{odds:.2f}x if they win" if mine and other else "needs bets on both sides"
            embed.add_field(name=p.display_name, value=f"{self._record(p.id)}\nBacked **{mine:,}**\n{returns}", inline=True)
        embed.set_footer(
            text=f"Backers of the winner split the losing bets (a heavy favourite pays little) · max {SPECTATOR_MAX_X_STAKE}x the stake"
        )
        return embed

    def round_embed(self, *, revealed: bool = False) -> discord.Embed:
        a, b = self.players
        score = f"**{a.display_name}** {self.scores.get(a.id, 0)} – {self.scores.get(b.id, 0)} **{b.display_name}**"
        embed = discord.Embed(title=f"Round {self.round_no} · first to {WINS_NEEDED}", colour=_BLUE)
        embed.description = score + ("\n\n" + "\n".join(self.history) if self.history else "")
        if not revealed:
            locked = [f"{p.display_name} (locked in)" if p.id in self.moves else f"{p.display_name} (waiting)" for p in (a, b)]
            embed.add_field(
                name="Choose your throw below (only you can see your pick)",
                value=" · ".join(locked) + f"\nPick within {ROUND_TIMEOUT_S}s or forfeit.",
                inline=False,
            )
        return embed

    # ------------------------------------------------------------------ moderator log

    def _log_channel(self):
        cid = getattr(getattr(self.cog.bot, "cfg", None), "CANDY_RPS_LOG_CHANNEL_ID", None)
        get_channel = getattr(self.cog.bot, "get_channel", None)
        return get_channel(cid) if cid and get_channel else None

    def _who(self, user_id) -> str:
        return f"<@{user_id}> (`{user_id}`)"  # mention for names, raw id so moderators can act on it

    def _spectator_lines(self, payouts: Optional[dict[str, int]]) -> list[str]:
        """One line per spectator. `payouts=None` means the match was cancelled and every bet was refunded."""
        lines = []
        for uid, (backing, amount) in sorted(self.bets.items(), key=lambda kv: -kv[1][1])[:10]:
            outcome = "refunded in full" if payouts is None else f"got back {payouts.get(str(uid), 0):,}"
            lines.append(f"{self._who(uid)} backed <@{backing}> · bet {amount:,} · {outcome}")
        if len(self.bets) > 10:
            lines.append(f"…and {len(self.bets) - 10} more")
        return lines

    async def _send_log(self, embed: discord.Embed) -> None:
        channel = self._log_channel()
        if channel is None:
            return
        jump = getattr(self.message, "jump_url", None)
        if jump:
            embed.add_field(name="Match message", value=f"[jump to it]({jump})", inline=False)
        embed.set_footer(text=f"match {self.match_id[:8]}")
        try:
            await channel.send(embed=embed, allowed_mentions=_NO_MENTIONS)
        except discord.HTTPException:
            log.warning("Could not post to the RPS moderator log channel", exc_info=True)

    async def _log_result(self, winner, loser, result, how: str, outcome: str) -> None:
        """Post a finished match to the moderator log, with flags for anything that looks staged. Never raises."""
        try:
            if self._log_channel() is None:
                return
            flags = []
            pair = await self.db.candy_rps_pair_count(
                self.guild_id, winner.id, loser.id, int(time.time()) - REPEAT_PAIR_WINDOW_S
            )
            if pair >= REPEAT_PAIR_FLAG:
                flags.append(f"🔁 These two have now played **{pair}** matches against each other in the last "
                             f"{REPEAT_PAIR_WINDOW_S // 3600}h (possible staged matches or candy laundering).")
            if outcome == "forfeit":
                flags.append(f"⚠️ **{loser.display_name}** forfeited: a pattern of this can mean an arranged result.")
            pool = sum(amount for _, amount in self.bets.values())
            if pool >= BIG_POOL_FLAG_X * self.bet:
                flags.append(f"💰 Spectators wagered **{pool:,}** on a **{self.bet:,}** stake ({pool / self.bet:.1f}x).")

            embed = discord.Embed(
                title=f"🧾 RPS: {winner.display_name} beat {loser.display_name}",
                colour=discord.Colour.orange() if flags else _GOLD,
            )
            embed.add_field(
                name="Players", value=f"🏆 {self._who(winner.id)}\n💀 {self._who(loser.id)}", inline=False
            )
            embed.add_field(
                name="Money",
                value=f"Stake {self.bet:,} each · winner received {result.payouts.get(str(winner.id), 0):,} · fee {result.fee:,}",
                inline=False,
            )
            embed.add_field(name="Result", value="\n".join([how.replace("**", ""), *self.history])[:1000], inline=False)
            if self.bets:
                spectators = "\n".join(self._spectator_lines(result.payouts))
                note = "" if result.spectators_settled else "\n(one side had no backers, so every bet was refunded)"
                embed.add_field(name=f"Spectators ({len(self.bets)}, {pool:,} wagered)", value=(spectators + note)[:1000], inline=False)
            if flags:
                embed.add_field(name="🚩 Flags", value="\n".join(flags)[:1000], inline=False)
            await self._send_log(embed)
        except Exception:
            log.exception("RPS moderator log failed (the match itself is unaffected)")

    async def _log_abort(self, reason: str) -> None:
        try:
            if self._log_channel() is None:
                return
            embed = discord.Embed(
                title="🧾 RPS: match cancelled, everyone refunded",
                description=reason.replace("**", ""),
                colour=_RED,
            )
            embed.add_field(
                name="Players",
                value="\n".join(self._who(p.id) for p in self.players) + f"\nStake {self.bet:,} each",
                inline=False,
            )
            if self.bets:
                embed.add_field(name=f"Spectator bets refunded ({len(self.bets)})", value="\n".join(self._spectator_lines(None))[:1000], inline=False)
            await self._send_log(embed)
        except Exception:
            log.exception("RPS moderator log failed (the match itself is unaffected)")

    # ------------------------------------------------------------------ lifecycle

    async def run(self) -> None:
        try:
            if not await self._lobby():
                return
            await self._betting()
            await self._play()
        except asyncio.CancelledError:
            await self._abort("The bot is restarting, so this match was cancelled and everyone was refunded.")
            raise
        except Exception:
            log.exception("RPS match crashed")
            await self._abort("Something went wrong, so this match was cancelled and everyone was refunded.")
        finally:
            self.phase = "done"
            self.cog._forget(self)

    async def _abort(self, text: str, colour: discord.Colour = _RED) -> None:
        if self._settled:
            return
        self.phase = "done"
        try:
            await self.db.candy_rps_refund(self.match_id)
        except Exception:
            log.exception("RPS refund failed for match %s", self.match_id)
        await self._edit(embed=discord.Embed(title="Match cancelled", description=text, colour=colour), view=None)
        if self.opponent is not None:  # lobby expiries and cancellations never started a match: nothing to review
            await self._log_abort(text)

    async def _lobby(self) -> bool:
        try:
            await asyncio.wait_for(self.accepted.wait(), LOBBY_TIMEOUT_S)
        except asyncio.TimeoutError:
            await self._abort("Nobody accepted the challenge in time. Your stake was refunded.")
            return False
        if self.cancelled:
            await self._abort("The challenge was cancelled and the stake refunded.")
            return False
        return True

    async def _betting(self) -> None:
        for p in self.players:
            self.records[p.id] = await self.db.candy_get(self.guild_id, p.id)
        self.phase = "betting"
        self.betting_ends = int(time.time()) + int(BET_WINDOW_S)
        await self._edit(content=None, embed=self.betting_embed(), view=_BetView(self))
        await asyncio.sleep(BET_WINDOW_S)
        self.phase = "playing"  # from here on, bets are refused

    async def _play(self) -> None:
        a, b = self.players
        self.scores = {a.id: 0, b.id: 0}
        while True:
            self.round_no += 1
            self.moves.clear()
            self.both_moved.clear()
            self.accepting_moves = True
            await self._edit(embed=self.round_embed(), view=_MoveView(self))
            try:
                await asyncio.wait_for(self.both_moved.wait(), ROUND_TIMEOUT_S)
            except asyncio.TimeoutError:
                self.accepting_moves = False
                missing = [p for p in (a, b) if p.id not in self.moves]
                if len(missing) == 2:
                    await self._abort("Neither player picked in time, so it's a draw and everyone was refunded.")
                    return
                loser = missing[0]
                winner = b if loser.id == a.id else a
                await self._settle(winner, loser, f"**{loser.display_name}** didn't pick in time and forfeits.", outcome="forfeit")
                return
            self.accepting_moves = False

            first, second = self.moves[a.id], self.moves[b.id]
            outcome = resolve_round(first, second)
            throws = f"{EMOJI[first]} {a.display_name} vs {EMOJI[second]} {b.display_name}"
            if outcome == 0:
                result = f"Round {self.round_no}: {throws}: **tie**, replay!"
            else:
                round_winner = a if outcome == 1 else b
                self.scores[round_winner.id] += 1
                result = f"Round {self.round_no}: {throws}: **{round_winner.display_name}** wins the round"
            self.history.append(result)

            winner = next((p for p in (a, b) if self.scores[p.id] >= WINS_NEEDED), None)
            if winner is not None:
                loser = b if winner.id == a.id else a
                await self._settle(winner, loser, "Best of 3 decided!")
                return
            if self.round_no >= MAX_ROUNDS:
                await self._abort("Too many tied rounds, so it's a draw and everyone was refunded.")
                return
            await self._edit(embed=self.round_embed(revealed=True), view=None)
            await asyncio.sleep(ROUND_REVEAL_S)

    async def _settle(self, winner: discord.Member, loser: discord.Member, how: str, outcome: str = "win") -> None:
        self.phase = "done"
        result = await self.db.candy_rps_settle(
            self.match_id, winner.id, loser.id, fee_pct=FEE_PCT, performance_pct=PERFORMANCE_PCT, outcome=outcome
        )
        if result is None:  # nothing in escrow: already settled or refunded
            await self._abort("This match could not be settled, so any stakes were refunded.")
            return
        self._settled = True
        embed = discord.Embed(
            title=f"{winner.display_name} wins!",
            description="\n".join([how, *self.history]),
            colour=_GOLD,
        )
        embed.add_field(
            name="Prize",
            value=f"{winner.mention} takes **{result.duel_prize:,}** candy"
            + (f" + **{result.performance_bonus:,}** from the crowd" if result.performance_bonus else ""),
            inline=False,
        )
        if result.spectators_settled:
            lines = [f"<@{uid}> **+{gain:,}**" for uid, gain in sorted(result.spectator_winnings.items(), key=lambda kv: -kv[1])[:8]]
            embed.add_field(name="Spectators who backed the winner", value="\n".join(lines) or "-", inline=False)
        elif self.bets:
            embed.add_field(name="Spectators", value="Nobody was on both sides, so every bet was refunded.", inline=False)
        if result.fee:
            embed.set_footer(text=f"{result.fee:,} candy fee removed from the economy")
        await self._edit(embed=embed, view=None)
        await self._log_result(winner, loser, result, how, outcome)

    # ------------------------------------------------------------------ button handlers

    async def on_accept(self, interaction: discord.Interaction) -> None:
        user = interaction.user
        send = interaction.response.send_message
        if self.phase != "lobby" or self.opponent is not None or self._accepting:
            return await send("Somebody already took this challenge.", ephemeral=True, delete_after=NOTICE_TTL_S)
        if user.id == self.challenger.id:
            return await send("You can't accept your own challenge. Wait for an opponent or cancel it.", ephemeral=True, delete_after=NOTICE_TTL_S)
        if getattr(user, "bot", False):
            return await send("Bots can't play.", ephemeral=True, delete_after=NOTICE_TTL_S)
        if self.target is not None and user.id != self.target.id:
            return await send(f"This challenge is for {self.target.display_name}.", ephemeral=True, delete_after=NOTICE_TTL_S)
        if not self.cog._claim(self.guild_id, user.id):
            return await send("You're already in a match. Finish it first.", ephemeral=True, delete_after=NOTICE_TTL_S)
        self._accepting = True  # no await between the check above and this line
        problem = await self.cog.pair_limit_problem(self.guild_id, self.challenger.id, user.id)
        if problem:
            self._accepting = False
            self.cog._release(self.guild_id, user.id)
            return await send(problem, ephemeral=True, delete_after=NOTICE_TTL_S)
        status = await self.db.candy_rps_escrow(self.guild_id, self.match_id, user.id, self.bet, kind="player")
        if status != "ok":
            self._accepting = False
            self.cog._release(self.guild_id, user.id)
            have = int((await self.db.candy_get(self.guild_id, user.id))["candy"])
            return await send(need_more(have, self.bet, "to accept this challenge"), ephemeral=True, delete_after=NOTICE_TTL_S)
        if self.phase == "done" or self.cancelled:  # the challenge expired while we were escrowing: give it back
            await self.db.candy_rps_refund(self.match_id)
            self.cog._release(self.guild_id, user.id)
            return await send("Too late, that challenge just ended. Your stake was returned.", ephemeral=True, delete_after=NOTICE_TTL_S)
        self.opponent = user
        self.accepted.set()
        await interaction.response.defer()

    async def on_cancel(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.challenger.id:
            return await interaction.response.send_message("Only the challenger can cancel this.", ephemeral=True, delete_after=NOTICE_TTL_S)
        if self.opponent is not None or self.phase != "lobby":
            return await interaction.response.send_message("The match has already started.", ephemeral=True, delete_after=NOTICE_TTL_S)
        self.cancelled = True
        self.accepted.set()
        await interaction.response.defer()

    async def on_bet_click(self, interaction: discord.Interaction, side: discord.Member) -> None:
        if self.phase != "betting":
            return await interaction.response.send_message("Betting is closed.", ephemeral=True, delete_after=NOTICE_TTL_S)
        if self._is_player(interaction.user.id):
            return await interaction.response.send_message("Players can't bet on their own match.", ephemeral=True, delete_after=NOTICE_TTL_S)
        await interaction.response.send_modal(_BetModal(self, side))

    async def on_bet_submit(self, interaction: discord.Interaction, side: discord.Member, text: str) -> None:
        send = interaction.response.send_message
        user = interaction.user
        digits = text.replace(",", "").replace(" ", "").strip()
        if not digits.isdigit() or int(digits) < 1:
            return await send("Enter a whole number of candy, like `100`.", ephemeral=True, delete_after=NOTICE_TTL_S)
        amount = int(digits)
        if self.phase != "betting":
            return await send("Betting just closed, so your bet wasn't placed.", ephemeral=True, delete_after=NOTICE_TTL_S)
        if self._is_player(user.id):
            return await send("Players can't bet on their own match.", ephemeral=True, delete_after=NOTICE_TTL_S)
        if amount < SPECTATOR_MIN_BET:
            return await send(f"The minimum bet is {SPECTATOR_MIN_BET} candy.", ephemeral=True, delete_after=NOTICE_TTL_S)
        cap = max(SPECTATOR_MIN_BET, SPECTATOR_MAX_X_STAKE * self.bet)
        status = await self.db.candy_rps_escrow(
            self.guild_id, self.match_id, user.id, amount, kind="spec", backing=side.id, max_total=cap
        )
        if status == "funds":
            have = int((await self.db.candy_get(self.guild_id, user.id))["candy"])
            return await send(need_more(have, amount, "to place that bet"), ephemeral=True, delete_after=NOTICE_TTL_S)
        if status == "other_side":
            return await send("You've already backed the other player. You can only back one side.", ephemeral=True, delete_after=NOTICE_TTL_S)
        if status == "over_cap":
            return await send(f"Spectators can bet at most {cap:,} candy in total on a match with a {self.bet:,} stake.", ephemeral=True, delete_after=NOTICE_TTL_S)
        if self.phase != "betting":  # the window closed while we were talking to the database: undo it
            await self.db.candy_rps_unbet(self.match_id, user.id, amount)
            return await send("Betting just closed, so your bet was returned.", ephemeral=True, delete_after=NOTICE_TTL_S)
        _, total = self.bets.get(user.id, (side.id, 0))
        self.bets[user.id] = (side.id, total + amount)
        other = next(p for p in self.players if p.id != side.id)
        odds = spectator_return_multiple(self._pool(side.id), self._pool(other.id), FEE_PCT, PERFORMANCE_PCT)
        await send(
            f"You bet **{self.bets[user.id][1]:,}** candy on **{side.display_name}**. "
            f"If they win it returns ~{odds:.2f}x right now (the odds shift as others bet).",
            ephemeral=True, delete_after=NOTICE_TTL_S,
        )
        await self._edit(embed=self.betting_embed())

    async def on_move(self, interaction: discord.Interaction, move: str) -> None:
        send = interaction.response.send_message
        uid = interaction.user.id
        if self.phase != "playing" or not self.accepting_moves:
            return await send("Not accepting throws right now.", ephemeral=True, delete_after=NOTICE_TTL_S)
        if not self._is_player(uid):
            return await send("You're spectating this one. You can bet at the start of a match.", ephemeral=True, delete_after=NOTICE_TTL_S)
        if uid in self.moves:
            return await send(f"You already locked in {EMOJI[self.moves[uid]]}. Waiting for your opponent.", ephemeral=True, delete_after=LOCKED_TTL_S)
        self.moves[uid] = move
        await send(f"Locked in {EMOJI[move]} **{move.title()}**. Waiting for your opponent…", ephemeral=True, delete_after=LOCKED_TTL_S)
        if len(self.moves) == 2:
            self.both_moved.set()
        else:
            await self._edit(embed=self.round_embed())


class RPSCog(commands.Cog):
    """The /rps command and the bookkeeping that keeps matches safe (who is busy, restart refunds)."""

    def __init__(self, bot):
        self.bot = bot
        self._matches: dict[str, RPSMatch] = {}
        self._busy: set[tuple[int, int]] = set()  # (guild, user) currently playing a match

    async def cog_load(self):
        # Matches live in memory, so a restart killed any in flight. Their candy is still in escrow: give it back.
        refunded = await self.bot.db.candy_rps_refund_all()
        if refunded:
            log.info("Refunded %d stranded rock-paper-scissors stake(s)/bet(s) after a restart", refunded)

    async def cog_unload(self):
        tasks = [m.task for m in self._matches.values() if m.task is not None]
        for t in tasks:
            t.cancel()  # each match refunds itself when cancelled
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # -- who is busy --

    def _claim(self, guild_id: int, user_id: int) -> bool:
        key = (guild_id, user_id)
        if key in self._busy:
            return False
        self._busy.add(key)
        return True

    def _release(self, guild_id: int, user_id: int) -> None:
        self._busy.discard((guild_id, user_id))

    def _forget(self, match: RPSMatch) -> None:
        self._matches.pop(match.match_id, None)
        for p in match.players:
            self._release(match.guild_id, p.id)

    # -- anti-fixing limit --

    def max_pair_matches(self) -> int:
        cfg = getattr(self.bot, "cfg", None)
        value = getattr(cfg, "CANDY_RPS_MAX_PAIR_MATCHES", None)
        return DEFAULT_MAX_PAIR_MATCHES if value is None else max(0, int(value))

    async def pair_limit_problem(self, guild_id: int, user_a: int, user_b: int) -> Optional[str]:
        """A message if these two have already played the most matches against each other allowed in the window.

        Staging results between two accounts is the main way to abuse this game, and a hard cap makes it slow and
        obvious instead of free. Only matches played to a result count (refunded ones never touched anyone's balance).
        """
        limit = self.max_pair_matches()
        if limit <= 0:
            return None
        since = int(time.time()) - REPEAT_PAIR_WINDOW_S
        played = await self.bot.db.candy_rps_pair_count(guild_id, user_a, user_b, since)
        if played < limit:
            return None
        return (f"You two have already played {played} matches against each other in the last "
                f"{REPEAT_PAIR_WINDOW_S // 3600} hours (the limit is {limit}). Try someone else, or come back later.")

    # -- command --

    @commands.hybrid_command(
        name="rps", description="Challenge someone to rock-paper-scissors for candy. Best of 3, with spectator bets!"
    )
    @app_commands.describe(
        bet="Candy each player puts in (minimum 10)",
        opponent="Challenge a specific member (leave empty for an open challenge anyone can accept)",
    )
    @commands.guild_only()
    async def rps(self, ctx: commands.Context, bet: commands.Range[int, 10, MAX_AMOUNT], opponent: Optional[discord.Member] = None):
        candy = self.bot.get_cog("CandyCog")
        if candy is not None and not await candy._gate(ctx):  # same channel rules as the rest of the candy event
            return
        user = ctx.author
        if bet < MIN_BET:
            return await ctx.send(f"The minimum bet is {MIN_BET} candy.", ephemeral=True)
        if opponent is not None and (opponent.id == user.id or opponent.bot):
            return await ctx.send("Pick another human to challenge, or leave `opponent` empty for an open challenge.", ephemeral=True)
        if opponent is not None:  # an open challenge is checked again when somebody accepts it
            problem = await self.pair_limit_problem(ctx.guild.id, user.id, opponent.id)
            if problem:
                return await ctx.send(problem, ephemeral=True)
        if not self._claim(ctx.guild.id, user.id):
            return await ctx.send("You're already in a match. Finish it first.", ephemeral=True)

        match = RPSMatch(self, ctx, user, opponent, bet)
        try:
            if await self.bot.db.candy_rps_escrow(ctx.guild.id, match.match_id, user.id, bet, kind="player") != "ok":
                self._release(ctx.guild.id, user.id)
                have = int((await self.bot.db.candy_get(ctx.guild.id, user.id))["candy"])
                return await ctx.send(need_more(have, bet, "to put up that stake"), ephemeral=True)
            match.message = await ctx.send(
                content=opponent.mention if opponent else None,
                embed=match.lobby_embed(),
                view=_LobbyView(match),
                allowed_mentions=discord.AllowedMentions(users=[opponent]) if opponent else _NO_MENTIONS,
            )
        except BaseException:
            await self.bot.db.candy_rps_refund(match.match_id)  # never keep a stake for a challenge nobody can see
            self._release(ctx.guild.id, user.id)
            raise
        self._matches[match.match_id] = match
        match.task = asyncio.create_task(match.run())

    # -- moderator lookup --

    @commands.hybrid_command(
        name="rpslog", description="(Server managers) A player's recent rock-paper-scissors matches and who they play most."
    )
    @app_commands.describe(
        user="The player to look up",
        against="Optional: only show matches between the player and this second member",
    )
    @commands.guild_only()
    async def rpslog(self, ctx: commands.Context, user: discord.Member, against: Optional[discord.Member] = None):
        if not ctx.author.guild_permissions.manage_guild:
            return await ctx.send("Only server managers can use this command.", ephemeral=True)
        db, gid = self.bot.db, ctx.guild.id
        now = int(time.time())
        rows = await db.candy_rps_history(gid, user.id, HISTORY_SHOWN, other_id=against.id if against else None)
        acct = await db.candy_get(gid, user.id)

        def name(uid: str) -> str:
            return f"<@{uid}>"

        title = f"🧾 RPS history: {user.display_name}" + (f" vs {against.display_name}" if against else "")
        embed = discord.Embed(title=title, colour=_BLUE)
        wins, losses = acct["rps_wins"], acct["rps_losses"]
        embed.add_field(
            name="Record",
            value=f"{wins}W-{losses}L · net {acct['rps_net']:+,} candy" if wins + losses else "No matches played yet.",
            inline=False,
        )
        if against is None:
            week = await db.candy_rps_top_opponents(gid, user.id, now - 7 * 24 * 3600, 5)
            if week:
                embed.add_field(
                    name="Most-played opponents (7 days)",
                    value="\n".join(f"{name(r['opponent'])} (`{r['opponent']}`): {r['matches']} matches, {r['wins']} won by {user.display_name}" for r in week),
                    inline=False,
                )
        if rows:
            lines = []
            for r in rows:
                won = r["winner_id"] == str(user.id)
                other = r["loser_id"] if won else r["winner_id"]
                extra = f" · crowd {r['spectator_total']:,}" if r["spectator_total"] else ""
                forfeit = " · forfeit" if r["outcome"] == "forfeit" else ""
                lines.append(
                    f"{'🏆' if won else '💀'} <t:{r['finished_at']}:R> vs {name(other)} · stake {r['stake']:,}{extra}{forfeit}"
                )
            embed.add_field(name=f"Last {len(rows)} matches", value="\n".join(lines)[:1000], inline=False)
        elif wins + losses:
            embed.add_field(name="Matches", value="Nothing recorded between these two yet.", inline=False)
        embed.set_footer(text="Match details are only recorded from when the audit log was added; older matches only count in the record.")
        await ctx.send(embed=embed, ephemeral=True, allowed_mentions=_NO_MENTIONS)


async def setup(bot):
    await bot.add_cog(RPSCog(bot))
