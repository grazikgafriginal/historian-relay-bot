"""Pictures for /wheel and the /flip coin, drawn with Pillow shapes only (no fonts or image files to ship). Cached by state."""
from __future__ import annotations

import math
from functools import lru_cache
from io import BytesIO
from typing import Optional

import discord
from PIL import Image, ImageDraw, ImageFont

from historian_relay_bot.utils.candy_games import WHEEL, multiple_label

_BG = "#1b2438"


def _font(size: int):
    return ImageFont.load_default(size=size)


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


# ------------------------------------------------------------------------------------------------ coin (/flip)

_COIN = 230
_COINS = {  # face -> (rim, body, ink)
    "heads": ("#a67c00", "#f4c542", "#6b4e00"),
    "jackpot": ("#b8860b", "#ffd84d", "#7a5200"),
    "tails": ("#a67c00", "#f4c542", "#6b4e00"),     # the same gold as heads: the colour must not give the result away
}


@lru_cache(maxsize=8)
def _coin_face(kind: str) -> Image.Image:
    """One side of the coin, full width, drawn once: a rim, a body and a letter (H, T) or a star (jackpot)."""
    rim, body, ink = _COINS[kind]
    img = Image.new("RGBA", (_COIN, _COIN), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((0, 0, _COIN - 1, _COIN - 1), fill=rim)
    d.ellipse((12, 12, _COIN - 13, _COIN - 13), fill=body)
    d.ellipse((26, 26, _COIN - 27, _COIN - 27), outline=rim, width=4)
    c = _COIN / 2
    if kind == "jackpot":
        pts = []
        for k in range(10):
            r = 62 if k % 2 == 0 else 26
            a = -math.pi / 2 + k * math.pi / 5
            pts.append((c + r * math.cos(a), c + r * math.sin(a)))
        d.polygon(pts, fill=ink)
    else:
        d.text((c, c), "H" if kind == "heads" else "T", font=_font(110), fill=ink, anchor="mm")
    return img


def _draw_coin(front: str, back: str, phi: float, lift: float) -> Image.Image:
    """The coin `phi` radians into its spin, `lift` pixels off the ground. A spinning coin is just a squashed circle: its width is
    |cos(phi)|, and which side shows depends on the sign of cos(phi)."""
    img = Image.new("RGB", (420, 360), _BG)
    d = ImageDraw.Draw(img)
    ground_y = 336
    squeeze = 1 - 0.55 * min(1.0, lift / 70)            # the shadow shrinks as the coin rises
    d.ellipse((210 - 80 * squeeze, ground_y - 9, 210 + 80 * squeeze, ground_y + 9), fill="#0f1626")
    scale = abs(math.cos(phi))
    face = _coin_face(front if math.cos(phi) >= 0 else back)
    w = max(6, int(_COIN * scale))
    coin = face.resize((w, _COIN), Image.Resampling.LANCZOS)
    img.paste(coin, (int(210 - w / 2), int(ground_y - 8 - _COIN - lift)), coin)
    return img


COIN_FRAMES, COIN_HALF_TURNS = 20, 8      # 8 half-turns: even, so the coin ends with its front side up
COIN_FIRST_MS, COIN_LAST_MS, COIN_HOLD_MS = 45, 150, 1500


def coin_frames() -> list[tuple[float, float, int]]:
    """(rotation in radians, height in px, display time in ms) per frame: a toss that rises, falls and settles flat, front up."""
    out = []
    for k in range(COIN_FRAMES):
        t = k / COIN_FRAMES
        phi = math.pi * COIN_HALF_TURNS * (1 - (1 - t) ** 2)           # spins fast, slows as it lands
        lift = 70 * math.sin(math.pi * t) * (1 - t * 0.2)
        out.append((phi, lift, int(COIN_FIRST_MS + (COIN_LAST_MS - COIN_FIRST_MS) * t)))
    out.append((math.pi * COIN_HALF_TURNS, 0.0, COIN_HOLD_MS))
    return out


def coin_duration_s() -> float:
    return sum(ms for _, _, ms in coin_frames()[:-1]) / 1000


@lru_cache(maxsize=8)
def _coin_gif(kind: str) -> bytes:
    """The toss as an animated GIF that plays once and rests on `kind` ('heads', 'tails' or 'jackpot'). Only three exist."""
    back = "tails" if kind != "tails" else "heads"
    spec = coin_frames()
    imgs = [_draw_coin(kind, back, phi, lift) for phi, lift, _ in spec]
    palette = imgs[-1].quantize(colors=64, method=Image.Quantize.MEDIANCUT)
    frames = [im.quantize(palette=palette, dither=Image.Dither.NONE) for im in imgs]
    out = BytesIO()
    frames[0].save(out, format="GIF", save_all=True, append_images=frames[1:], duration=[ms for _, _, ms in spec], disposal=1)
    return out.getvalue()


def coin_attachment(kind: str) -> discord.File:
    word = {"heads": "heads", "tails": "tails", "jackpot": "the jackpot star"}[kind]
    return discord.File(BytesIO(_coin_gif(kind)), filename="coin.gif", description=f"A coin is tossed and lands on {word}.")
