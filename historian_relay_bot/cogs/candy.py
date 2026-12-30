from __future__ import annotations

import asyncio
import datetime
import logging
import math
import random
from dataclasses import dataclass
from typing import Any, Callable, Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from historian_relay_bot.db import (
    CANDY_SHOP_MAX_ITEMS,
    CANDY_STARTING_BALANCE,
    CANDY_TICKET_PRICE,
    candy_worker_cost,
    now_ts,
)

from historian_relay_bot.utils.candy_text import need_more

from .candy_games_art import _coin_gif, coin_attachment, coin_duration_s

log = logging.getLogger("historian_relay.candy")

# --- Economy tuning (ported from the original candy event; see README) ---
WORK_COOLDOWN_S = 5 * 60
WORK_RANGE = (60, 120)  # x multiplier (avg 90; was 50-100, avg 75)
RARE_GEM_ODDS = 101  # 1-in-101 chance of a rare gem on /work
STEAL_COOLDOWN_S = 5 * 60  # one attempt per thief; CANDY_STEAL_COOLDOWN_SECONDS overrides it (0 = off)
DAILY_COOLDOWN_S = 20 * 3600
DAILY_RANGE = (600, 1800)  # x multiplier (avg 1200; was 500-1500, avg 1000), before the streak bonus
# Upgrade price = BASE + STEP x your current multiplier. The first upgrade (1x -> 2x) costs 3000, but the price climbs
# gently: #5 costs 7000 and the last (9x -> 10x) 11000, 63000 in all. (It used to be 1000 + 2000 x multiplier, where the
# last one alone cost 19000 and the set 99000.) Simulated pace for an optimal casual player: max multiplier in ~9 days.
UPGRADE_BASE_COST = 2000
UPGRADE_STEP_COST = 1000  # x current multiplier
MAX_MULTIPLIER = 10
# Workers. Tuned with a simulation of a casual player (~1800 candy/day of active play, spent greedily on whichever of
# workers/upgrades pays back fastest). Passive income should be the *safe, slower* option, so it's deliberately kept
# below active play (work/daily) and well below what a risky play like /flip can swing. Targets: the first
# worker pays for itself in about a day and a half and 5 of them are worth about a third of a /daily, so they matter
# immediately; each extra worker costs more (so there's a real "when do I stop?" decision); and because worker pay
# scales with your multiplier, upgrading makes the expensive late workers worth it.
#   Price of the worker you own k of: base + step*k + k^2/quad. At 1x that pays back in price/yield hours: #1 2h, #100 3d, #300 14d, #700 55d
#   (a tenth of that at a 10x multiplier).
WORKER_BASE_COST = 100  # the first worker
WORKER_COST_STEP = 25  # every worker already owned adds this to the next one's price...
WORKER_COST_QUAD = 10  # ...plus owned^2 / this, so the price climbs faster and faster (#100 3,600 · #300 16,600 · #700 66,600)
SECRET_CARD_NAME = "Secret Hitler"  # the daily drop that takes all of another player's workers (cogs/candy_secret.py)
WORKER_YIELD = 50  # candy per worker per hour, x your multiplier (was 3, then 20)
# There is no worker limit. This is only a technical ceiling (a million) that keeps the price sums far inside what Discord's
# integer options and SQLite can hold; the price rises with every worker owned, so it is out of reach long before.
MAX_WORKERS = 1_000_000
# Shield: expensive, short and on a cooldown. It costs SHIELD_BASE_PER_HOUR plus SHIELD_INCOME_PCT % of what your workers earn
# per hour, for up to SHIELD_MAX_HOURS; after it ends you wait SHIELD_COOLDOWN_S before you can buy another.
SHIELD_BASE_PER_HOUR = 100
SHIELD_INCOME_PCT = 50
SHIELD_MAX_HOURS = 24
SHIELD_COOLDOWN_S = 24 * 3600
PARDON_COST = 1000
STREAK_WINDOW_S = 48 * 3600  # claim again within this long and the streak continues
STREAK_BONUS_PCT = 10  # extra daily reward per streak day after the first...
STREAK_WARN_S = 12 * 3600  # warn when this little time is left to keep a streak
STREAK_MAX_STEPS = 10  # ...up to +100%
FAILED_STEAL_FINE = 300  # the most a failed steal can cost
FAILED_STEAL_FINE_X = 2  # ...but a failed steal costs this many times what you tried to take
FAILED_STEAL_FINE_MIN = 10
DROP_RANGE = (1000, 5000)
DROP_JITTER = 0.5  # each drop is delayed by up to this fraction of the interval, so nobody can set a clock by them
LEADERBOARD_SIZE = 10
FLIP_ANIMATION = True  # coinflip results arrive as a short coin-toss GIF first (tests turn it off)
FLIP_REVEAL_S: Optional[float] = None  # how long to let it play before the result; None = the animation's length
SHOP_BOARD_SIZE = 3  # players shown in the shop's blackjack panel

WELCOME_TEXT = (
    "You start with **1,000** candy. Three steps:\n"
    "1. `/work` every 5 min, `/daily` once a day\n"
    "2. `/candy goals`: a bonus for every step\n"
    "3. Spend on `/hire` and `/upgrade`\n"
    "`/bal` always shows **What next?** · `/candy help` lists everything."
)
_MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}


def _section(embed: discord.Embed, heading: str, body: str) -> None:
    """Append a section to an embed's description under a markdown heading.

    Field names render tiny and can't be resized; a `###` heading in the description is clearly larger, and with no
    empty field-name rows the card reads as one block."""
    embed.description = (f"{embed.description}\n\n" if embed.description else "") + f"### {heading}\n{body}"

# Render <@id> mentions as names without pinging anyone.
_SAFE_MENTIONS = discord.AllowedMentions.none()
MAX_AMOUNT = 1_000_000_000
# Games have no betting limit but your balance. This is only a technical ceiling that keeps numbers inside what Discord's integer
# options (2**53) and SQLite (2**63, even after a 10x win) can hold: a quadrillion.
MAX_BET = 10**15

# Coinflip. 1 in JACKPOT_ODDS *wins* is a jackpot that pays JACKPOT_MULT x the bet instead of 1x.
# The win chance is set on purpose to FAVOUR THE PLAYER. The exactly fair chance would be
#     p * (1 + (JACKPOT_MULT - 1) / JACKPOT_ODDS) = 1 - p   =>   p = 1 / (2 + (JACKPOT_MULT - 1) / JACKPOT_ODDS)  (49.02%)
# and we use its mirror image, 1 - p = 50.98%, which gives players an expected +4% of every bet. There is no cooldown, so
# anyone can grind candy this way: watch /candystats and set this back to the fair 49.02% (drop the "1 -") if the economy inflates.
JACKPOT_ODDS = 50
JACKPOT_MULT = 3
COINFLIP_WIN_CHANCE = 1 - 1 / (2 + (JACKPOT_MULT - 1) / JACKPOT_ODDS)


# Daily lucky bonus: each UTC day, the first LUCKY_POOL_PER_MULT x (your multiplier) candy you wager on coinflips is
# "lucky": a *win* on it pays an extra LUCKY_BONUS_PCT% of that stake. It is the reason to gamble a little every day.
# It is capped, so it can't be farmed: the most it can be worth in expectation per day is
#     win chance x bonus x pool  =  0.49 x 20% x 2000 = ~196 candy at 1x (~16% of a /daily, and it scales with the
# multiplier just like /daily does). Past the pool, coinflip is the plain fair game. Losses cost the full bet, so
# it's a real risk for a small reward, never free money.
LUCKY_POOL_PER_MULT = 2000
LUCKY_BONUS_PCT = 20


def _golden_x(row, now: int) -> int:
    """2 while the player's Golden Ticket is running (cogs/candy_golden.py), else 1."""
    return 2 if row["golden_until"] > now else 1


def _utc_day(now: int) -> int:
    return now // 86400


def flip_coin() -> tuple[bool, bool]:
    """One coinflip: (won, jackpot). A jackpot is always a win."""
    won = random.random() < COINFLIP_WIN_CHANCE
    return won, won and random.randrange(JACKPOT_ODDS) == 0

# Perks added by /candy shop_seed. (name, price, stock or None, description). None are role items, since those need
# a role id from your server; add those with /candy shop_add. Priced against the economy: `work` pays ~75 per
# 5 min, `daily` ~1000, and an upgrade costs 3000+.
STARTER_ITEMS: list[tuple[str, int, Optional[int], str]] = [
    ("Bragging Rights", 200, None, "A pure flex. Proof you spent candy on absolutely nothing."),
    ("Trivia Request", 500, None, "Request a GuessYear trivia question on a topic of your choice."),
    ("Server Shout-Out", 750, None, "The mods give you a shout-out in the server."),
    ("Topic of the Day", 1500, None, "Pick a discussion topic for a future Topic of the Day."),
    ("Golden Candy Trophy", 5000, 3, "The ultimate status symbol. Only 3 exist."),
]

