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

MAX_PENDING_CAPSULES_PER_USER = 3
MAX_CAPSULE_MESSAGE_LENGTH = 1000
MIN_CAPSULE_YEARS = 1
MAX_CAPSULE_YEARS = 10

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


class AnniversaryCog(commands.Cog):
    """Three standalone anniversary-themed features, independent of GuessYear:

    - /anniversary (+ !anniversary): a server-age celebration card.
    - /timecapsule: seal a message that gets publicly revealed N years later.
    - /founder (+ /founder_scan for mods): a permanent role-badge for members
      who joined within FOUNDER_CUTOFF_DAYS of the server's creation.
    """

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        if self.bot.cfg.TIME_CAPSULE_CHANNEL_ID and not self._reveal_loop.is_running():
            self._reveal_loop.start()

    async def cog_unload(self) -> None:
        self._reveal_loop.cancel()

    def _is_mod(self, member: discord.Member) -> bool:
        return any(r.id == self.bot.cfg.MOD_ROLE_ID for r in member.roles)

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

        if self.bot.cfg.FOUNDER_ROLE_ID:
            role = guild.get_role(self.bot.cfg.FOUNDER_ROLE_ID)
            if role:
                embed.add_field(name="Founding Members Still Here", value=str(len(role.members)), inline=True)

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

    @app_commands.command(name="timecapsule", description="Seal a message to be publicly revealed years from now.")
    @app_commands.describe(
        message=f"Your message (max {MAX_CAPSULE_MESSAGE_LENGTH} characters)",
        years=f"How many years until it's revealed (default 1, {MIN_CAPSULE_YEARS}-{MAX_CAPSULE_YEARS})",
    )
    async def timecapsule(self, interaction: discord.Interaction, message: str, years: Optional[int] = 1):
        if not interaction.guild:
            return await interaction.response.send_message("Server only.", ephemeral=True)

        if not self.bot.cfg.TIME_CAPSULE_CHANNEL_ID:
            return await interaction.response.send_message(
                "The time capsule isn't set up on this server yet.", ephemeral=True
            )

        message = message.strip()
        if not message:
            return await interaction.response.send_message("Your message can't be empty.", ephemeral=True)
        if len(message) > MAX_CAPSULE_MESSAGE_LENGTH:
            return await interaction.response.send_message(
                f"Your message must be {MAX_CAPSULE_MESSAGE_LENGTH} characters or fewer.", ephemeral=True
            )

        years = years if years is not None else 1
        if not (MIN_CAPSULE_YEARS <= years <= MAX_CAPSULE_YEARS):
            return await interaction.response.send_message(
                f"Years must be between {MIN_CAPSULE_YEARS} and {MAX_CAPSULE_YEARS}.", ephemeral=True
            )

        pending = await self.bot.db.time_capsule_count_pending(interaction.guild_id, interaction.user.id)
        if pending >= MAX_PENDING_CAPSULES_PER_USER:
            return await interaction.response.send_message(
                f"You already have {pending} sealed capsule(s) waiting — the limit is "
                f"{MAX_PENDING_CAPSULES_PER_USER} at a time.",
                ephemeral=True,
            )

        now = discord.utils.utcnow()
        unlock_at = now + datetime.timedelta(days=years * 365)
        await self.bot.db.time_capsule_create(
            guild_id=interaction.guild_id,
            user_id=interaction.user.id,
            message=message,
            unlock_at=int(unlock_at.timestamp()),
        )

        await interaction.response.send_message(
            f"🔒 Sealed! This will be revealed on {discord.utils.format_dt(unlock_at, style='D')}.",
            ephemeral=True,
        )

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
    # /founder
    # --------------------------

    def _is_founder(self, guild: discord.Guild, member: discord.Member) -> bool:
        if member.joined_at is None:
            return False
        cutoff = guild.created_at + datetime.timedelta(days=self.bot.cfg.FOUNDER_CUTOFF_DAYS)
        return member.joined_at <= cutoff

    @app_commands.command(name="founder", description="Check whether you qualify for the Founder badge.")
    async def founder(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message("Server only.", ephemeral=True)

        if not self.bot.cfg.FOUNDER_ROLE_ID:
            return await interaction.response.send_message("The Founder badge isn't set up on this server yet.", ephemeral=True)

        role = interaction.guild.get_role(self.bot.cfg.FOUNDER_ROLE_ID)
        if not role:
            return await interaction.response.send_message("The configured Founder role could not be found.", ephemeral=True)

        member = interaction.user
        if role in member.roles:
            return await interaction.response.send_message("You already have the Founder badge. 🏛️", ephemeral=True)

        if not self._is_founder(interaction.guild, member):
            cutoff = interaction.guild.created_at + datetime.timedelta(days=self.bot.cfg.FOUNDER_CUTOFF_DAYS)
            return await interaction.response.send_message(
                f"Not quite — you joined on {discord.utils.format_dt(member.joined_at, style='D')}, "
                f"after the Founder cutoff of {discord.utils.format_dt(cutoff, style='D')}.",
                ephemeral=True,
            )

        try:
            await member.add_roles(role, reason="Qualified for the Founder badge")
        except discord.Forbidden:
            return await interaction.response.send_message(
                "I don't have permission to assign that role — please ask a moderator.", ephemeral=True
            )

        await interaction.response.send_message(f"🏛️ Welcome, Founder! {role.mention} has been added to your profile.", ephemeral=True)

    @app_commands.command(name="founder_scan", description="Mods: grant the Founder badge to every eligible member at once.")
    async def founder_scan(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await interaction.response.send_message("Server only.", ephemeral=True)
        if not self._is_mod(interaction.user):
            return await interaction.response.send_message("Mods only.", ephemeral=True)

        if not self.bot.cfg.FOUNDER_ROLE_ID:
            return await interaction.response.send_message("The Founder badge isn't set up on this server yet.", ephemeral=True)

        role = interaction.guild.get_role(self.bot.cfg.FOUNDER_ROLE_ID)
        if not role:
            return await interaction.response.send_message("The configured Founder role could not be found.", ephemeral=True)

        await interaction.response.defer(ephemeral=True)

        granted, failed = 0, 0
        for member in interaction.guild.members:
            if member.bot or role in member.roles:
                continue
            if not self._is_founder(interaction.guild, member):
                continue
            try:
                await member.add_roles(role, reason="Founder badge bulk scan")
                granted += 1
                await asyncio.sleep(0.3)
            except Exception:
                failed += 1

        result = f"✅ Granted the Founder badge to **{granted}** member(s)."
        if failed:
            result += f"\n⚠️ Failed for {failed} member(s) (missing permissions or API error)."
        await interaction.followup.send(result, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(AnniversaryCog(bot))
