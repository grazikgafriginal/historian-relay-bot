"""Pictures for /dice and /wheel, drawn with Pillow shapes only (no fonts or image files to ship). Cached by state."""
from __future__ import annotations

import math
from functools import lru_cache
from io import BytesIO
from typing import Optional

import discord
from PIL import Image, ImageDraw, ImageFont

from historian_relay_bot.utils.candy_games import WHEEL, multiple_label

_BG = "#1b2438"
_PILL = {"WIN": ("#43a047", "#ffffff"), "LOSE": ("#c62828", "#ffffff"), "PUSH": ("#90a4ae", "#14202a")}


def _font(size: int):
    return ImageFont.load_default(size=size)


def _pill(d: ImageDraw.ImageDraw, cx: float, cy: float, text: str, fill: str, ink: str, size: int = 22) -> None:
    f = _font(size)
    w = d.textlength(text, font=f)
    d.rounded_rectangle((cx - w / 2 - 14, cy - size * 0.8, cx + w / 2 + 14, cy + size * 0.8), radius=size, fill=fill)
    d.text((cx, cy), text, font=f, fill=ink, anchor="mm")


# ------------------------------------------------------------------------------------------------ dice

_PIPS = {  # which of the 3x3 grid cells hold a pip for each face
    1: [(1, 1)], 2: [(0, 0), (2, 2)], 3: [(0, 0), (1, 1), (2, 2)], 4: [(0, 0), (2, 0), (0, 2), (2, 2)],
    5: [(0, 0), (2, 0), (1, 1), (0, 2), (2, 2)], 6: [(0, 0), (2, 0), (0, 1), (2, 1), (0, 2), (2, 2)],
}


def _die(d: ImageDraw.ImageDraw, x: int, y: int, face: int, size: int = 104) -> None:
    d.rounded_rectangle((x + 4, y + 6, x + size + 4, y + size + 6), radius=18, fill="#0c1220")      # soft shadow
    d.rounded_rectangle((x, y, x + size, y + size), radius=18, fill="#fbfaf5", outline="#c9c4b4", width=3)
    pad, step, r = size * 0.24, size * 0.26, size * 0.075
    for cx, cy in _PIPS[face]:
        px, py = x + pad + cx * step, y + pad + cy * step
        d.ellipse((px - r * 1.5, py - r * 1.5, px + r * 1.5, py + r * 1.5), fill="#c62828" if face == 1 else "#1c1c24")


@lru_cache(maxsize=256)
def _dice_png(player: tuple[int, int], dealer: tuple[int, int], banner: str) -> bytes:
    img = Image.new("RGB", (760, 330), _BG)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((8, 8, 751, 321), radius=24, outline="#3a4a72", width=3)
    for label, dice, cx in (("YOU", player, 190), ("DEALER", dealer, 570)):
        _pill(d, cx, 66, label, "#0f1626", "#cfd8dc", 20)
        _die(d, cx - 118, 112, dice[0])
        _die(d, cx + 14, 112, dice[1])
        _pill(d, cx, 258, f"{sum(dice)}", "#e8f0ea", "#14202a", 26)
    fill, ink = _PILL[banner]
    _pill(d, 380, 190, banner, fill, ink, 24)
    out = BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def dice_attachment(player: tuple[int, int], dealer: tuple[int, int], banner: str) -> discord.File:
    alt = f"Dice duel: you rolled {player[0]} and {player[1]} ({sum(player)}), the dealer rolled {dealer[0]} and {dealer[1]} ({sum(dealer)})."
    return discord.File(BytesIO(_dice_png(tuple(player), tuple(dealer), banner)), filename="dice.png", description=alt)


# ------------------------------------------------------------------------------------------------ wheel

_SLICE_COLOURS = {0.0: "#37474f", 0.5: "#6d4c41", 1.0: "#3f6b8e", 1.5: "#2e8b57", 10.0: "#f4c542"}


@lru_cache(maxsize=64)
def _wheel_png(index: int) -> bytes:
    size = 540
    cx, cy, radius = size // 2, 292, 218
    img = Image.new("RGB", (size, 530), _BG)
    d = ImageDraw.Draw(img)
    n = len(WHEEL)
    step = 360 / n
    box = (cx - radius, cy - radius, cx + radius, cy + radius)
    # Turn the wheel so the winning slice sits under the pointer (12 o'clock; PIL angles run clockwise from 3 o'clock).
    for j in range(n):
        mid = -90 + (j - index) * step
        d.pieslice(box, mid - step / 2, mid + step / 2, fill=_SLICE_COLOURS[float(WHEEL[j])], outline="#0f1626", width=2)
    # Highlight the winning slice: a bright rim on its outer edge.
    d.pieslice((cx - radius - 6, cy - radius - 6, cx + radius + 6, cy + radius + 6), -90 - step / 2, -90 + step / 2,
               fill=None, outline="#ffffff", width=5)
    for j in range(n):
        mid = math.radians(-90 + (j - index) * step)
        lx, ly = cx + math.cos(mid) * radius * 0.80, cy + math.sin(mid) * radius * 0.80
        m = WHEEL[j]
        ink = "#1b1500" if float(m) == 10 else "#ffffff"
        d.text((lx, ly), multiple_label(m), font=_font(19 if j == index else 17), fill=ink, anchor="mm")
    d.ellipse((cx - 62, cy - 62, cx + 62, cy + 62), fill="#0f1626", outline="#3a4a72", width=4)
    d.text((cx, cy), multiple_label(WHEEL[index]), font=_font(34), fill="#ffffff", anchor="mm")
    d.polygon([(cx - 20, 24), (cx + 20, 24), (cx, 68)], fill="#ffffff", outline="#0f1626")      # the pointer
    out = BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def wheel_attachment(index: int) -> discord.File:
    return discord.File(
        BytesIO(_wheel_png(index)), filename="wheel.png",
        description=f"Prize wheel stopped on {multiple_label(WHEEL[index])}.",
    )