# Festive colour roles created by /candy shop_seed (name, hex colour, price, stock). Sold only until the season ends.
CHRISTMAS_COLOURS: list[tuple[str, int, int, Optional[int]]] = [
    ("Candy Cane Red", 0xD42426, 1500, None),
    ("Evergreen", 0x165B33, 1500, None),
    ("Frosty Blue", 0x8FD3F4, 1500, None),
    ("Gingerbread", 0xB5651D, 2000, None),
    ("Gold Tinsel", 0xFFD700, 4000, 10),
]


@dataclass(frozen=True)
class Goal:
    id: str
    name: str
    hint: str  # what to do, phrased as the command that makes progress
    reward: int  # one-time candy bonus
    stat: Callable[[Any], int]  # reads progress from the player's account row
    target: int


# The player's path through the economy, in the order you'd naturally discover it: earn -> hire -> save ->
# gamble -> steal -> upgrade -> commit -> scale -> master. Each one teaches the next mechanic and pays a one-time bonus.
GOALS: list[Goal] = [
    Goal("first_shift", "First Shift", "Use `/work`", 50, lambda r: r["work_count"], 1),
    Goal("daily_grind", "Daily Grind", "Claim your `/daily`", 100, lambda r: r["best_streak"], 1),
    Goal("hired_help", "Hired Help", "Buy a worker: `/hire`", 100, lambda r: r["worker_count"], 1),
    Goal("nest_egg", "Nest Egg", "Hold 5,000 candy at once", 500, lambda r: r["candy"], 5000),
    Goal("feeling_lucky", "Feeling Lucky", "Take a gamble: `/flip` 5 times", 250, lambda r: r["gambling_count"], 5),
    Goal("sticky_fingers", "Sticky Fingers", "Pull off a `/steal`", 300, lambda r: r["steals_won"], 1),
    Goal("climbing", "Climbing the Ladder", "Reach a 2x multiplier: `/upgrade`", 500, lambda r: r["multiplier"], 2),
    Goal("dedicated", "Dedicated", "Keep a 7-day `/daily` streak", 1000, lambda r: r["best_streak"], 7),
    Goal("small_business", "Small Business", "Employ 25 workers", 1500, lambda r: r["worker_count"], 25),
    Goal("candy_baron", "Candy Baron", "Reach a 5x multiplier", 3000, lambda r: r["multiplier"], 5),
    Goal("maxed_out", "Maxed Out", f"Reach the maximum {MAX_MULTIPLIER}x multiplier", 8000, lambda r: r["multiplier"], MAX_MULTIPLIER),
]


def _parse_last_day(text: str) -> int:
    """'YYYY-MM-DD' (UTC) -> unix time when sales end, i.e. the *end* of that day."""
    day = datetime.date.fromisoformat(text.strip())
    end = datetime.datetime.combine(day + datetime.timedelta(days=1), datetime.time.min, tzinfo=datetime.timezone.utc)
    if end.timestamp() <= now_ts():
        raise ValueError("that day has already passed")
    return int(end.timestamp())


# A shop must never be able to hand out moderation power, even if a manager picks such a role by mistake.
_DANGEROUS_PERMS = (
    "administrator", "manage_guild", "manage_roles", "manage_channels", "manage_messages", "manage_webhooks",
    "kick_members", "ban_members", "moderate_members", "mention_everyone",
)

_RED = discord.Colour.red()
_GOLD = discord.Colour.gold()
_GREEN = discord.Colour.green()
_BLUE = discord.Colour.blue()


def _fmt_wait(seconds: int) -> str:
    seconds = max(1, int(seconds))
    if seconds < 90:
        return f"{seconds} second(s)"
    if seconds < 5400:
        return f"{math.ceil(seconds / 60)} minute(s)"
    return f"{math.ceil(seconds / 3600)} hour(s)"


def steal_success_chance(amount: int, victim_balance: int, robber_attempts: int) -> float:
    """Chance a steal succeeds.

    A logistic curve centred on 1/5 of the victim's balance: stealing a small slice is
    nearly guaranteed, stealing a fifth is a coin flip, stealing much more almost never works.
    Every earlier attempt by the robber (until /candy pardon) costs another 1%.
    """
    h = victim_balance / 5
    base = 1 / (1 + 2 ** ((10 / h) * (amount - h)))
    return base - robber_attempts / 100


