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


@lru_cache(maxsize=512)
def _dice_png(face: int, winning: tuple[int, ...], headline: str, banner: str) -> bytes:
    """A row of twelve chips (green = those numbers win this bet, the rolled one outlined) above the die that was rolled."""
    img = Image.new("RGB", (760, 330), _BG)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((8, 8, 751, 321), radius=24, outline="#3a4a72", width=3)
    _pill(d, 380, 50, headline, "#0f1626", "#cfd8dc", 22)
    for n in range(1, 13):
        x0 = 24 + (n - 1) * 60
        fill = "#2e7d4f" if n in winning else "#2b3550"
        d.rounded_rectangle((x0, 92, x0 + 52, 144), radius=10, fill=fill,
                            outline="#ffffff" if n == face else "#3a4a72", width=5 if n == face else 2)
        d.text((x0 + 26, 118), str(n), font=_font(24), fill="#ffffff" if n in winning else "#8fa0c4", anchor="mm")
    fill, ink = _PILL[banner]
    edge = "#43a047" if banner == "WIN" else "#c62828"
    d.rounded_rectangle((320, 172, 440, 292), radius=22, fill="#fbfaf5", outline=edge, width=7)
    d.text((380, 232), str(face), font=_font(74), fill="#1c1c24", anchor="mm")
    _pill(d, 190, 232, "ROLLED", "#0f1626", "#cfd8dc", 20)
    _pill(d, 570, 232, banner, fill, ink, 26)
    out = BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def dice_attachment(face: int, winning: list[int], headline: str, banner: str) -> discord.File:
    alt = f"The die rolled {face}. {headline}: winning numbers {', '.join(map(str, winning))}. Result: {banner.lower()}."
    return discord.File(BytesIO(_dice_png(face, tuple(winning), headline, banner)), filename="dice.png", description=alt)


# ------------------------------------------------------------------------------------------------ wheel

_SLICE_COLOURS = {0.0: "#37474f", 0.5: "#6d4c41", 1.0: "#3f6b8e", 1.5: "#2e8b57", 10.0: "#f4c542"}


def _draw_wheel(index: int, offset: float, final: bool) -> Image.Image:
    """The wheel with slice `index` `offset` degrees (clockwise) away from the pointer. At offset 0 and `final`, the winning slice is
    under the pointer, outlined, and named in the hub; while it is still spinning the hub just says "SPIN"."""
    size = 540
    cx, cy, radius = size // 2, 292, 218
    img = Image.new("RGB", (size, 530), _BG)
    d = ImageDraw.Draw(img)
    n = len(WHEEL)
    step = 360 / n
    box = (cx - radius, cy - radius, cx + radius, cy + radius)
    for j in range(n):   # PIL angles run clockwise from 3 o'clock; -90 is 12 o'clock, where the pointer is
        mid = -90 + (j - index) * step + offset
        d.pieslice(box, mid - step / 2, mid + step / 2, fill=_SLICE_COLOURS[float(WHEEL[j])], outline="#0f1626", width=2)
    if final:
        d.pieslice((cx - radius - 6, cy - radius - 6, cx + radius + 6, cy + radius + 6), -90 - step / 2, -90 + step / 2,
                   fill=None, outline="#ffffff", width=5)
    for j in range(n):
        mid = math.radians(-90 + (j - index) * step + offset)
        lx, ly = cx + math.cos(mid) * radius * 0.80, cy + math.sin(mid) * radius * 0.80
        m = WHEEL[j]
        ink = "#1b1500" if float(m) == 10 else "#ffffff"
        d.text((lx, ly), multiple_label(m), font=_font(19 if final and j == index else 17), fill=ink, anchor="mm")
    d.ellipse((cx - 62, cy - 62, cx + 62, cy + 62), fill="#0f1626", outline="#3a4a72", width=4)
    d.text((cx, cy), multiple_label(WHEEL[index]) if final else "SPIN", font=_font(34 if final else 26), fill="#ffffff", anchor="mm")
    d.polygon([(cx - 20, 24), (cx + 20, 24), (cx, 68)], fill="#ffffff", outline="#0f1626")      # the pointer
    return img


@lru_cache(maxsize=64)
def _wheel_png(index: int) -> bytes:
    out = BytesIO()
    _draw_wheel(index, 0, True).save(out, format="PNG")
    return out.getvalue()


# The spin: the wheel starts fast and eases to a stop. Each frame is shown for a little longer than the one before it.
SPIN_FRAMES = 20
SPIN_TURNS = 3.0
FIRST_DELAY_MS, LAST_DELAY_MS, HOLD_MS = 50, 200, 1500


def spin_frames() -> list[tuple[float, int]]:
    """(rotation offset in degrees, how long to show it in ms) for every frame, ending exactly on offset 0."""
    total = 360 * SPIN_TURNS
    frames = []
    for k in range(SPIN_FRAMES):
        t = k / SPIN_FRAMES
        offset = total * (1 - t) ** 3                                   # ease out: big jumps first, small ones as it stops
        delay = int(FIRST_DELAY_MS + (LAST_DELAY_MS - FIRST_DELAY_MS) * t)
        frames.append((offset, delay))
    frames.append((0.0, HOLD_MS))
    return frames


def spin_duration_s() -> float:
    return sum(ms for _, ms in spin_frames()[:-1]) / 1000


@lru_cache(maxsize=32)
def _wheel_gif(index: int) -> bytes:
    """The spinning wheel as an animated GIF that plays once and stops on the result. Cached per slice (only 24 exist)."""
    spec = spin_frames()
    imgs = [_draw_wheel(index, off, final=(i == len(spec) - 1)) for i, (off, _) in enumerate(spec)]
    palette = imgs[-1].quantize(colors=128, method=Image.Quantize.MEDIANCUT)      # one shared palette: no flicker between frames
    frames = [im.quantize(palette=palette, dither=Image.Dither.NONE) for im in imgs]
    out = BytesIO()
    frames[0].save(out, format="GIF", save_all=True, append_images=frames[1:], duration=[ms for _, ms in spec], disposal=1)
    return out.getvalue()


def wheel_attachment(index: int, *, animated: bool = True) -> discord.File:
    label = multiple_label(WHEEL[index])
    if animated:
        return discord.File(BytesIO(_wheel_gif(index)), filename="wheel.gif",
                            description=f"The prize wheel spins and stops on {label}.")
    return discord.File(BytesIO(_wheel_png(index)), filename="wheel.png", description=f"Prize wheel stopped on {label}.")
