from __future__ import annotations

import asyncio
import datetime
import logging
import random
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

log = logging.getLogger("historian_relay.anniversary")

CAKE_CANDLE_COUNT = 1  # Solo test. Set to 5 for the celebration.
MAX_PENDING_CAPSULES_PER_USER = 3
MAX_CAPSULE_MESSAGE_LENGTH = 1000
MIN_CAPSULE_YEARS = 1
MAX_CAPSULE_YEARS = 10
OLDTIMERS_LIMIT = 10

# Renders member mentions as text without actually pinging them.
_SAFE_MENTIONS = discord.AllowedMentions(users=False, roles=False, everyone=False)

# (duration in days, label) — a pool of historical spans to compare the
# server's age against on /anniversary. A handful of the closest matches are
# picked at random each time so the fun fact varies between calls.
HISTORICAL_SPANS: list[tuple[int, str]] = [
    (7, "the Six-Day War"),
    (13, "the Cuban Missile Crisis"),
    (21, "the Falklands War"),
    (63, "the Warsaw Uprising"),
    (78, "NATO's Kosovo air campaign"),
    (100, "the Hundred Days Offensive that helped end World War I"),
    (111, "Napoleon's Hundred Days before Waterloo"),
    (127, "the Siege of Mafeking"),
    (300, "Napoleon's exile on Elba"),
    (318, "the Reign of Terror"),
    (326, "the reign of King Edward VIII"),
    (334, "the Berlin Airlift"),
    (584, "the Paris Commune and its aftermath"),
    (793, "the construction of the Eiffel Tower"),
    (872, "the Siege of Leningrad"),
    (1000, "the Siege of Troy, as later historians estimated it"),
    (1095, "the Korean War"),
    (1095, "the Spanish Civil War"),
    (1095, "NASA's Apollo program moon landings (Apollo 11 through 17)"),
    (1278, "the Bronze Age Collapse's fastest phase, by some estimates"),
    (1461, "World War I"),
    (1461, "the American Civil War"),
    (1461, "the Manhattan Project"),
    (1826, "the First Barbary War"),
    (1826, "the Russian Civil War"),
    (1826, "the construction of the Hoover Dam"),
    (1826, "the reign of Queen Mary I of England"),
    (1826, "the span from Ireland's Easter Rising to the founding of the Irish Free State"),
    (2130, "Finland's Winter War and Continuation War against the Soviet Union, combined"),
    (2192, "World War II"),
    (2556, "the California Gold Rush"),
    (2922, "Julius Caesar's conquest of Gaul"),
    (3287, "the Napoleonic Wars' final decade"),
    (3653, "the French Revolution"),
    (3653, "the Trojan War, by Homer's telling"),
    (3653, "China's Cultural Revolution"),
    (4018, "the United States' military involvement in the Vietnam War"),
    (4383, "Christopher Columbus's four voyages to the Americas"),
    (4747, "Prohibition in the United States"),
    (5114, "the Weimar Republic"),
    (5479, "the Viking raid era's opening phase (Lindisfarne to the first Danelaw settlements)"),
    (6209, "the Second Punic War between Rome and Carthage"),
    (7305, "the construction of the Great Pyramid of Giza"),
    (8030, "the Reconquista's final push (fall of Córdoba to the fall of Granada)"),
    (9861, "the Peloponnesian War"),
    (10957, "the Thirty Years' War"),
    (12775, "the Crusader states' hold on Jerusalem (First Crusade to Saladin's capture of the city)"),
    (16071, "the Roman Republic's existence after the fall of the Decemvirate, by some reckonings"),
    (42367, "the Hundred Years' War"),
]

# How many of the closest-matching spans to randomly choose between.
HISTORICAL_SPAN_CANDIDATES = 8

# (days of membership below this, nickname) — first match wins, in order.
TENURE_TIERS: list[tuple[int, str]] = [
    (30, "Fresh Meat 🐣"),
    (182, "Newbie 🌱"),
    (365, "Getting Comfortable 🙂"),
    (730, "Regular 🎖️"),
    (1460, "Veteran 🏛️"),
]
TENURE_TIER_FALLBACK = "Old AF 💀"  # 4+ years


def _tenure_label(tenure_days: int) -> str:
    for threshold, label in TENURE_TIERS:
        if tenure_days < threshold:
            return label
    return TENURE_TIER_FALLBACK