class _ClaimView(discord.ui.View):
    """A gift drop. The first person to press the button gets the candy."""

    def __init__(self, cog: "CandyCog", amount: int, timeout: float):
        super().__init__(timeout=timeout)
        self.cog = cog
        self.amount = amount
        self.claimed = False
        self.message: Optional[discord.Message] = None

    @discord.ui.button(label="Claim candy", emoji="🍬", style=discord.ButtonStyle.success)
    async def claim(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.claimed:
            await interaction.response.send_message("Too late, somebody already grabbed it!", ephemeral=True)
            return
        self.claimed = True  # set before any await, so the first click wins
        try:
            await self.cog.bot.db.candy_update(interaction.guild_id, interaction.user.id, candy=self.amount, gifts=1)
        except Exception:
            self.claimed = False
            raise
        self.stop()
        description = f"**{interaction.user.display_name}** claimed **{self.amount:,}** candy!"
        won = await self.cog._award_goals(interaction.guild_id, interaction.user.id)
        if won:
            description += "\n**Goal complete:** " + ", ".join(f"{g.name} (+{g.reward:,})" for g in won)
        embed = discord.Embed(title="Gift claimed!", description=description, colour=_GREEN)
        await interaction.response.edit_message(embed=embed, view=None)

    async def on_timeout(self) -> None:
        if self.claimed or self.message is None:
            return
        embed = discord.Embed(title="Gift expired", description="Nobody claimed the candy in time.", colour=_RED)
        try:
            await self.message.edit(embed=embed, view=None)
        except discord.HTTPException:
            pass


class CandyCog(commands.Cog):
    """Seasonal candy economy: work, daily, steal, shield, workers, lottery and hourly gift drops.

    Everything lives under one `/candy` group (`!candy ...` also works). Enabled with
    CANDY_ENABLED=true; see the README's "Candy event" section for the config options.
    """

    def __init__(self, bot):
        self.bot = bot
        self._last_drop_channel: Optional[int] = None  # where the previous gift drop went
        self._welcomed: set[tuple[int, int]] = set()  # players already shown (or past) the welcome, to skip the DB

    async def cog_load(self):
        cfg = self.bot.cfg
        self._worker_loop.start()
        if cfg.CANDY_DROP_CHANNEL_IDS:
            self._drop_loop.change_interval(minutes=cfg.CANDY_DROP_INTERVAL_MINUTES)
            self._drop_loop.start()

    async def cog_unload(self):
        self._worker_loop.cancel()
        self._drop_loop.cancel()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    async def _rush_x(self, guild_id: int, now: int) -> int:
        """2 while the server's Sugar Rush is running (the Candy Jar, cogs/candy_party.py), else 1."""
        return 2 if (await self.bot.db.candy_jar_get(guild_id))[1] > now else 1

    @staticmethod
    def _is_admin(ctx: commands.Context) -> bool:
        return bool(ctx.author.guild_permissions.manage_guild)

    async def _admin_only(self, ctx: commands.Context) -> bool:
        if self._is_admin(ctx):
            return True
        await ctx.send("Only server managers can use this command.", ephemeral=True)
        return False

    async def _gate(self, ctx: commands.Context, *, work: bool = False) -> bool:
        """Enforce the optional channel restrictions. Server managers can use commands anywhere."""
        cfg = self.bot.cfg
        ids = (cfg.CANDY_WORK_CHANNEL_IDS if work else []) or cfg.CANDY_COMMAND_CHANNEL_IDS
        if not ids or self._is_admin(ctx):
            return True
        channel = ctx.channel
        if channel.id in ids or getattr(channel, "parent_id", None) in ids:
            return True
        where = ", ".join(f"<#{i}>" for i in ids)
        await ctx.send(f"This command only works in {where}.", ephemeral=True)
        return False

    @staticmethod
    def _lucky_left(row, now: int) -> int:
        """Candy of today's lucky-flip pool this player can still wager."""
        used = row["flip_bonus_used"] if row["flip_bonus_day"] == _utc_day(now) else 0
        return max(0, LUCKY_POOL_PER_MULT * int(row["multiplier"]) - used)

    def _profile_embed(
        self, member: discord.abc.User, row, title: str, colour: discord.Colour, *, detail: bool = False
    ) -> discord.Embed:
        """The stat block under a title: three short lines, like the original bot. `detail` adds the lucky-flip line and
        the trivia footer (used on /balance and after a coinflip, where they matter)."""
        now = now_ts()
        # A streak that has already lapsed (no claim in the window) is shown as 0; it resets on the next claim.
        live = row["last_daily_ts"] is not None and now - row["last_daily_ts"] < STREAK_WINDOW_S
        streak = row["daily_streak"] if live else 0
        lucky_left = self._lucky_left(row, now)
        reset = f"<t:{(_utc_day(now) + 1) * 86400}:R>"
        lucky = (
            f"Lucky flip: **{lucky_left:,}** left today · resets {reset}"
            if lucky_left
            else f"Lucky flip used up · resets {reset}"
        )
        workers, mult = int(row["worker_count"]), int(row["multiplier"])
        income = (
            f"**{workers * mult * WORKER_YIELD:,}**/hour · {workers} worker(s) · **{mult}x**"
            if workers
            else f"No workers yet · **{mult}x** multiplier"
        )
        if row["shield_until"] > now:
            shield = f"Shielded <t:{row['shield_until']}:R>"
        elif row["shield_cooldown_until"] > now:
            shield = f"No shield (can buy one <t:{row['shield_cooldown_until']}:R>)"
        else:
            shield = "No shield"
        lines = [
            f"**{row['candy']:,}** candy",
            income,
            f"Streak **{streak}** (best {row['best_streak']}) · {shield}",
        ]
        if row["golden_until"] > now:
            lines.append(f"**Golden Ticket:** income x2 until <t:{row['golden_until']}:R>")
        if detail:
            lines.append(lucky)
            if row["secret_cards"]:
                lines.append(f"Holding **{row['secret_cards']}** {SECRET_CARD_NAME} card(s): `/secret @member`")
        embed = discord.Embed(title=title, description="\n".join(lines), colour=colour)
        embed.set_thumbnail(url=member.display_avatar.url)
        if detail:
            embed.set_footer(
                text=f"{row['gifts_claimed']} gifts claimed · {row['stealing_attempts']} steal attempts · robbed {row['stolen_from']}×"
            )
        return embed

    @staticmethod
    def _next_step(row, done: set[str], now: int) -> str:
        """What this player should do now: what's ready, what isn't yet, and the next goal on the path."""
        work_at = (row["last_work_ts"] or 0) + WORK_COOLDOWN_S
        daily_at = (row["last_daily_ts"] or 0) + DAILY_COOLDOWN_S
        ready = [cmd for cmd, at in (("work", work_at), ("daily", daily_at)) if at <= now]
        waiting = [f"`/{cmd}` <t:{at}:R>" for cmd, at in (("work", work_at), ("daily", daily_at)) if at > now]
        parts = []
        if ready:
            parts.append("**Ready now:** " + " · ".join(f"`/{cmd}`" for cmd in ready))
        if waiting:
            parts.append("Waiting: " + " · ".join(waiting))
        # A streak that is about to lapse is the one thing a player can't undo, so it gets a warning of its own.
        last = row["last_daily_ts"]
        if last and row["daily_streak"] >= 2 and daily_at <= now:
            ends = last + STREAK_WINDOW_S
            if now < ends <= now + STREAK_WARN_S:
                parts.append(f"**Claim `/daily` or lose your {row['daily_streak']}-day streak** <t:{ends}:R>")
        goal = next((g for g in GOALS if g.id not in done), None)
        if goal is None:
            parts.append("Every goal is done! Climb the `/top`, or try `/bj` and `/rps`.")
        else:
            progress = f"{min(goal.stat(row), goal.target):,}/{goal.target:,}"
            parts.append(f"**Goal:** {goal.name}: {goal.hint} ({progress}) for **+{goal.reward:,}** candy")
        return "\n".join(parts)

    @staticmethod
    def _buy_hint(row) -> str:
        """What the next worker and the next upgrade would give, with real numbers, so "save or spend?" has an answer."""
        have, mult, workers = int(row["candy"]), int(row["multiplier"]), int(row["worker_count"])
        lines = []
        worker_cost = None
        if workers < MAX_WORKERS:
            worker_cost = candy_worker_cost(workers, 1, WORKER_BASE_COST, WORKER_COST_STEP, WORKER_COST_QUAD)
            per_hour = WORKER_YIELD * mult
            hours = worker_cost / per_hour
            payback = f"{hours:.0f}h" if hours < 48 else f"{hours / 24:.1f} days"
            mark = "✅ " if have >= worker_cost else ""
            lines.append(f"{mark}**Next worker:** {worker_cost:,} candy → +{per_hour:,}/hour (pays back in ~{payback})")
        if mult < MAX_MULTIPLIER:
            cost = UPGRADE_BASE_COST + UPGRADE_STEP_COST * mult
            gain = f"+{(WORK_RANGE[0] + WORK_RANGE[1]) // 2:,} per `work`"
            if workers:
                gain += f", +{workers * WORKER_YIELD:,}/hour from your workers"
            lines.append(f"{'✅ ' if have >= cost else ''}**Upgrade to {mult + 1}x:** {cost:,} candy → {gain}")
        return "\n".join(lines)

    async def _card(
        self, ctx: commands.Context, member: discord.abc.User, row, title: str, colour: discord.Colour,
        *, won: Optional[list] = None, detail: bool = False, full: bool = False,
    ) -> discord.Embed:
        """A profile card. Everyday replies are the stat block plus, when it happens, a welcome (once) and a completed goal.
        `detail` adds the lucky-flip line and trivia footer; `full` (only /bal) adds "What next?" and "What to buy"."""
        embed = self._profile_embed(member, row, title, colour, detail=detail)
        if member.id != ctx.author.id:
            return embed
        g, u = ctx.guild.id, member.id
        if colour != _RED and (g, u) not in self._welcomed:
            self._welcomed.add((g, u))
            if await self.bot.db.candy_mark_welcomed(g, u):  # true only the very first time, for new players
                _section(embed, "Welcome to the candy event!", WELCOME_TEXT)
        if won:
            _section(embed, "Goal complete!", "\n".join(f"**{x.name}** — +{x.reward:,} candy" for x in won))
        if not full:  # everyday replies stay short: "What next?" and "What to buy" live on the balance card only
            return embed
        rush_until = (await self.bot.db.candy_jar_get(g))[1]
        if rush_until > now_ts():
            _section(embed, "Sugar Rush!", f"`/work` and `/daily` pay double until <t:{rush_until}:R>")
        done = await self.bot.db.candy_goals_done(g, u)
        _section(embed, "What next?", self._next_step(row, done, now_ts()))
        hint = self._buy_hint(row)
        if hint:
            _section(embed, "What to buy", hint)
        return embed

    async def _reply(
        self,
        ctx: commands.Context,
        title: str,
        colour: discord.Colour,
        member: Optional[discord.abc.User] = None,
        *,
        award: Optional[bool] = None,
        detail: bool = False,
        public: bool = False,
        animation: Optional[str] = None,
    ):
        """Send `title` above a profile card (the caller's by default). Failures are ephemeral on slash.

        Goals are settled on successful actions. Red normally means "that didn't work", so those skip it; pass
        award=True for a red reply that still counts as playing (e.g. losing a coinflip).
        """
        member = member or ctx.author
        # Every successful action by the player passes through here, so this one hook is what lets any
        # command complete a goal. Goals are settled *before* the card is built so the balance shown is final.
        won = []
        if (colour != _RED if award is None else award) and member.id == ctx.author.id:
            won = await self._award_goals(ctx.guild.id, member.id)
        row = await self.bot.db.candy_get(ctx.guild.id, member.id)
        embed = await self._card(ctx, member, row, title, colour, won=won, detail=detail)
        if animation and FLIP_ANIMATION and await self._play_coin(ctx, embed, animation):
            return
        await ctx.send(embed=embed, ephemeral=(colour == _RED and not public))

    async def _play_coin(self, ctx: commands.Context, result: discord.Embed, kind: str) -> bool:
        """Show the coin toss, then replace it with the result card. The flip is already settled and paid before this runs, so
        the animation is only presentation. False means "couldn't animate": the caller then just sends the result."""
        try:
            await asyncio.to_thread(_coin_gif, kind)            # encoding is CPU work: keep it off the event loop (cached after)
            art = coin_attachment(kind)
        except Exception:
            log.exception("Could not build the coin animation")
            return False
        pending = discord.Embed(title="Flipping the coin…", description=ctx.author.display_name, colour=_BLUE)
        pending.set_image(url="attachment://coin.gif")
        message = await ctx.send(embed=pending, file=art)
        await asyncio.sleep(FLIP_REVEAL_S if FLIP_REVEAL_S is not None else coin_duration_s() + 0.3)
        try:
            await message.edit(embed=result, attachments=[])   # the card replaces the toss, so the channel isn't left with a big picture
        except (discord.HTTPException, AttributeError):
            log.warning("Could not swap the coin toss for the result; sending it separately", exc_info=True)
            await ctx.send(embed=result)
        return True

    async def _award_goals(self, guild_id: int, user_id: int) -> list[Goal]:
        """Complete (and pay for) every goal the player has now reached. Returns the newly completed ones."""
        db = self.bot.db
        won: list[Goal] = []
        # A goal's bonus can itself push the balance over another goal's line, so repeat until nothing new lands.
        for _ in range(len(GOALS)):
            row = await db.candy_get(guild_id, user_id)
            done = await db.candy_goals_done(guild_id, user_id)
            fresh = [g for g in GOALS if g.id not in done and g.stat(row) >= g.target]
            newly = [g for g in fresh if await db.candy_goal_award(guild_id, user_id, g.id, g.reward)]
            if not newly:
                break
            won.extend(newly)
        return won

    # ------------------------------------------------------------------
    # /candy  (group; bare `/candy`/`!candy` = balance)
    # ------------------------------------------------------------------

    @commands.hybrid_group(
        name="candy",
        fallback="balance",
        description="Check your candy balance (or someone else's).",
    )
    @commands.guild_only()
    async def candy(self, ctx: commands.Context, member: Optional[discord.Member] = None):
        if not await self._gate(ctx):
            return
        target = member or ctx.author
        row = await self.bot.db.candy_get(ctx.guild.id, target.id, create=False)
        if row is None:
            who = "You don't" if target.id == ctx.author.id else f"**{target.display_name}** doesn't"
            await ctx.send(f"{who} have an account yet. Start earning candy first!", ephemeral=True)
            return
        title = (
            f"You have {row['candy']:,} candy."
            if target.id == ctx.author.id
            else f"{target.display_name} has {row['candy']:,} candy."
        )
        won = await self._award_goals(ctx.guild.id, target.id) if target.id == ctx.author.id else []
        if won:
            row = await self.bot.db.candy_get(ctx.guild.id, target.id)  # goal bonuses were just paid
        await ctx.send(embed=await self._card(ctx, target, row, title, _BLUE, won=won, detail=True, full=True))

    @candy.command(name="top", aliases=["leaderboard", "lb"], description="Top players: richest, best coinflip winnings, rock-paper-scissors or blackjack.")
    @app_commands.describe(board="candy = richest (default) · coinflip = biggest net coinflip winnings · rps = rock-paper-scissors · blackjack = blackjack winnings")
    async def leaderboard(self, ctx: commands.Context, board: Literal["candy", "coinflip", "rps", "blackjack"] = "candy"):
        if not await self._gate(ctx):
            return
        db, g = self.bot.db, ctx.guild.id
        key = "balance" if board == "candy" else board
        top = await db.candy_top(g, LEADERBOARD_SIZE, key)
        if not top:
            empty = {
                "balance": "Nobody has any candy yet. Be the first with `/work`!",
                "coinflip": "Nobody has flipped a coin yet. Try `/flip`!",
                "rps": "Nobody has played rock-paper-scissors yet. Start a match with `/rps`!",
                "blackjack": "Nobody has played blackjack yet. Deal a hand with `/bj`!",
            }[key]
            await ctx.send(empty, ephemeral=True)
            return
        lines = self._board_rows(key, top)
        title, note = {
            "balance": ("Candy Leaderboard", None),
            "coinflip": ("Coinflip Winnings", "Ranked by net winnings: everything won minus everything lost."),
            "rps": ("Rock-Paper-Scissors", "Ranked by net winnings from duels."),
            "blackjack": ("Blackjack", "Ranked by net winnings: everything won minus everything lost."),
        }[key]
        embed = discord.Embed(title=title, description="\n\n".join(lines), colour=_BLUE)
        mine = await db.candy_rank(g, ctx.author.id, key)
        footer = [note] if note else []
        if mine and mine[0] > LEADERBOARD_SIZE:
            footer.append(f"Your rank: #{mine[0]} of {mine[1]}")
        if footer:
            embed.set_footer(text=" • ".join(footer))
        await ctx.send(embed=embed, allowed_mentions=_SAFE_MENTIONS)

    @staticmethod
    def _board_row(key: str, r) -> tuple[str, str]:
        """(headline, detail) for one leaderboard entry: the number people compare, then the small print under it."""
        if key == "balance":
            extras = []
            if r["multiplier"] > 1:
                extras.append(f"{r['multiplier']}x")
            if r["worker_count"]:
                extras.append(f"{r['worker_count']} workers")
            return f"**{r['candy']:,}**", " · ".join(extras)
        if key == "coinflip":
            flips = r["gambling_count"]
            jackpots = f" · jackpots ×{r['coinflip_jackpots']}" if r["coinflip_jackpots"] else ""
            return f"**{r['coinflip_net']:+,}**", f"{r['coinflip_wins']}/{flips} won ({r['coinflip_wins'] / flips:.0%}){jackpots}"
        if key == "blackjack":
            hands = r["blackjack_hands"]
            naturals = f" · naturals ×{r['blackjack_naturals']}" if r["blackjack_naturals"] else ""
            return f"**{r['blackjack_net']:+,}**", f"{r['blackjack_wins']}/{hands} won ({r['blackjack_wins'] / hands:.0%}){naturals}"
        played = r["rps_wins"] + r["rps_losses"]
        streak = f" · streak W{r['rps_streak']}" if r["rps_streak"] >= 2 else ""
        return f"**{r['rps_net']:+,}**", f"{r['rps_wins']}W-{r['rps_losses']}L ({r['rps_wins'] / played:.0%}){streak}"

    def _board_rows(self, key: str, rows) -> list[str]:
        """The full leaderboard: a name and number, with the small print on its own line below."""
        out = []
        for rank, r in enumerate(rows, start=1):
            head, detail = self._board_row(key, r)
            out.append(f"{_MEDALS.get(rank, f'**{rank}.**')} <@{r['user_id']}> — {head}" + (f"\n↳ *{detail}*" if detail else ""))
        return out

    def _board_lines(self, key: str, rows) -> list[str]:
        return [f"{_MEDALS.get(rank, f'**{rank}.**')} <@{r['user_id']}> — {self._board_line(key, r)}"
                for rank, r in enumerate(rows, start=1)]

    async def _blackjack_panel(self, ctx: commands.Context) -> Optional[str]:
        """The 'top blackjack players' panel for the shop. Never raises: the shop must work even if this can't."""
        try:
            db, g = self.bot.db, ctx.guild.id
            top = await db.candy_top(g, SHOP_BOARD_SIZE, "blackjack")
            if not top:
                return "Nobody has played yet. Deal a hand with `/bj <bet>`!"
            lines = self._board_lines("blackjack", top)
            mine = await db.candy_rank(g, ctx.author.id, "blackjack")
            if mine and mine[0] > SHOP_BOARD_SIZE:
                lines.append(f"You're **#{mine[0]}** of {mine[1]}")
            lines.append("Full board: `/top board:blackjack`")
            return "\n".join(lines)
        except Exception:
            log.exception("Could not build the shop's blackjack panel")
            return None

    @staticmethod
    def _board_line(key: str, r) -> str:
        if key == "balance":
            extras = []
            if r["multiplier"] > 1:
                extras.append(f"{r['multiplier']}x")
            if r["worker_count"]:
                extras.append(f"{r['worker_count']} workers")
            suffix = f" *({', '.join(extras)})*" if extras else ""
            return f"{r['candy']:,}{suffix}"
        if key == "coinflip":
            flips = r["gambling_count"]
            jackpots = f" · jackpots ×{r['coinflip_jackpots']}" if r["coinflip_jackpots"] else ""
            return f"{r['coinflip_net']:+,} · {r['coinflip_wins']}/{flips} won ({r['coinflip_wins'] / flips:.0%}){jackpots}"
        if key == "blackjack":
            hands = r["blackjack_hands"]
            naturals = f" · naturals ×{r['blackjack_naturals']}" if r["blackjack_naturals"] else ""
            return f"{r['blackjack_net']:+,} · {r['blackjack_wins']}/{hands} won ({r['blackjack_wins'] / hands:.0%}){naturals}"
        played = r["rps_wins"] + r["rps_losses"]
        streak = f" · streak W{r['rps_streak']}" if r["rps_streak"] >= 2 else ""
        return f"{r['rps_net']:+,} · {r['rps_wins']}W-{r['rps_losses']}L ({r['rps_wins'] / played:.0%}){streak}"

    @candy.command(name="goals", description="Your path through the candy economy, one bonus at a time.")
    async def goals(self, ctx: commands.Context):
        if not await self._gate(ctx):
            return
        db, g, u = self.bot.db, ctx.guild.id, ctx.author.id
        won = await self._award_goals(g, u)  # settle anything already reached (e.g. before goals existed)
        row = await db.candy_get(g, u)
        done = await db.candy_goals_done(g, u)
        lines, earned, next_shown = [], 0, False
        for goal in GOALS:
            if goal.id in done:
                earned += goal.reward
                lines.append(f"✅ ~~{goal.name}~~ · +{goal.reward:,}")
            elif not next_shown:  # the one to go for: spelled out, with progress
                next_shown = True
                progress = f"{min(goal.stat(row), goal.target):,}/{goal.target:,}"
                lines.append(f"\n▶ **{goal.name}** · **+{goal.reward:,}** candy\n↳ {goal.hint} ({progress})\n")
            else:
                lines.append(f"☐ {goal.name} · +{goal.reward:,}")
        embed = discord.Embed(title="Candy Goals", description="\n".join(lines).strip(), colour=_BLUE)
        if won:
            _section(embed, "Just completed!", "\n".join(f"**{x.name}** — +{x.reward:,} candy" for x in won))
        embed.set_footer(text=f"{len(done)}/{len(GOALS)} complete • {earned:,} candy earned from goals")
        await ctx.send(embed=embed)

    @candy.command(name="help", description="How the candy economy works.")
    async def help_cmd(self, ctx: commands.Context):
        if not await self._gate(ctx):
            return
        self._welcomed.add((ctx.guild.id, ctx.author.id))  # they're reading the guide: no need to welcome them as well
        await self.bot.db.candy_mark_welcomed(ctx.guild.id, ctx.author.id)
        embed = discord.Embed(title="Candy event", colour=_BLUE)
        embed.description = (
            "### New here? Start with these three\n"
            f"1. `work` every {WORK_COOLDOWN_S // 60} minutes\n"
            "2. `daily` once a day (a streak adds a bonus)\n"
            "3. `goals`: a bonus for every step\n"
            "`/bal` always shows **What next?** and what to buy"
        )
        _section(
            embed, "Earn",
            (
                f"`work` · {WORK_RANGE[0]}-{WORK_RANGE[1]} × multiplier, every {WORK_COOLDOWN_S // 60} min\n"
                f"`daily` · {DAILY_RANGE[0]}-{DAILY_RANGE[1]} × multiplier, every {DAILY_COOLDOWN_S // 3600}h "
                f"(+{STREAK_BONUS_PCT}% per streak day, max +{STREAK_BONUS_PCT * STREAK_MAX_STEPS}%)\n"
                f"`hire` · passive {WORKER_YIELD} × multiplier per hour each, no limit (price rises faster the more you own)\n"
                f"`upgrade` · +1 multiplier (max {MAX_MULTIPLIER})\n"
                "Hourly gift drops: press the button first!\n"
                "Piñatas: everyone who takes a swing gets a share"
            ),
        )
        _section(
            embed, "Spend",
            "`shop` · `buy <item>` · `inv` · `/crate`\n`/jar <amount>` · fill the server jar to start a Sugar Rush (double `work` and `daily`)",
        )
        _section(
            embed, "Gamble",
            (
                f"`coinflip <amount>` · {COINFLIP_WIN_CHANCE:.0%} to double, 1 win in {JACKPOT_ODDS} is a {JACKPOT_MULT}x jackpot; "
                f"a daily +{LUCKY_BONUS_PCT}% bonus on your first bets\n"
                f"`ticket <n>` · lottery, {CANDY_TICKET_PRICE} candy each · `pot`\n"
                "`/bj <bet>` · play the dealer, blackjack pays 7:4\n"
                "`/wheel <bet>` · spin for 0x up to 10x your bet\n"
                "`/rps <bet> [@user]` · rock-paper-scissors duels"
            ),
        )
        _section(
            embed, "Mischief",
            (
                "`steal @user <amount>` · risky: about a fifth of their candy is a coin flip"
                f"{self._steal_wait_note()}\n"
                f"`shield <hours>` · blocks thieves for up to {SHIELD_MAX_HOURS}h, then a {SHIELD_COOLDOWN_S // 3600}h cooldown; costs a lot\n"
                f"`pardon` · wipes your steal attempts, {PARDON_COST} candy\n"
                "`pay @user <amount>` · send candy\n"
                f"`/secret @user` · spend a {SECRET_CARD_NAME} card (one drops daily) to take half of their workers"
            ),
        )
        if getattr(self.bot.cfg, "CANDY_SHORTCUTS_ENABLED", True):
            embed.set_footer(text="Type them short: /work, !bal, !flip 100, !top · or in full: /work")
        else:
            embed.set_footer(text="Use them as /candy <command> or !candy <command>")
        await ctx.send(embed=embed)

    # ---- earning ----

    @candy.command(name="work", description="Mine for gems and earn candy (every 5 minutes).")
    async def work(self, ctx: commands.Context):
        if not await self._gate(ctx, work=True):
            return
        db, g, u = self.bot.db, ctx.guild.id, ctx.author.id
        row = await db.candy_get(g, u)
        now = now_ts()
        if not await db.candy_claim_cooldown(g, u, "last_work_ts", now, WORK_COOLDOWN_S):
            row = await db.candy_get(g, u)
            wait = row["last_work_ts"] + WORK_COOLDOWN_S - now
            await self._reply(ctx, f"You can work again in {_fmt_wait(wait)}!", _RED)
            return
        rush = await self._rush_x(g, now)
        earned = random.randint(*WORK_RANGE) * int(row["multiplier"]) * _golden_x(row, now) * rush
        if random.randint(0, RARE_GEM_ODDS - 1) == 0:
            earned = (earned + 20) * 20
            title = f"You found a rare gem and earned {earned:,} candy!"
        else:
            title = f"You mined for gems and earned {earned:,} candy!"
        if rush > 1:
            title += " (Sugar Rush x2)"
        await db.candy_update(g, u, candy=earned, work_count=1)
        await self._reply(ctx, title, _GREEN)

    @candy.command(name="daily", description="Claim your daily reward!")
    async def daily(self, ctx: commands.Context):
        if not await self._gate(ctx):
            return
        db, g, u = self.bot.db, ctx.guild.id, ctx.author.id
        row = await db.candy_get(g, u)
        now = now_ts()
        streak = await db.candy_claim_daily(g, u, now, cooldown=DAILY_COOLDOWN_S, streak_window=STREAK_WINDOW_S)
        if streak is None:
            row = await db.candy_get(g, u)
            wait = row["last_daily_ts"] + DAILY_COOLDOWN_S - now
            await self._reply(ctx, f"You can claim your daily reward in {_fmt_wait(wait)}!", _RED)
            return
        bonus = min(streak - 1, STREAK_MAX_STEPS) * STREAK_BONUS_PCT
        rush = await self._rush_x(g, now)
        earned = random.randint(*DAILY_RANGE) * int(row["multiplier"]) * _golden_x(row, now) * rush * (100 + bonus) // 100
        await db.candy_update(g, u, candy=earned)
        if streak > 1:
            title = f"You've earned {earned:,} candy! {streak}-day streak (+{bonus}%)"
        else:
            title = f"You've earned {earned:,} candy! Come back tomorrow to start a streak."
        if rush > 1:
            title += " (Sugar Rush x2)"
        await self._reply(ctx, title, _GREEN)

    @candy.command(name="hire", aliases=["buy_worker"], description="Hire workers that earn candy every hour (price rises with each one).")
    async def buy_worker(self, ctx: commands.Context, number: commands.Range[int, 1, MAX_WORKERS] = 1):
        if not await self._gate(ctx):
            return
        db, g, u = self.bot.db, ctx.guild.id, ctx.author.id
        before = await db.candy_get(g, u)
        cost = candy_worker_cost(int(before["worker_count"]), number, WORKER_BASE_COST, WORKER_COST_STEP, WORKER_COST_QUAD)
        if await db.candy_buy_workers(
            g, u, number=number, base_cost=WORKER_BASE_COST, step_cost=WORKER_COST_STEP, quad_div=WORKER_COST_QUAD, max_workers=MAX_WORKERS
        ):
            owned = int(before["worker_count"]) + number
            income = owned * int(before["multiplier"]) * WORKER_YIELD
            msg = f"Hired {number} worker(s) for {cost:,} candy. You now earn {income:,} candy/hour."
            if owned < MAX_WORKERS:
                msg += f" The next one costs {candy_worker_cost(owned, 1, WORKER_BASE_COST, WORKER_COST_STEP, WORKER_COST_QUAD):,}."
            await self._reply(ctx, msg, _GREEN)
            return
        row = await db.candy_get(g, u)
        if row["worker_count"] + number > MAX_WORKERS:
            msg = f"You can't have more than {MAX_WORKERS} workers (you have {row['worker_count']})."
        else:
            cost = candy_worker_cost(int(row["worker_count"]), number, WORKER_BASE_COST, WORKER_COST_STEP, WORKER_COST_QUAD)
            msg = need_more(int(row["candy"]), cost, f"to hire {number} worker(s)")
        await self._reply(ctx, msg, _RED)

    @candy.command(name="upgrade", description="Raise your candy multiplier by 1 (cost grows with each level).")
    async def upgrade(self, ctx: commands.Context):
        if not await self._gate(ctx):
            return
        db, g, u = self.bot.db, ctx.guild.id, ctx.author.id
        row = await db.candy_get(g, u)
        if row["multiplier"] >= MAX_MULTIPLIER:
            await self._reply(ctx, "You have the maximum multiplier. You cannot upgrade further.", _RED)
            return
        cost = UPGRADE_BASE_COST + UPGRADE_STEP_COST * int(row["multiplier"])
        if await db.candy_upgrade(
            g, u, base_cost=UPGRADE_BASE_COST, step_cost=UPGRADE_STEP_COST, max_multiplier=MAX_MULTIPLIER
        ):
            await self._reply(ctx, "Multiplier upgraded!", _GREEN)
        else:
            have = int((await db.candy_get(g, u))["candy"])
            await self._reply(ctx, need_more(have, cost, "to upgrade"), _RED)

    # ---- gambling ----

    @candy.command(name="flip", aliases=["coinflip", "cf"], description="Double your bet or lose it. Jackpots pay triple; a daily lucky bonus rewards the first bets.")
    async def coinflip(self, ctx: commands.Context, amount: commands.Range[int, 1, MAX_BET]):
        if not await self._gate(ctx):
            return
        won, jackpot = flip_coin()
        settled = await self.bot.db.candy_flip_settle(
            ctx.guild.id, ctx.author.id,
            amount=amount, won=won, win_multiple=JACKPOT_MULT if jackpot else 1,
            day=_utc_day(now_ts()), pool_per_mult=LUCKY_POOL_PER_MULT, bonus_pct=LUCKY_BONUS_PCT,
        )
        if settled is None:
            have = int((await self.bot.db.candy_get(ctx.guild.id, ctx.author.id))["candy"])
            await self._reply(ctx, need_more(have, amount, "to bet that much"), _RED)
            return
        bonus, _lucky = settled
        lucky_note = f" (incl. {bonus:,} lucky bonus)" if bonus else ""
        if jackpot:
            total = amount * JACKPOT_MULT + bonus
            await self._reply(ctx, f"JACKPOT! You won {total:,} candy ({JACKPOT_MULT}x your bet)!{lucky_note}", _GOLD, detail=True, animation="jackpot")
        elif won:
            await self._reply(ctx, f"You won {amount + bonus:,} candy!{lucky_note}", _GREEN, detail=True, animation="heads")
        else:
            await self._reply(ctx, f"You lost {amount:,} candy!", _RED, award=True, detail=True, public=True, animation="tails")  # losing still counts as a flip, and is an outcome everyone can see

    @candy.command(name="ticket", description="Buy lottery tickets (25 candy each).")
    async def ticket(self, ctx: commands.Context, tickets: commands.Range[int, 1, 10_000]):
        if not await self._gate(ctx):
            return
        if await self.bot.db.candy_lottery_buy(ctx.guild.id, ctx.author.id, tickets):
            await self._reply(ctx, f"Successfully bought {tickets} ticket(s)!", _GREEN)
        else:
            have = int((await self.bot.db.candy_get(ctx.guild.id, ctx.author.id))["candy"])
            await self._reply(ctx, need_more(have, tickets * CANDY_TICKET_PRICE, f"for {tickets} ticket(s)"), _RED)

    @candy.command(name="pot", description="Show how much candy is in the lottery pot.")
    async def pot(self, ctx: commands.Context):
        if not await self._gate(ctx):
            return
        total = await self.bot.db.candy_lottery_tickets(ctx.guild.id)
        mine = await self.bot.db.candy_lottery_tickets(ctx.guild.id, ctx.author.id)
        embed = discord.Embed(
            title=f"Candy in the lottery pot: {total * CANDY_TICKET_PRICE:,}",
            description=f"You have {mine} of {total} ticket(s).",
            colour=_BLUE,
        )
        await ctx.send(embed=embed)

    # ---- player vs player ----

    def _steal_cooldown(self) -> int:
        return getattr(self.bot.cfg, "CANDY_STEAL_COOLDOWN_SECONDS", STEAL_COOLDOWN_S)

    def _steal_wait_note(self) -> str:
        seconds = self._steal_cooldown()
        if not seconds:
            return ""
        return f", one try every {seconds // 60} min" if seconds % 60 == 0 else f", one try every {seconds}s"

    @candy.command(name="steal", description="Try stealing candy from a member. Risky!")
    async def steal(self, ctx: commands.Context, member: discord.Member, amount: commands.Range[int, 1, MAX_AMOUNT]):
        if not await self._gate(ctx):
            return
        db, g, u = self.bot.db, ctx.guild.id, ctx.author.id
        if member.id == u:
            await self._reply(ctx, "You can't steal from yourself!", _RED)
            return
        if member.bot:
            await self._reply(ctx, "Bots don't carry candy.", _RED)
            return
        victim = await db.candy_get(g, member.id, create=False)
        if victim is None:
            await self._reply(ctx, f"{member.display_name} hasn't joined the candy event yet.", _RED)
            return
        if victim["shield_until"] > now_ts():
            await self._reply(ctx, f"{member.display_name} is shielded!", _RED)
            return
        if victim["candy"] < 1:
            await self._reply(ctx, f"{member.display_name} has no candy to steal.", _RED)
            return
        if amount > victim["candy"]:
            await self._reply(ctx, f"{member.display_name} only has {victim['candy']:,} candy!", _RED)
            return

        robber = await db.candy_get(g, u)
        # Only a real attempt starts the cooldown: the refusals above cost nothing and can be corrected straight away.
        cooldown, now = self._steal_cooldown(), now_ts()
        if not await db.candy_claim_cooldown(g, u, "last_steal_ts", now, cooldown):
            robber = await db.candy_get(g, u)
            await self._reply(ctx, f"You can steal again in {_fmt_wait(robber['last_steal_ts'] + cooldown - now)}!", _RED)
            return
        chance = steal_success_chance(amount, int(victim["candy"]), int(robber["stealing_attempts"]))
        await db.candy_update(g, u, stealing_attempts=1)

        if random.random() < chance and await db.candy_transfer(g, member.id, u, amount):
            await db.candy_update(g, member.id, stolen_from=1)
            await db.candy_update(g, u, steals_won=1)
            await self._reply(ctx, f"You stole {amount:,} candy from {member.display_name}!", _GREEN)
            return

        # The fine follows the size of the attempt (a 10-candy try costs 20, not a flat 300), capped, and never more than they have.
        fine = min(FAILED_STEAL_FINE, max(FAILED_STEAL_FINE_MIN, FAILED_STEAL_FINE_X * amount), int(robber["candy"]))
        if fine > 0:
            await db.candy_transfer(g, u, member.id, fine)
        await self._reply(
            ctx, f"You failed and had to pay a fine of {fine:,} candy to {member.display_name}!", _RED, public=True
        )

    @candy.command(name="shield", description="Block stealing for up to 24 hours. Pricey, and then a 24 hour cooldown.")
    async def shield(self, ctx: commands.Context, hours: commands.Range[int, 1, SHIELD_MAX_HOURS]):
        if not await self._gate(ctx):
            return
        db, g, u = self.bot.db, ctx.guild.id, ctx.author.id
        now = now_ts()
        status, number = await db.candy_buy_shield(
            g, u, hours=hours, now=now, base_per_hour=SHIELD_BASE_PER_HOUR, income_pct=SHIELD_INCOME_PCT,
            worker_yield=WORKER_YIELD, cooldown_s=SHIELD_COOLDOWN_S,
        )
        if status == "cooldown":
            row = await db.candy_get(g, u)
            if row["shield_until"] > now:
                msg = (f"You are already shielded for {_fmt_wait(int(row['shield_until']) - now)}. "
                       f"You can buy another in {_fmt_wait(number - now)}.")
            else:
                msg = f"Your shield is on cooldown. You can buy another in {_fmt_wait(number - now)}."
            await self._reply(ctx, msg, _RED)
            return
        if status == "funds":
            have = int((await db.candy_get(g, u))["candy"])
            await self._reply(ctx, need_more(have, number, f"for {hours} hour(s) of shield"), _RED)
            return
        await self._reply(
            ctx, f"You are shielded against robbers for {hours} hour(s) for {number:,} candy! "
                 f"Your next shield can be bought {SHIELD_COOLDOWN_S // 3600} hours after this one ends.", _GREEN)

    @candy.command(name="pardon", description="Clear your stealing attempts for 1000 candy.")
    async def pardon(self, ctx: commands.Context):
        if not await self._gate(ctx):
            return
        if await self.bot.db.candy_clear_stealing_attempts(ctx.guild.id, ctx.author.id, cost=PARDON_COST):
            await self._reply(ctx, "Stealing attempts cleared.", _GREEN)
        else:
            have = int((await self.bot.db.candy_get(ctx.guild.id, ctx.author.id))["candy"])
            await self._reply(ctx, need_more(have, PARDON_COST, "to clear your stealing attempts"), _RED)

    @candy.command(name="pay", description="Pay another member some of your candy.")
    async def pay(self, ctx: commands.Context, member: discord.Member, amount: commands.Range[int, 1, MAX_AMOUNT]):
        if not await self._gate(ctx):
            return
        if member.id == ctx.author.id:
            await self._reply(ctx, "You can't pay yourself!", _RED)
            return
        if member.bot:
            await self._reply(ctx, "Bots don't want candy.", _RED)
            return
        if await self.bot.db.candy_transfer(ctx.guild.id, ctx.author.id, member.id, amount):
            await self._reply(ctx, f"You paid {amount:,} candy to {member.display_name}.", _GREEN)
        else:
            have = int((await self.bot.db.candy_get(ctx.guild.id, ctx.author.id))["candy"])
            await self._reply(ctx, need_more(have, amount, f"to pay {member.display_name} that much"), _RED)

    # ---- shop ----

    async def _item_autocomplete(self, interaction: discord.Interaction, current: str):
        if interaction.guild_id is None:
            return []
        items = await self.bot.db.candy_shop_list(interaction.guild_id)
        current = current.lower()
        return [
            app_commands.Choice(name=f"{i['name']} — {i['price']:,} candy"[:100], value=i["name"])
            for i in items
            if current in i["name"].lower()
        ][:25]

    @staticmethod
    def _item_line(item) -> str:
        """Name and price on the first line; the description and the small print (stock, role, deadline) beneath."""
        small = []
        if item["stock"] is not None:
            small.append("SOLD OUT" if item["stock"] <= 0 else f"{item['stock']} left")
        if item["role_id"]:
            small.append(f"grants <@&{item['role_id']}>")
        if item["available_until"]:
            small.append(f"ends <t:{item['available_until']}:R>")
        text = f"**#{item['id']} · {item['name']}** — **{item['price']:,}** candy"
        if item["description"]:
            text += f"\n↳ {item['description']}"
        if small:
            text += "\n↳ " + " · ".join(small)
        return text

    @candy.command(name="shop", description="Browse the candy shop.")
    async def shop(self, ctx: commands.Context):
        if not await self._gate(ctx):
            return
        items = await self.bot.db.candy_shop_list(ctx.guild.id)
        if not items:
            tip = " Stock it with `/candy shop_seed` or `/candy shop_add`." if self._is_admin(ctx) else ""
            await ctx.send("The shop is empty right now. Check back soon!" + tip, ephemeral=True)
            return
        row = await self.bot.db.candy_get(ctx.guild.id, ctx.author.id)
        embed = discord.Embed(
            title="Candy Shop",
            description="\n\n".join(self._item_line(i) for i in items),
            colour=_BLUE,
        )
        panel = await self._blackjack_panel(ctx)
        if panel:
            _section(embed, "Top blackjack players", panel)
        embed.set_footer(text=f"You have {row['candy']:,} candy • Buy with /buy <item>")
        await ctx.send(embed=embed, allowed_mentions=_SAFE_MENTIONS)

    @candy.command(name="buy", description="Buy something from the candy shop.")
    @app_commands.describe(item="The item's name (or its # number from /shop)")
    async def buy(self, ctx: commands.Context, *, item: str):
        if not await self._gate(ctx):
            return
        db, g, u = self.bot.db, ctx.guild.id, ctx.author.id
        found = await db.candy_shop_find(g, item)
        if found is None:
            await self._reply(ctx, f"There's no item called \"{item[:60]}\" in the shop. Try /shop.", _RED)
            return

        role = ctx.guild.get_role(int(found["role_id"])) if found["role_id"] else None
        if found["role_id"]:
            if role is None:
                await self._reply(ctx, "That item's role no longer exists. Ask a server manager to fix the shop.", _RED)
                return
            if role in getattr(ctx.author, "roles", []):
                await self._reply(ctx, f"You already have the {role.name} role!", _RED)
                return

        status, _ = await db.candy_shop_buy(g, u, int(found["id"]))
        if status != "ok":
            if status == "funds":
                have = int((await db.candy_get(g, u))["candy"])
                msg = need_more(have, int(found["price"]), f"to buy {found['name']}")
            else:
                msg = {
                    "missing": "That item was just removed from the shop.",
                    "expired": f"{found['name']} is no longer on sale. The season has ended!",
                    "sold_out": f"{found['name']} is sold out!",
                    "owned": f"You already own {found['name']}!",
                }[status]
            await self._reply(ctx, msg, _RED)
            return

        if role is not None:
            try:
                await ctx.author.add_roles(role, reason=f"Candy shop: {found['name']}")
            except (discord.Forbidden, discord.HTTPException):
                await db.candy_shop_refund(g, u, int(found["id"]))
                log.warning("Candy shop could not grant role %s; purchase refunded", role.id, exc_info=True)
                await self._reply(
                    ctx, "I couldn't give you that role (I'm probably missing permissions), so you were refunded.", _RED
                )
                return

        outcome = f"You bought {found['name']}!" + (f" You now have the {role.name} role." if role else "")
        await self._reply(ctx, outcome, _GREEN)
        await self._log_purchase(ctx, found, role)

    @buy.autocomplete("item")
    async def _buy_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self._item_autocomplete(interaction, current)

    async def _log_purchase(self, ctx: commands.Context, item, role) -> None:
        channel_id = self.bot.cfg.CANDY_SHOP_LOG_CHANNEL_ID
        channel = self.bot.get_channel(channel_id) if channel_id else None
        if channel is None:
            return
        todo = "Role granted automatically." if role else "**Perk — someone needs to hand this out.**"
        embed = discord.Embed(
            title="Shop purchase",
            description=f"{ctx.author.mention} bought **{item['name']}** for {item['price']:,} candy.\n{todo}",
            colour=_GREEN,
        )
        try:
            await channel.send(embed=embed, allowed_mentions=_SAFE_MENTIONS)
        except discord.HTTPException:
            log.warning("Could not post shop purchase to the log channel", exc_info=True)

    @candy.command(name="inv", aliases=["inventory"], description="See what you've bought from the shop.")
    async def inventory(self, ctx: commands.Context, member: Optional[discord.Member] = None):
        if not await self._gate(ctx):
            return
        target = member or ctx.author
        rows = await self.bot.db.candy_inventory(ctx.guild.id, target.id)
        who = "You haven't" if target.id == ctx.author.id else f"{target.display_name} hasn't"
        if not rows:
            await ctx.send(f"{who} bought anything yet. Browse the `/shop`!", ephemeral=True)
            return
        lines = []
        for r in rows:
            qty = f" ×{r['quantity']}" if r["quantity"] > 1 else ""
            note = " *(no longer sold)*" if not r["active"] else ""
            lines.append(f"• **{r['name']}**{qty}{note}")
        embed = discord.Embed(title=f"{target.display_name}'s inventory", description="\n".join(lines), colour=_BLUE)
        await ctx.send(embed=embed)

    # ---- admin ----

    @candy.command(name="shop_add", description="(Server managers) Add an item to the shop.")
    @app_commands.describe(
        name="Item name (max 40 characters)",
        price="Cost in candy",
        role="Optional: buying grants this role. Leave empty for a perk you hand out yourself.",
        stock="Optional: how many can be sold in total (default: unlimited)",
        until="Optional: last day it's on sale, YYYY-MM-DD (UTC). After that it can't be bought (owners keep it).",
        description="Optional: what the item is",
    )
    async def shop_add(
        self,
        ctx: commands.Context,
        name: str,
        price: commands.Range[int, 1, MAX_AMOUNT],
        role: Optional[discord.Role] = None,
        stock: commands.Range[int, 1, 100_000] = None,
        until: Optional[str] = None,
        *,
        description: str = "",
    ):
        if not await self._admin_only(ctx):
            return
        name, description = name.strip(), description.strip()
        if not name or len(name) > 40:
            await ctx.send("Item names must be 1-40 characters.", ephemeral=True)
            return
        if len(description) > 150:
            await ctx.send("Descriptions can be at most 150 characters.", ephemeral=True)
            return
        if role is not None:
            problem = self._role_problem(ctx.guild, role)
            if problem:
                await ctx.send(problem, ephemeral=True)
                return
        available_until = None
        if until:
            try:
                available_until = _parse_last_day(until)
            except ValueError as exc:
                await ctx.send(f"`until` must be a future date like 2026-12-31 ({exc}).", ephemeral=True)
                return
        result = await self.bot.db.candy_shop_add(
            ctx.guild.id, name=name, description=description, price=price,
            role_id=role.id if role else None, stock=stock, available_until=available_until,
        )
        if result == "full":
            await ctx.send(f"The shop is full ({CANDY_SHOP_MAX_ITEMS} items). Remove one first.", ephemeral=True)
        elif result == "duplicate":
            await ctx.send(f"There's already an item called \"{name}\".", ephemeral=True)
        else:
            kind = f"grants {role.mention}" if role else "a perk (you hand it out)"
            if available_until:
                kind += f", on sale until <t:{available_until}:f>"
            await ctx.send(
                f"Added **{name}** (#{result}) for {price:,} candy — {kind}.", allowed_mentions=_SAFE_MENTIONS
            )

    @staticmethod
    def _role_problem(guild: discord.Guild, role: discord.Role) -> Optional[str]:
        """Why this role can't be sold (None if it's fine)."""
        if role.is_default() or role.managed:
            return "That role can't be assigned (it's @everyone or managed by an integration/bot)."
        me = guild.me
        if not me.guild_permissions.manage_roles:
            return "I need the **Manage Roles** permission to sell roles."
        if role >= me.top_role:
            return f"I can only hand out roles below my own highest role ({me.top_role.name}). Move my role above it."
        risky = [p for p in _DANGEROUS_PERMS if getattr(role.permissions, p)]
        if risky:
            return f"For safety I won't sell a role with moderation permissions ({', '.join(risky)})."
        return None

    @candy.command(name="shop_seed", description="(Server managers) Add starter perks and Christmas colour roles.")
    @app_commands.describe(until="Last day the Christmas colours are on sale, YYYY-MM-DD UTC (default: Dec 31 if it's December)")
    async def shop_seed(self, ctx: commands.Context, until: Optional[str] = None):
        if not await self._admin_only(ctx):
            return
        db, guild = self.bot.db, ctx.guild
        season_end = None
        if until:
            try:
                season_end = _parse_last_day(until)
            except ValueError as exc:
                await ctx.send(f"`until` must be a future date like 2026-12-31 ({exc}).", ephemeral=True)
                return
        elif datetime.datetime.now(datetime.timezone.utc).month == 12:
            season_end = _parse_last_day(f"{datetime.datetime.now(datetime.timezone.utc).year}-12-31")

        added, skipped = [], []

        # Permanent perks (hand-delivered by you; see CANDY_SHOP_LOG_CHANNEL_ID).
        for name, price, stock, description in STARTER_ITEMS:
            result = await db.candy_shop_add(
                guild.id, name=name, description=description, price=price, role_id=None, stock=stock
            )
            (added if isinstance(result, int) else skipped).append(name if isinstance(result, int) else f"{name} ({result})")

        # Seasonal colour roles: real roles the bot creates, on sale only until the season ends.
        if season_end is None:
            skipped.append("Christmas colours (it isn't December: re-run with `until:` set to the last day of the sale)")
        else:
            on_sale = {i["name"].lower() for i in await db.candy_shop_list(guild.id)}
            for name, colour, price, stock in CHRISTMAS_COLOURS:
                if name.lower() in on_sale:
                    skipped.append(f"{name} (already on sale)")
                    continue
                role = discord.utils.get(guild.roles, name=name)
                created = False
                if role is not None:
                    problem = self._role_problem(guild, role)
                    if problem:
                        skipped.append(f"{name} (a role with that name exists but can't be sold)")
                        continue
                else:
                    if not guild.me.guild_permissions.manage_roles:
                        skipped.append(f"{name} (I need Manage Roles to create it)")
                        continue
                    try:
                        role = await guild.create_role(
                            name=name, colour=discord.Colour(colour), permissions=discord.Permissions.none(),
                            reason="Candy shop: Christmas colour",
                        )
                        created = True
                    except (discord.Forbidden, discord.HTTPException):
                        skipped.append(f"{name} (couldn't create the role)")
                        continue
                result = await db.candy_shop_add(
                    guild.id, name=name, description="A festive name colour. Limited-time Christmas offer!",
                    price=price, role_id=role.id, stock=stock, available_until=season_end,
                )
                if isinstance(result, int):
                    added.append(name)
                else:
                    skipped.append(f"{name} ({result})")
                    if created:  # don't leave an orphan role behind
                        try:
                            await role.delete(reason="Candy shop: could not add item")
                        except discord.HTTPException:
                            pass

        lines = [f"Added {len(added)} item(s): " + (", ".join(added) or "none") + "."]
        if skipped:
            lines.append("Skipped: " + ", ".join(skipped) + ".")
        if season_end:
            lines.append(f"Christmas colours are on sale until <t:{season_end}:f>. Holders keep their colour afterwards.")
        lines.append(
            "Tip: new roles start at the bottom of your role list. Drag the colour roles above any other coloured "
            "roles you want them to override, otherwise the colour won't show. "
            "Perks are handed out by you (set `CANDY_SHOP_LOG_CHANNEL_ID` to get notified)."
        )
        await ctx.send("\n".join(lines))

    @candy.command(name="shop_remove", description="(Server managers) Remove an item from the shop.")
    @app_commands.describe(item="The item's name (or # number)")
    async def shop_remove(self, ctx: commands.Context, *, item: str):
        if not await self._admin_only(ctx):
            return
        found = await self.bot.db.candy_shop_find(ctx.guild.id, item)
        if found is None:
            await ctx.send("No such item in the shop.", ephemeral=True)
            return
        await self.bot.db.candy_shop_remove(ctx.guild.id, int(found["id"]))
        await ctx.send(f"Removed **{found['name']}** from the shop. Existing owners keep it.")

    @shop_remove.autocomplete("item")
    async def _shop_remove_autocomplete(self, interaction: discord.Interaction, current: str):
        return await self._item_autocomplete(interaction, current)

    @candy.command(name="draw", description="(Server managers) Draw the lottery and pay out the pot.")
    async def draw(self, ctx: commands.Context):
        if not await self._admin_only(ctx):
            return
        result = await self.bot.db.candy_lottery_draw(ctx.guild.id)
        if result is None:
            await ctx.send("Nobody has bought a lottery ticket yet.", ephemeral=True)
            return
        winner, pot = result
        await ctx.send(f"The lottery has been drawn! <@{winner}> wins **{pot:,}** candy!")

    @commands.hybrid_command(name="candystats", description="(Server managers) How the candy economy is doing.")
    @commands.guild_only()
    async def candystats(self, ctx: commands.Context):
        if not await self._admin_only(ctx):
            return
        db, g = self.bot.db, ctx.guild.id
        now = now_ts()
        st = await db.candy_stats(g, now - 86400)
        if not st["players"]:
            await ctx.send("Nobody has a candy account yet.", ephemeral=True)
            return
        top = await db.candy_top(g, 5)
        pot = await db.candy_lottery_tickets(g) * CANDY_TICKET_PRICE
        n = int(st["players"])
        # Player nets are the mirror image of the house's result (RPS also removes its fee), so the signs are flipped.
        def house(net: int) -> str:
            return f"{-net:+,}"
        embed = discord.Embed(title="Candy economy", colour=_BLUE)
        embed.description = (
            f"**{n:,}** players · **{int(st['active']):,}** active in the last 24h\n"
            f"**{int(st['total']):,}** candy in circulation · average **{int(st['total']) // n:,}** · richest **{int(st['richest']):,}**\n"
            f"**{int(st['workers']):,}** workers hired · lottery pot **{pot:,}**"
        )
        _section(
            embed, "Gambling (+ means the bot won)",
            (
                f"Coinflip · {int(st['flips']):,} flips · {house(int(st['coinflip_net']))}\n"
                f"Blackjack · {int(st['bj_hands']):,} hands · {house(int(st['blackjack_net']))}\n"
                f"RPS · {int(st['rps_games']):,} matches · fees left the economy: {house(int(st['rps_net']))}\n"
                f"Wheel · {house(int(st['minigame_net']))}"
            ),
        )
        _section(embed, "Richest five", "\n".join(self._board_rows("balance", top)) or "-")
        embed.set_footer(text="Growing fast? Raise prices or lower rewards. Shrinking? Do the opposite.")
        await ctx.send(embed=embed, ephemeral=True, allowed_mentions=_SAFE_MENTIONS)

    @candy.command(name="grant", description="(Server managers) Give a member free candy.")
    async def grant(self, ctx: commands.Context, member: discord.Member, amount: commands.Range[int, 1, MAX_AMOUNT]):
        if not await self._admin_only(ctx):
            return
        if member.bot:
            await ctx.send("Bots don't carry candy.", ephemeral=True)
            return
        await self.bot.db.candy_update(ctx.guild.id, member.id, candy=amount)
        await self._reply(ctx, f"Granted {amount:,} candy to {member.display_name}.", _GREEN, member=member)

    @candy.command(
        name="reset",
        description=f"(Server managers) Reset EVERY balance to {CANDY_STARTING_BALANCE} x multiplier.",
    )
    async def reset(self, ctx: commands.Context, confirm: bool = False):
        if not await self._admin_only(ctx):
            return
        if not confirm:
            await ctx.send(
                "This resets **everyone's** balance. Run it again with `confirm` set to true to proceed.",
                ephemeral=True,
            )
            return
        n = await self.bot.db.candy_reset_all(ctx.guild.id)
        await ctx.send(f"Done. Reset {n} balance(s) to {CANDY_STARTING_BALANCE:,} x multiplier.")

    # ------------------------------------------------------------------
    # Background loops
    # ------------------------------------------------------------------

    @tasks.loop(minutes=60)
    async def _worker_loop(self):
        # current_loop == 0 is the run that fires right at startup; skip it so a
        # redeploy doesn't hand everyone a free hour of worker pay.
        if self._worker_loop.current_loop == 0:
            return
        try:
            await self.bot.db.candy_pay_workers(WORKER_YIELD)
        except Exception:
            log.exception("Candy worker payout failed")

    @_worker_loop.before_loop
    async def _before_worker_loop(self):
        await self.bot.wait_until_ready()

    @staticmethod
    def _pick_drop_channel(ids: list[int], last: Optional[int]) -> int:
        """A random drop channel, never the one used last time (when there is a choice), so drops keep moving around."""
        choices = [i for i in ids if i != last] or list(ids)
        return random.choice(choices)

    @tasks.loop(minutes=60)
    async def _drop_loop(self):
        if self._drop_loop.current_loop == 0:
            return
        try:
            await asyncio.sleep(random.uniform(0, DROP_JITTER * self.bot.cfg.CANDY_DROP_INTERVAL_MINUTES * 60))
            cid = self._pick_drop_channel(self.bot.cfg.CANDY_DROP_CHANNEL_IDS, self._last_drop_channel)
            self._last_drop_channel = cid
            channel = self.bot.get_channel(cid)
            if channel is None:
                return
            amount = random.randint(*DROP_RANGE)
            timeout = min(self.bot.cfg.CANDY_DROP_INTERVAL_MINUTES * 60, 3600)
            view = _ClaimView(self, amount, timeout=timeout)
            embed = discord.Embed(
                title="Happy Holidays!",
                description=f"Be the first to press the button to claim **{amount:,}** candy!",
                colour=_GREEN,
            )
            view.message = await channel.send(embed=embed, view=view)
        except Exception:
            log.exception("Candy gift drop failed")

    @_drop_loop.before_loop
    async def _before_drop_loop(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(CandyCog(bot))
