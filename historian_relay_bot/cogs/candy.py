from __future__ import annotations

import logging
import math
import random
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from historian_relay_bot.db import CANDY_SHOP_MAX_ITEMS, CANDY_STARTING_BALANCE, CANDY_TICKET_PRICE, now_ts

log = logging.getLogger("historian_relay.candy")

# --- Economy tuning (ported from the original candy event; see README) ---
WORK_COOLDOWN_S = 5 * 60
WORK_RANGE = (50, 100)  # x multiplier
RARE_GEM_ODDS = 101  # 1-in-101 chance of a rare gem on /candy work
DAILY_COOLDOWN_S = 20 * 3600
DAILY_RANGE = (500, 1500)  # x multiplier
UPGRADE_BASE_COST = 1000
UPGRADE_STEP_COST = 2000  # x current multiplier
MAX_MULTIPLIER = 10
WORKER_COST = 100
MAX_WORKERS = 100
SHIELD_COST_PER_WORKER_HOUR = 5  # x (workers + 1) x hours
MAX_SHIELD_HOURS = 720
PARDON_COST = 1000
FAILED_STEAL_FINE = 300
DROP_RANGE = (1000, 5000)
LEADERBOARD_SIZE = 10
_MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}
# Render <@id> mentions as names without pinging anyone.
_SAFE_MENTIONS = discord.AllowedMentions.none()
MAX_AMOUNT = 1_000_000_000

# A shop must never be able to hand out moderation power, even if a manager picks such a role by mistake.
_DANGEROUS_PERMS = (
    "administrator", "manage_guild", "manage_roles", "manage_channels", "manage_messages", "manage_webhooks",
    "kick_members", "ban_members", "moderate_members", "mention_everyone",
)