def _humanize_age(delta: datetime.timedelta) -> str:
    years, remaining_days = divmod(delta.days, 365)
    parts = []
    if years:
        parts.append(f"{years} year{'s' if years != 1 else ''}")
    parts.append(f"{remaining_days} day{'s' if remaining_days != 1 else ''}")
    return " and ".join(parts)


def _random_historical_span(target_days: int) -> str:
    ranked = sorted(HISTORICAL_SPANS, key=lambda item: abs(item[0] - target_days))
    candidates = ranked[:HISTORICAL_SPAN_CANDIDATES]
    _, label = random.choice(candidates)
    return label


class CakeView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=3600)
        self.participants: list[int] = []
        self.lock = asyncio.Lock()
        self.message: discord.PartialMessage | None = None

    def cake_text(self, participants: list[int]) -> str:
        candles_left = CAKE_CANDLE_COUNT - len(participants)
        if candles_left:
            candles = "🕯️" * candles_left
            instructions = (
                "One candle, one wish!"
                if CAKE_CANDLE_COUNT == 1
                else f"{CAKE_CANDLE_COUNT} people, one candle each. Make a wish!"
            )
            return f"## 🎂 5th Anniversary Cake\n{candles}\n{instructions}"
        names = ", ".join(f"<@{user_id}>" for user_id in participants)
        return f"## 🎉 Happy 5 years!\nThanks for helping make a wish, {names}!"

    @discord.ui.button(label="Blow out a candle", emoji="🕯️", style=discord.ButtonStyle.primary)
    async def blow_out(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        async with self.lock:
            if len(self.participants) == CAKE_CANDLE_COUNT or self.is_finished():
                return await interaction.followup.send("The cake is finished!", ephemeral=True)
            user_id = interaction.user.id
            if user_id in self.participants:
                return await interaction.followup.send("You already blew out a candle!", ephemeral=True)
            participants = [*self.participants, user_id]
            complete = len(participants) == CAKE_CANDLE_COUNT
            await interaction.edit_original_response(
                content=self.cake_text(participants),
                view=None if complete else self,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            self.participants = participants
            if complete:
                self.stop()

    async def on_timeout(self) -> None:
        async with self.lock:
            if self.message is not None and len(self.participants) < CAKE_CANDLE_COUNT:
                try:
                    await self.message.edit(content="🎂 The anniversary cake has closed.", view=None)
                except discord.HTTPException:
                    log.debug("Could not close the anniversary cake", exc_info=True)


class AnniversaryCog(commands.Cog):
    """Standalone anniversary-themed features, independent of GuessYear:

    - /cake (+ !cake): an interactive anniversary cake.
    - /anniversary (+ !anniversary): a server-age celebration card.
    - /timecapsule (+ !timecapsule): seal a message that gets publicly
      revealed N years later (the prefix form always seals for 1 year).
    - /tenure (+ !tenure): how long you've been a member relative to the
      server's whole history, plus a tenure nickname (no role involved).
    - /oldtimers (+ !oldtimers): leaderboard of the longest-serving members
      still in the server.
    """

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        if self.bot.cfg.TIME_CAPSULE_CHANNEL_ID and not self._reveal_loop.is_running():
            self._reveal_loop.start()

    async def cog_unload(self) -> None:
        self._reveal_loop.cancel()

    # --------------------------
    # /anniversary
    # --------------------------

    def _build_anniversary_embed(self, guild: discord.Guild) -> discord.Embed:
        now = discord.utils.utcnow()
        age = now - guild.created_at
        years = age.days // 365

        embed = discord.Embed(
            title=f"🎉 {years} Year{'s' if years != 1 else ''} of History!",
            description=f"**{guild.name}** has been running for {_humanize_age(age)}.",
            color=discord.Color.gold(),
            timestamp=now,
        )
        embed.add_field(
            name="Founded",
            value=discord.utils.format_dt(guild.created_at, style="D"),
            inline=True,
        )
        embed.add_field(name="Members", value=str(guild.member_count), inline=True)

        fun_fact_label = _random_historical_span(age.days)
        embed.add_field(
            name="Fun Fact",
            value=f"That's about as long as **{fun_fact_label}** lasted.",
            inline=False,
        )

        embed.set_footer(text="Here's to many more years of history.")
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        return embed

    @app_commands.command(name="cake", description="Blow out candles for the server anniversary.")
    @app_commands.guild_only()
    async def cake(self, interaction: discord.Interaction) -> None:
        view = CakeView()
        await interaction.response.send_message(view.cake_text([]), view=view)
        message = await interaction.original_response()
        view.message = discord.PartialMessage(channel=message.channel, id=message.id)

    @commands.command(name="cake")
    async def cake_text_cmd(self, ctx: commands.Context) -> None:
        if not ctx.guild:
            return

        view = CakeView()
        view.message = await ctx.send(view.cake_text([]), view=view)

    @app_commands.command(name="anniversary", description="Celebrate how long this server has been running.")
    async def anniversary_slash(self, interaction: discord.Interaction):
        if not interaction.guild:
            return await interaction.response.send_message("Server only.", ephemeral=True)
        await interaction.response.send_message(embed=self._build_anniversary_embed(interaction.guild))

    @commands.command(name="anniversary")
    async def anniversary_text_cmd(self, ctx: commands.Context):
        if not ctx.guild:
            return
        await ctx.send(embed=self._build_anniversary_embed(ctx.guild))

    # --------------------------
    # /timecapsule
    # --------------------------

    async def _seal_capsule(self, *, guild_id: int, user_id: int, message: str, years: int) -> str:
        """Validates and stores a capsule. Returns the reply text either way."""
        if not self.bot.cfg.TIME_CAPSULE_CHANNEL_ID:
            return "The time capsule isn't set up on this server yet."

        message = message.strip()
        if not message:
            return "Your message can't be empty."
        if len(message) > MAX_CAPSULE_MESSAGE_LENGTH:
            return f"Your message must be {MAX_CAPSULE_MESSAGE_LENGTH} characters or fewer."
        if not (MIN_CAPSULE_YEARS <= years <= MAX_CAPSULE_YEARS):
            return f"Years must be between {MIN_CAPSULE_YEARS} and {MAX_CAPSULE_YEARS}."

        pending = await self.bot.db.time_capsule_count_pending(guild_id, user_id)
        if pending >= MAX_PENDING_CAPSULES_PER_USER:
            return (
                f"You already have {pending} sealed capsule(s) waiting — the limit is "
                f"{MAX_PENDING_CAPSULES_PER_USER} at a time."
            )

        now = discord.utils.utcnow()
        unlock_at = now + datetime.timedelta(days=years * 365)
        await self.bot.db.time_capsule_create(
            guild_id=guild_id,
            user_id=user_id,
            message=message,
            unlock_at=int(unlock_at.timestamp()),
        )
        return f"🔒 Sealed! This will be revealed on {discord.utils.format_dt(unlock_at, style='D')}."

    @app_commands.command(name="timecapsule", description="Seal a message to be publicly revealed years from now.")
    @app_commands.describe(
        message=f"Your message (max {MAX_CAPSULE_MESSAGE_LENGTH} characters)",
        years=f"How many years until it's revealed (default 1, {MIN_CAPSULE_YEARS}-{MAX_CAPSULE_YEARS})",
    )
    async def timecapsule(self, interaction: discord.Interaction, message: str, years: Optional[int] = 1):
        if not interaction.guild:
            return await interaction.response.send_message("Server only.", ephemeral=True)

        reply = await self._seal_capsule(
            guild_id=interaction.guild_id,
            user_id=interaction.user.id,
            message=message,
            years=years if years is not None else 1,
        )
        await interaction.response.send_message(reply, ephemeral=True)

    @commands.command(name="timecapsule")
    async def timecapsule_text_cmd(self, ctx: commands.Context, *, message: str = ""):
        if not ctx.guild:
            return
        if not message.strip():
            return await ctx.send("Usage: `!timecapsule <your message>` — revealed here in 1 year.")

        reply = await self._seal_capsule(guild_id=ctx.guild.id, user_id=ctx.author.id, message=message, years=1)
        await ctx.send(reply)

    @tasks.loop(minutes=30)
    async def _reveal_loop(self) -> None:
        channel_id = self.bot.cfg.TIME_CAPSULE_CHANNEL_ID
        if not channel_id:
            return

        now = int(discord.utils.utcnow().timestamp())
        for guild in list(self.bot.guilds):
            try:
                due = await self.bot.db.time_capsule_due(guild.id, now)
                if not due:
                    continue

                channel = self.bot.get_channel(channel_id)
                if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                    continue

                embed = discord.Embed(
                    title="📬 A Time Capsule Has Opened!",
                    color=discord.Color.purple(),
                    timestamp=discord.utils.utcnow(),
                )
                for row in due:
                    sealed_on = discord.utils.format_dt(
                        datetime.datetime.fromtimestamp(int(row["created_at"]), tz=datetime.timezone.utc),
                        style="D",
                    )
                    embed.add_field(
                        name=f"From <@{row['user_id']}> — sealed {sealed_on}",
                        value=str(row["message"])[:1024],
                        inline=False,
                    )
                await channel.send(embed=embed)
                await self.bot.db.time_capsule_mark_revealed([int(row["id"]) for row in due])
            except Exception:
                log.exception("Time capsule reveal failed for guild %s", guild.id)

    @_reveal_loop.before_loop
    async def _before_reveal_loop(self) -> None:
        await self.bot.wait_until_ready()

    # --------------------------
    # /tenure
    # --------------------------

    def _build_tenure_embed(self, guild: discord.Guild, member: discord.Member) -> discord.Embed:
        now = discord.utils.utcnow()
        server_age = now - guild.created_at
        tenure = now - member.joined_at

        pct = (tenure / server_age) * 100 if server_age.total_seconds() > 0 else 100.0
        pct = max(0.0, min(100.0, pct))
        label = _tenure_label(tenure.days)

        embed = discord.Embed(
            title=label,
            description=(
                f"**{member.display_name}** has been here for {_humanize_age(tenure)} — "
                f"that's **{pct:.0f}%** of this server's entire history."
            ),
            color=discord.Color.blue(),
        )
        embed.add_field(name="Joined", value=discord.utils.format_dt(member.joined_at, style="D"), inline=True)
        embed.add_field(name="Server Founded", value=discord.utils.format_dt(guild.created_at, style="D"), inline=True)
        return embed

    @app_commands.command(name="tenure", description="See how long you've been here relative to the server's whole history.")
    async def tenure_slash(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message("Server only.", ephemeral=True)
        if interaction.user.joined_at is None:
            return await interaction.response.send_message("Couldn't figure out when you joined.", ephemeral=True)

        await interaction.response.send_message(embed=self._build_tenure_embed(interaction.guild, interaction.user))

    @commands.command(name="tenure")
    async def tenure_text_cmd(self, ctx: commands.Context):
        if not ctx.guild or not isinstance(ctx.author, discord.Member):
            return
        if ctx.author.joined_at is None:
            return await ctx.send("Couldn't figure out when you joined.")

        await ctx.send(embed=self._build_tenure_embed(ctx.guild, ctx.author))

    # --------------------------
    # /oldtimers
    # --------------------------

    def _build_oldtimers_embed(self, guild: discord.Guild) -> discord.Embed:
        now = discord.utils.utcnow()
        members = [m for m in guild.members if not m.bot and m.joined_at is not None]
        members.sort(key=lambda m: m.joined_at)
        top = members[:OLDTIMERS_LIMIT]

        embed = discord.Embed(
            title="🏺 Old Timers",
            description=f"The {len(top)} longest-serving members still in **{guild.name}**.",
            color=discord.Color.dark_gold(),
        )
        if not top:
            embed.description = "No members to rank yet."
            return embed

        lines = []
        for rank, member in enumerate(top, start=1):
            tenure = now - member.joined_at
            lines.append(f"**{rank}.** {member.mention} — {_humanize_age(tenure)}")
        embed.add_field(name="Ranking", value="\n".join(lines), inline=False)
        return embed

    @app_commands.command(name="oldtimers", description=f"See the {OLDTIMERS_LIMIT} longest-serving members still here.")
    async def oldtimers_slash(self, interaction: discord.Interaction):
        if not interaction.guild:
            return await interaction.response.send_message("Server only.", ephemeral=True)
        await interaction.response.send_message(
            embed=self._build_oldtimers_embed(interaction.guild),
            allowed_mentions=_SAFE_MENTIONS,
        )

    @commands.command(name="oldtimers")
    async def oldtimers_text_cmd(self, ctx: commands.Context):
        if not ctx.guild:
            return
        await ctx.send(embed=self._build_oldtimers_embed(ctx.guild), allowed_mentions=_SAFE_MENTIONS)


async def setup(bot: commands.Bot):
    await bot.add_cog(AnniversaryCog(bot))
