from __future__ import annotations

import asyncio
import datetime
import logging
import math
from dataclasses import dataclass, replace
from typing import Literal

import discord

from .cake_art import cake_attachment

log = logging.getLogger("historian_relay.anniversary")
CAKE_CANDLE_COUNT = 1  # Solo test. Set to 5 for the celebration.
WISH_SECONDS = 15
_COUNTDOWN_REFRESH_SECONDS = 5
_ALLOWED_MENTIONS = discord.AllowedMentions.none()
_Phase = Literal["candles", "wish", "retry", "celebration"]


@dataclass(frozen=True)
class _CakeState:
    phase: _Phase = "candles"
    holders: tuple[int, ...] = ()
    ready: frozenset[int] = frozenset()
    deadline: datetime.datetime | None = None

    @property
    def artwork(self) -> tuple[int, str]:
        scene = "wish" if self.phase == "retry" else self.phase
        return len(self.holders), scene

    @property
    def seconds_left(self) -> float:
        if self.deadline is None:
            return 0
        return (self.deadline - discord.utils.utcnow()).total_seconds()


class CakeView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=3600)
        self._state = _CakeState()
        self._lock = asyncio.Lock()
        self._countdown: asyncio.Task[None] | None = None
        self.message: discord.PartialMessage | None = None
        self._show_button("candles")

    def _show_button(self, phase: _Phase) -> None:
        self.clear_items()
        button = {
            "candles": self.blow_out,
            "wish": self.make_a_wish,
            "retry": self.retry,
        }.get(phase)
        if button is not None:
            self.add_item(button)

    def _embed(self, state: _CakeState) -> discord.Embed:
        if state.phase == "candles":
            title = "The 5th Anniversary Cake"
            description = (
                f"**{len(state.holders)}/{CAKE_CANDLE_COUNT} candles out**\n"
                "Each person can blow out one candle."
            )
            color = 0xD7A177
        elif state.phase == "wish":
            title = "Make a wish"
            description = (
                f"**{max(0, math.ceil(state.seconds_left))} seconds left · "
                f"{len(state.ready)}/{CAKE_CANDLE_COUNT} ready**\n"
                "Everyone who blew out a candle needs to make a wish."
            )
            color = 0xA29ADB
        elif state.phase == "retry":
            title = "Time ran out"
            description = "A candle holder can restart the countdown. Your candles stay blown out."
            color = 0xA29ADB
        else:
            title = "Happy 5 years!"
            description = "Thanks to everyone who blew out a candle and made a wish."
            color = 0xE6BC74
        embed = discord.Embed(title=title, description=description, color=color)
        if state.holders:
            rows = []
            for number, user_id in enumerate(state.holders, start=1):
                status = ""
                if state.phase == "wish":
                    status = " · Ready" if user_id in state.ready else " · Waiting"
                rows.append(f"**{number}.** <@{user_id}>{status}")
            embed.add_field(name="Candle holders", value="\n".join(rows), inline=False)
        embed.set_image(url="attachment://anniversary-cake.png")
        return embed

    def initial_message(self) -> dict:
        return {
            "embed": self._embed(self._state),
            "file": cake_attachment(CAKE_CANDLE_COUNT, *self._state.artwork),
            "view": self,
            "allowed_mentions": _ALLOWED_MENTIONS,
        }

    async def _publish(self, state: _CakeState) -> None:
        if self.message is None:
            raise RuntimeError("The cake has no message to update.")
        previous = self._state
        payload = {
            "embed": self._embed(state),
            "view": None if state.phase == "celebration" else self,
            "allowed_mentions": _ALLOWED_MENTIONS,
        }
        if state.artwork != previous.artwork:
            payload["attachments"] = [cake_attachment(CAKE_CANDLE_COUNT, *state.artwork)]
        if state.phase != previous.phase:
            self._show_button(state.phase)
        try:
            await self.message.edit(**payload)
        except Exception:
            self._show_button(previous.phase)
            raise
        self._state = state
        if state.phase == "celebration":
            self.stop()
            if self._countdown is not None:
                self._countdown.cancel()

    def _start_timer(self) -> None:
        if self._countdown is not None:
            self._countdown.cancel()
        self._countdown = asyncio.create_task(self._run_countdown())

    def _wish_state(self, holders: tuple[int, ...]) -> _CakeState:
        deadline = discord.utils.utcnow() + datetime.timedelta(seconds=WISH_SECONDS)
        return _CakeState("wish", holders, deadline=deadline)

    async def _run_countdown(self) -> None:
        try:
            while not self.is_finished():
                await asyncio.sleep(min(_COUNTDOWN_REFRESH_SECONDS, max(0, self._state.seconds_left)))
                async with self._lock:
                    state = self._state
                    if state.phase != "wish" or self.is_finished():
                        return
                    try:
                        if state.seconds_left <= 0:
                            await self._publish(_CakeState("retry", state.holders))
                            return
                        await self._publish(state)
                    except discord.NotFound:
                        self.stop()
                        return
                    except discord.HTTPException:
                        log.warning("Could not update the cake countdown", exc_info=True)
                        if state.seconds_left <= 0:
                            return
        finally:
            if self._countdown is asyncio.current_task():
                self._countdown = None

    @discord.ui.button(label="Blow out a candle", style=discord.ButtonStyle.primary)
    async def blow_out(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        async with self._lock:
            state = self._state
            if state.phase != "candles" or self.is_finished():
                return await interaction.followup.send("All the candles are out.", ephemeral=True)
            user_id = interaction.user.id
            if user_id in state.holders:
                return await interaction.followup.send("You already blew out a candle.", ephemeral=True)
            if self.message is None:
                self.message = interaction.message
            holders = (*state.holders, user_id)
            if len(holders) == CAKE_CANDLE_COUNT:
                await self._publish(self._wish_state(holders))
                self._start_timer()
            else:
                await self._publish(replace(state, holders=holders))

    @discord.ui.button(label="Make a wish", style=discord.ButtonStyle.success)
    async def make_a_wish(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        async with self._lock:
            state = self._state
            if state.phase != "wish" or self.is_finished():
                return await interaction.followup.send("There is no active countdown.", ephemeral=True)
            if state.seconds_left <= 0:
                await self._publish(_CakeState("retry", state.holders))
                return await interaction.followup.send("Time ran out. You can retry the countdown.", ephemeral=True)
            user_id = interaction.user.id
            if user_id not in state.holders:
                return await interaction.followup.send("Only candle holders can make a wish.", ephemeral=True)
            if user_id in state.ready:
                return await interaction.followup.send("Your wish is already in.", ephemeral=True)
            ready = state.ready | {user_id}
            if len(ready) == CAKE_CANDLE_COUNT:
                await self._publish(_CakeState("celebration", state.holders, ready))
            else:
                await self._publish(replace(state, ready=ready))

    @discord.ui.button(label="Retry countdown", style=discord.ButtonStyle.primary)
    async def retry(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        async with self._lock:
            state = self._state
            if state.phase != "retry" or self.is_finished():
                return await interaction.followup.send("The countdown is already underway or finished.", ephemeral=True)
            if interaction.user.id not in state.holders:
                return await interaction.followup.send("Only candle holders can retry.", ephemeral=True)
            await self._publish(self._wish_state(state.holders))
            self._start_timer()

    async def on_timeout(self) -> None:
        async with self._lock:
            if self._countdown is not None:
                self._countdown.cancel()
            if self.message is not None:
                try:
                    embed = self._embed(self._state)
                    embed.title = "The anniversary cake has closed"
                    embed.description = "Use /cake or !cake to start a new cake."
                    await self.message.edit(embed=embed, view=None)
                except discord.HTTPException:
                    log.debug("Could not close the anniversary cake", exc_info=True)