_RED = discord.Colour.red()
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
        embed = discord.Embed(
            title="🎁 Gift claimed!",
            description=f"🍬 **{interaction.user.display_name}** claimed **{self.amount:,}** candy! 🍬",
            colour=_GREEN,
        )
        await interaction.response.edit_message(embed=embed, view=None)

    async def on_timeout(self) -> None:
        if self.claimed or self.message is None:
            return
        embed = discord.Embed(title="🎁 Gift expired", description="😔 Nobody claimed the candy in time!", colour=_RED)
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

    def _profile_embed(self, member: discord.abc.User, row, title: str, colour: discord.Colour) -> discord.Embed:
        now = now_ts()
        shield = f"Shielded until <t:{row['shield_until']}:R>" if row["shield_until"] > now else "No active shield"
        description = (
            f"**{member.display_name}**'s balance: {row['candy']:,} candy 🍬\n"
            f"Stealing attempts: {row['stealing_attempts']}\n"
            f"Candy multiplier: {row['multiplier']}x\n"
            f"Number of gifts claimed: {row['gifts_claimed']}\n"
            f"This user has been robbed {row['stolen_from']} time(s).\n"
            f"This user has {row['worker_count']} worker(s).\n"
            f"{shield}"
        )
        embed = discord.Embed(title=title, description=description, colour=colour)
        embed.set_thumbnail(url=member.display_avatar.url)
        return embed

    async def _reply(self, ctx: commands.Context, title: str, colour: discord.Colour, member: Optional[discord.abc.User] = None):
        """Send `title` above a profile card (the caller's by default). Failures are ephemeral on slash."""
        member = member or ctx.author
        row = await self.bot.db.candy_get(ctx.guild.id, member.id)
        await ctx.send(embed=self._profile_embed(member, row, title, colour), ephemeral=(colour == _RED))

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
        await ctx.send(embed=self._profile_embed(target, row, title, _BLUE))

    @candy.command(name="leaderboard", description="See the richest candy hoarders in the server.")
    async def leaderboard(self, ctx: commands.Context):
        if not await self._gate(ctx):
            return
        db, g = self.bot.db, ctx.guild.id
        top = await db.candy_top(g, LEADERBOARD_SIZE)
        if not top:
            await ctx.send("Nobody has any candy yet. Be the first with `/candy work`!", ephemeral=True)
            return
        lines = []
        for rank, r in enumerate(top, start=1):
            extras = []
            if r["multiplier"] > 1:
                extras.append(f"{r['multiplier']}x")
            if r["worker_count"]:
                extras.append(f"{r['worker_count']} workers")
            suffix = f" *({', '.join(extras)})*" if extras else ""
            lines.append(f"{_MEDALS.get(rank, f'**{rank}.**')} <@{r['user_id']}> — {r['candy']:,} 🍬{suffix}")
        embed = discord.Embed(title="🍬 Candy Leaderboard", description="\n".join(lines), colour=_BLUE)
        mine = await db.candy_rank(g, ctx.author.id)
        if mine and mine[0] > LEADERBOARD_SIZE:
            embed.set_footer(text=f"Your rank: #{mine[0]} of {mine[1]}")
        await ctx.send(embed=embed, allowed_mentions=_SAFE_MENTIONS)

    @candy.command(name="help", description="How the candy economy works.")
    async def help_cmd(self, ctx: commands.Context):
        if not await self._gate(ctx):
            return
        embed = discord.Embed(title="🍬 Candy event", colour=_BLUE)
        embed.description = (
            "`leaderboard` — the richest members in the server\n\n"
            "**Earn**\n"
            f"`work` — mine gems every {WORK_COOLDOWN_S // 60} min ({WORK_RANGE[0]}-{WORK_RANGE[1]} x multiplier)\n"
            f"`daily` — claim every {DAILY_COOLDOWN_S // 3600}h ({DAILY_RANGE[0]}-{DAILY_RANGE[1]} x multiplier)\n"
            f"`buy_worker` — {WORKER_COST} candy each (max {MAX_WORKERS}); each earns your multiplier in candy per hour\n"
            f"`upgrade` — +1 multiplier (max {MAX_MULTIPLIER}), costs {UPGRADE_BASE_COST} + {UPGRADE_STEP_COST} x current multiplier\n"
            "Watch for hourly gift drops and press the button first!\n\n"
            "**Spend**\n"
            "`shop` — browse roles and perks; `buy <item>` to purchase; `inventory` shows what you own\n\n"
            "**Gamble**\n"
            "`coinflip <amount>` — 50/50 double or nothing\n"
            f"`ticket <n>` — lottery tickets, {CANDY_TICKET_PRICE} candy each. `pot` shows the pot.\n\n"
            "**Mischief**\n"
            "`steal @user <amount>` — risky! Stealing about a fifth of their balance is a coin flip\n"
            f"`shield <hours>` — block thieves; costs (workers + 1) x {SHIELD_COST_PER_WORKER_HOUR} candy per hour\n"
            f"`pardon` — wipe your stealing attempts for {PARDON_COST} candy\n"
            "`pay @user <amount>` — send candy to a friend\n\n"
            "Use these as `/candy <command>` or `!candy <command>`."
        )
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
        earned = random.randint(*WORK_RANGE) * int(row["multiplier"])
        if random.randint(0, RARE_GEM_ODDS - 1) == 0:
            earned = (earned + 20) * 20
            title = f"🍬 You found a rare gem and earned {earned:,} candy! 🍬"
        else:
            title = f"🍬 You mined for gems and earned {earned:,} candy! 🍬"
        await db.candy_update(g, u, candy=earned, work_count=1)
        await self._reply(ctx, title, _GREEN)

    @candy.command(name="daily", description="Claim your daily reward!")
    async def daily(self, ctx: commands.Context):
        if not await self._gate(ctx):
            return
        db, g, u = self.bot.db, ctx.guild.id, ctx.author.id
        row = await db.candy_get(g, u)
        now = now_ts()
        if not await db.candy_claim_cooldown(g, u, "last_daily_ts", now, DAILY_COOLDOWN_S):
            row = await db.candy_get(g, u)
            wait = row["last_daily_ts"] + DAILY_COOLDOWN_S - now
            await self._reply(ctx, f"You can claim your daily reward in {_fmt_wait(wait)}!", _RED)
            return
        earned = random.randint(*DAILY_RANGE) * int(row["multiplier"])
        await db.candy_update(g, u, candy=earned)
        await self._reply(ctx, f"You've earned {earned:,} candy!", _GREEN)

    @candy.command(name="buy_worker", description="Buy workers (100 candy each) that earn candy every hour.")
    async def buy_worker(self, ctx: commands.Context, number: commands.Range[int, 1, MAX_WORKERS]):
        if not await self._gate(ctx):
            return
        db, g, u = self.bot.db, ctx.guild.id, ctx.author.id
        if await db.candy_buy_workers(g, u, number=number, unit_cost=WORKER_COST, max_workers=MAX_WORKERS):
            await self._reply(ctx, f"Successfully bought {number} worker(s)!", _GREEN)
            return
        row = await db.candy_get(g, u)
        if row["worker_count"] + number > MAX_WORKERS:
            msg = f"You can't have more than {MAX_WORKERS} workers (you have {row['worker_count']})."
        else:
            msg = f"Insufficient funds. {number} worker(s) cost {number * WORKER_COST:,} candy."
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
            await self._reply(ctx, f"Insufficient funds. You need {cost:,} candy!", _RED)

    # ---- gambling ----

    @candy.command(name="coinflip", description="50/50: double your bet or lose it.")
    async def coinflip(self, ctx: commands.Context, amount: commands.Range[int, 1, MAX_AMOUNT]):
        if not await self._gate(ctx):
            return
        won = random.random() < 0.5
        ok = await self.bot.db.candy_update(
            ctx.guild.id, ctx.author.id, candy=amount if won else -amount, gambling_count=1, require_candy=amount
        )
        if not ok:
            await self._reply(ctx, "Insufficient funds.", _RED)
        elif won:
            await self._reply(ctx, f"You won {amount:,} candy!", _GREEN)
        else:
            await self._reply(ctx, f"You lost {amount:,} candy!", _RED)

    @candy.command(name="ticket", description="Buy lottery tickets (25 candy each).")
    async def ticket(self, ctx: commands.Context, tickets: commands.Range[int, 1, 10_000]):
        if not await self._gate(ctx):
            return
        if await self.bot.db.candy_lottery_buy(ctx.guild.id, ctx.author.id, tickets):
            await self._reply(ctx, f"Successfully bought {tickets} ticket(s)!", _GREEN)
        else:
            await self._reply(ctx, f"Insufficient funds. {tickets} ticket(s) cost {tickets * CANDY_TICKET_PRICE:,} candy.", _RED)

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
        chance = steal_success_chance(amount, int(victim["candy"]), int(robber["stealing_attempts"]))
        await db.candy_update(g, u, stealing_attempts=1)

        if random.random() < chance and await db.candy_transfer(g, member.id, u, amount):
            await db.candy_update(g, member.id, stolen_from=1)
            await self._reply(ctx, f"🍬 You stole {amount:,} candy from {member.display_name}! 🍬", _GREEN)
            return

        fine = min(FAILED_STEAL_FINE, int(robber["candy"]))
        if fine > 0:
            await db.candy_transfer(g, u, member.id, fine)
        await self._reply(
            ctx, f"You failed and had to pay a fine of {fine:,} candy to {member.display_name}!", _RED
        )

    @candy.command(name="shield", description="Protect yourself from stealing. Costs (workers + 1) x 5 candy per hour.")
    async def shield(self, ctx: commands.Context, hours: commands.Range[int, 1, MAX_SHIELD_HOURS]):
        if not await self._gate(ctx):
            return
        db, g, u = self.bot.db, ctx.guild.id, ctx.author.id
        row = await db.candy_get(g, u)
        cost = hours * (int(row["worker_count"]) + 1) * SHIELD_COST_PER_WORKER_HOUR
        if not await db.candy_buy_shield(
            g, u, hours=hours, now=now_ts(), cost_per_worker_hour=SHIELD_COST_PER_WORKER_HOUR
        ):
            await self._reply(ctx, f"Insufficient funds. {hours} hour(s) of shield cost {cost:,} candy.", _RED)
            return
        row = await db.candy_get(g, u)
        left = math.ceil((row["shield_until"] - now_ts()) / 3600)
        await self._reply(ctx, f"You are shielded against robbers for {left} hour(s)!", _GREEN)

    @candy.command(name="pardon", description="Clear your stealing attempts for 1000 candy.")
    async def pardon(self, ctx: commands.Context):
        if not await self._gate(ctx):
            return
        if await self.bot.db.candy_clear_stealing_attempts(ctx.guild.id, ctx.author.id, cost=PARDON_COST):
            await self._reply(ctx, "Stealing attempts cleared.", _GREEN)
        else:
            await self._reply(ctx, "Insufficient funds. Maybe try stealing?", _RED)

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
            await self._reply(ctx, "Insufficient funds.", _RED)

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
        bits = [f"**{item['price']:,}** 🍬"]
        if item["stock"] is not None:
            bits.append("SOLD OUT" if item["stock"] <= 0 else f"{item['stock']} left")
        if item["role_id"]:
            bits.append(f"grants <@&{item['role_id']}>")
        text = f"**#{item['id']} · {item['name']}** — " + " · ".join(bits)
        if item["description"]:
            text += f"\n{item['description']}"
        return text

    @candy.command(name="shop", description="Browse the candy shop.")
    async def shop(self, ctx: commands.Context):
        if not await self._gate(ctx):
            return
        items = await self.bot.db.candy_shop_list(ctx.guild.id)
        if not items:
            tip = " Add items with `/candy shop_add`." if self._is_admin(ctx) else ""
            await ctx.send("The shop is empty right now. Check back soon!" + tip, ephemeral=True)
            return
        row = await self.bot.db.candy_get(ctx.guild.id, ctx.author.id)
        embed = discord.Embed(
            title="🛍️ Candy Shop",
            description="\n\n".join(self._item_line(i) for i in items),
            colour=_BLUE,
        )
        embed.set_footer(text=f"You have {row['candy']:,} candy • Buy with /candy buy <item>")
        await ctx.send(embed=embed, allowed_mentions=_SAFE_MENTIONS)

    @candy.command(name="buy", description="Buy something from the candy shop.")
    @app_commands.describe(item="The item's name (or its # number from /candy shop)")
    async def buy(self, ctx: commands.Context, *, item: str):
        if not await self._gate(ctx):
            return
        db, g, u = self.bot.db, ctx.guild.id, ctx.author.id
        found = await db.candy_shop_find(g, item)
        if found is None:
            await self._reply(ctx, f"There's no item called \"{item[:60]}\" in the shop. Try /candy shop.", _RED)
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
            msg = {
                "missing": "That item was just removed from the shop.",
                "sold_out": f"{found['name']} is sold out!",
                "owned": f"You already own {found['name']}!",
                "funds": f"Insufficient funds. {found['name']} costs {found['price']:,} candy.",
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
            title="🛍️ Shop purchase",
            description=f"{ctx.author.mention} bought **{item['name']}** for {item['price']:,} candy.\n{todo}",
            colour=_GREEN,
        )
        try:
            await channel.send(embed=embed, allowed_mentions=_SAFE_MENTIONS)
        except discord.HTTPException:
            log.warning("Could not post shop purchase to the log channel", exc_info=True)

    @candy.command(name="inventory", description="See what you've bought from the shop.")
    async def inventory(self, ctx: commands.Context, member: Optional[discord.Member] = None):
        if not await self._gate(ctx):
            return
        target = member or ctx.author
        rows = await self.bot.db.candy_inventory(ctx.guild.id, target.id)
        who = "You haven't" if target.id == ctx.author.id else f"{target.display_name} hasn't"
        if not rows:
            await ctx.send(f"{who} bought anything yet. Browse the `/candy shop`!", ephemeral=True)
            return
        lines = []
        for r in rows:
            qty = f" ×{r['quantity']}" if r["quantity"] > 1 else ""
            note = " *(no longer sold)*" if not r["active"] else ""
            lines.append(f"• **{r['name']}**{qty}{note}")
        embed = discord.Embed(title=f"🎒 {target.display_name}'s inventory", description="\n".join(lines), colour=_BLUE)
        await ctx.send(embed=embed)

    # ---- admin ----

    @candy.command(name="shop_add", description="(Server managers) Add an item to the shop.")
    @app_commands.describe(
        name="Item name (max 40 characters)",
        price="Cost in candy",
        role="Optional: buying grants this role. Leave empty for a perk you hand out yourself.",
        stock="Optional: how many can be sold in total (default: unlimited)",
        description="Optional: what the item is",
    )
    async def shop_add(
        self,
        ctx: commands.Context,
        name: str,
        price: commands.Range[int, 1, MAX_AMOUNT],
        role: Optional[discord.Role] = None,
        stock: commands.Range[int, 1, 100_000] = None,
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
        result = await self.bot.db.candy_shop_add(
            ctx.guild.id, name=name, description=description, price=price,
            role_id=role.id if role else None, stock=stock,
        )
        if result == "full":
            await ctx.send(f"The shop is full ({CANDY_SHOP_MAX_ITEMS} items). Remove one first.", ephemeral=True)
        elif result == "duplicate":
            await ctx.send(f"There's already an item called \"{name}\".", ephemeral=True)
        else:
            kind = f"grants {role.mention}" if role else "a perk (you hand it out)"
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
        await ctx.send(f"🎟️ The lottery has been drawn! <@{winner}> wins **{pot:,}** candy! 🍬")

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
            await self.bot.db.candy_pay_workers()
        except Exception:
            log.exception("Candy worker payout failed")

    @_worker_loop.before_loop
    async def _before_worker_loop(self):
        await self.bot.wait_until_ready()

    @tasks.loop(minutes=60)
    async def _drop_loop(self):
        if self._drop_loop.current_loop == 0:
            return
        try:
            channel = self.bot.get_channel(random.choice(self.bot.cfg.CANDY_DROP_CHANNEL_IDS))
            if channel is None:
                return
            amount = random.randint(*DROP_RANGE)
            timeout = min(self.bot.cfg.CANDY_DROP_INTERVAL_MINUTES * 60, 3600)
            view = _ClaimView(self, amount, timeout=timeout)
            embed = discord.Embed(
                title="🎁 Happy Holidays!",
                description=f"Be the first to press the button to claim **{amount:,}** candy! 🍬",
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
