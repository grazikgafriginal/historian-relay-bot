from __future__ import annotations

import logging
import random

import discord
from discord import app_commands
from discord.ext import commands

log = logging.getLogger("historian_relay.eightball")

# The classic 20 Magic 8-Ball answers.
ANSWERS = [
    "It is certain.",
    "It is decidedly so.",
    "Without a doubt.",
    "Yes – definitely.",
    "You may rely on it.",
    "As I see it, yes.",
    "Most likely.",
    "Outlook good.",
    "Yes.",
    "Signs point to yes.",
    "Reply hazy, try again.",
    "Ask again later.",
    "Better not tell you now.",
    "Cannot predict now.",
    "Concentrate and ask again.",
    "Don't count on it.",
    "My reply is no.",
    "My sources say no.",
    "Outlook not so good.",
    "Very doubtful.",
]


# Suppresses actual ping notifications for any @mention included in the echoed-back
# question (e.g. "!8ball should I slime @someone") while still rendering it as a
# visible mention tag — avoids re-pinging people just because they were named in
# someone else's joke question.
_SAFE_MENTIONS = discord.AllowedMentions(users=False, roles=False, everyone=False)


class EightBallCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="8ball", description="Ask the magic 8-ball a question.")
    @app_commands.describe(question="What do you want to ask?")
    async def eightball_slash(self, interaction: discord.Interaction, question: str):
        await interaction.response.send_message(
            f"> {question}\n🎱 {random.choice(ANSWERS)}",
            allowed_mentions=_SAFE_MENTIONS,
        )

    @commands.command(name="8ball")
    async def eightball_text_cmd(self, ctx: commands.Context, *, question: str = ""):
        """!8ball <question> — same as /8ball, for people who'd rather type a prefix command."""
        question = question.strip()
        if not question:
            return await ctx.send("Ask me something, e.g. `!8ball will it rain today?`", delete_after=20)
        await ctx.send(f"> {question}\n🎱 {random.choice(ANSWERS)}", allowed_mentions=_SAFE_MENTIONS)


async def setup(bot: commands.Bot):
    await bot.add_cog(EightBallCog(bot))
