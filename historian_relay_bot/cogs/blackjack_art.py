"""Draws the blackjack table: green felt, real-looking playing cards and the running totals.

Everything is drawn with shapes (even the suit symbols), so it needs nothing but Pillow and its built-in font and looks the
same on every host. Images are cached by hand state, since a hand only goes through a handful of states.
"""
from __future__ import annotations

from functools import lru_cache
from io import BytesIO
from typing import Optional

import discord
from PIL import Image, ImageDraw, ImageFont, ImageOps

from historian_relay_bot.utils.blackjack import NATURAL_LABEL, Card, hand_value

WIDTH, HEIGHT = 760, 480
CARD_W, CARD_H = 104, 146
_RED, _BLACK = "#c62828", "#1c1c24"

_BANNERS = {  # banner text -> (pill colour, text colour)
    "BLACKJACK!": ("#f4c542", "#3a2a00"),
    "WIN": ("#43a047", "#ffffff"),
    "PUSH": ("#90a4ae", "#14202a"),
    "LOSE": ("#c62828", "#ffffff"),
    "BUST": ("#c62828", "#ffffff"),
    "DEALER BUST": ("#43a047", "#ffffff"),
}


def _font(size: int):
    return ImageFont.load_default(size=size)


# ------------------------------------------------------------------ suits, drawn as shapes

def _heart(d: ImageDraw.ImageDraw, cx: float, cy: float, s: float, fill: str, flip: bool = False) -> None:
    r = s * 0.26
    sign = -1 if flip else 1
    ly = cy - sign * s * 0.14  # the lobes' centre line
    d.ellipse((cx - 2 * r, ly - r, cx, ly + r), fill=fill)
    d.ellipse((cx, ly - r, cx + 2 * r, ly + r), fill=fill)
    d.polygon([(cx - 1.93 * r, ly + sign * r * 0.3), (cx + 1.93 * r, ly + sign * r * 0.3), (cx, cy + sign * s * 0.5)], fill=fill)


def _diamond(d: ImageDraw.ImageDraw, cx: float, cy: float, s: float, fill: str) -> None:
    d.polygon([(cx, cy - s * 0.5), (cx + s * 0.36, cy), (cx, cy + s * 0.5), (cx - s * 0.36, cy)], fill=fill)


def _spade(d: ImageDraw.ImageDraw, cx: float, cy: float, s: float, fill: str) -> None:
    _heart(d, cx, cy, s, fill, flip=True)
    d.polygon([(cx, cy + s * 0.12), (cx - s * 0.16, cy + s * 0.5), (cx + s * 0.16, cy + s * 0.5)], fill=fill)


def _club(d: ImageDraw.ImageDraw, cx: float, cy: float, s: float, fill: str) -> None:
    r = s * 0.2
    for x, y in ((cx, cy - s * 0.2), (cx - s * 0.23, cy + s * 0.1), (cx + s * 0.23, cy + s * 0.1)):
        d.ellipse((x - r, y - r, x + r, y + r), fill=fill)
    d.polygon([(cx, cy - s * 0.02), (cx - s * 0.16, cy + s * 0.5), (cx + s * 0.16, cy + s * 0.5)], fill=fill)


_SUIT_DRAWERS = {"♥": _heart, "♦": _diamond, "♠": _spade, "♣": _club}


def _suit(d: ImageDraw.ImageDraw, suit: str, cx: float, cy: float, s: float) -> None:
    colour = _RED if suit in ("♥", "♦") else _BLACK
    _SUIT_DRAWERS[suit](d, cx, cy, s, colour)


# ------------------------------------------------------------------ cards

def _draw_card(img: Image.Image, x: int, y: int, card: Optional[Card]) -> None:
    """One card with its top-left corner at (x, y). card=None draws the face-down back."""
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((x + 3, y + 4, x + CARD_W + 3, y + CARD_H + 4), 10, fill="#0a2a14")  # soft shadow
    if card is None:
        d.rounded_rectangle((x, y, x + CARD_W, y + CARD_H), 10, fill="#f4f1e8", outline="#2a2a2a")
        w, h = CARD_W - 12, CARD_H - 12
        back = Image.new("RGB", (w, h), "#1b3a7a")
        bd = ImageDraw.Draw(back)
        for i in range(0, w + h, 14):  # diamond lattice
            bd.line((i, 0, 0, i), fill="#2c55a8", width=1)
            bd.line((w - i, 0, w, i), fill="#2c55a8", width=1)
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), 7, fill=255)
        img.paste(back, (x + 6, y + 6), mask)
        d.rounded_rectangle((x + 6, y + 6, x + CARD_W - 6, y + CARD_H - 6), 7, outline="#d4a72c", width=2)
        d.ellipse((x + CARD_W / 2 - 14, y + CARD_H / 2 - 14, x + CARD_W / 2 + 14, y + CARD_H / 2 + 14), fill="#d4a72c", outline="#f4d06f")
        return
    face = _card_face(card.rank, card.suit)
    img.paste(face, (x, y), face)


# A card face is drawn once at SS times its size and shrunk, which smooths every edge (the suit shapes are polygons and
# ellipses that look jagged at 1x), and is cached because there are only 52 of them.
SS = 4
# Pip positions on a standard playing card: x is a column (0 left, 1 centre, 2 right), y a fraction of the pip area, top to bottom.
_PIP_LAYOUTS = {
    "A": [(1, 0.5)],
    "2": [(1, 0), (1, 1)],
    "3": [(1, 0), (1, 0.5), (1, 1)],
    "4": [(0, 0), (2, 0), (0, 1), (2, 1)],
    "5": [(0, 0), (2, 0), (1, 0.5), (0, 1), (2, 1)],
    "6": [(0, 0), (2, 0), (0, 0.5), (2, 0.5), (0, 1), (2, 1)],
    "7": [(0, 0), (2, 0), (1, 0.25), (0, 0.5), (2, 0.5), (0, 1), (2, 1)],
    "8": [(0, 0), (2, 0), (1, 0.25), (0, 0.5), (2, 0.5), (1, 0.75), (0, 1), (2, 1)],
    "9": [(0, 0), (2, 0), (0, 1 / 3), (2, 1 / 3), (1, 0.5), (0, 2 / 3), (2, 2 / 3), (0, 1), (2, 1)],
    "10": [(0, 0), (2, 0), (1, 1 / 6), (0, 1 / 3), (2, 1 / 3), (0, 2 / 3), (2, 2 / 3), (1, 5 / 6), (0, 1), (2, 1)],
}


def _paste_pip(img: Image.Image, suit: str, cx: float, cy: float, size: float, upside_down: bool) -> None:
    """A suit symbol centred at (cx, cy); upside down for the lower half of the card, like a real deck."""
    side = int(size * 1.4)
    tile = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    _suit(ImageDraw.Draw(tile), suit, side / 2, side / 2, size)
    if upside_down:
        tile = tile.rotate(180)
    img.paste(tile, (int(cx - side / 2), int(cy - side / 2)), tile)


@lru_cache(maxsize=64)
def _card_face(rank: str, suit: str) -> Image.Image:
    w, h = CARD_W * SS, CARD_H * SS
    face = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(face)
    d.rounded_rectangle((0, 0, w - 1, h - 1), 10 * SS, fill="#fbfaf5", outline="#2a2a2a", width=SS)
    colour = _RED if suit in ("♥", "♦") else _BLACK
    # The index (rank over a small suit) sits in the top-left corner and, turned 180 degrees, in the bottom-right.
    index = Image.new("RGBA", (34 * SS, 58 * SS), (0, 0, 0, 0))
    idraw = ImageDraw.Draw(index)
    idraw.text((17 * SS, 2 * SS), rank, font=_font((22 if len(rank) == 2 else 26) * SS), fill=colour, anchor="ma")
    _suit(idraw, suit, 17 * SS, 42 * SS, 17 * SS)
    face.paste(index, (3 * SS, 3 * SS), index)
    turned = index.rotate(180)
    face.paste(turned, (w - 3 * SS - turned.width, h - 3 * SS - turned.height), turned)

    cx = w / 2
    if rank in ("J", "Q", "K"):
        d.rounded_rectangle((34 * SS, 30 * SS, w - 34 * SS, h - 30 * SS), 6 * SS, outline=colour, width=2 * SS)
        d.text((cx, h / 2), rank, font=_font(42 * SS), fill=colour, anchor="mm")
        _paste_pip(face, suit, cx, 45 * SS, 16 * SS, False)
        _paste_pip(face, suit, cx, h - 45 * SS, 16 * SS, True)
    elif rank == "A":
        _paste_pip(face, suit, cx, h / 2, 50 * SS, False)
    else:
        left, right, top, bottom = 36 * SS, w - 36 * SS, 35 * SS, h - 35 * SS      # the area the pips are spread over
        columns = (left, cx, right)
        for col, frac in _PIP_LAYOUTS[rank]:
            _paste_pip(face, suit, columns[col], top + (bottom - top) * frac, 17 * SS, frac > 0.5)
    return face.resize((CARD_W, CARD_H), Image.Resampling.LANCZOS)


def _row(img: Image.Image, cards: list[Optional[Card]], y: int, left: int = 0, width: int = WIDTH) -> None:
    """Lay cards out in a row centred in [left, left + width), overlapping them when there are too many to fit."""
    n = len(cards)
    step = 116 if n == 1 else max(26, min(116, (width - 40 - CARD_W) / (n - 1)))
    total = CARD_W + (n - 1) * step
    x0 = left + (width - total) / 2
    for i, card in enumerate(cards):
        _draw_card(img, int(x0 + i * step), y, card)


# ------------------------------------------------------------------ table

def _pill(d: ImageDraw.ImageDraw, x: int, y: int, text: str, fill: str, ink: str) -> int:
    """A rounded label with its left edge at x. Returns its right edge."""
    font = _font(20)
    w = int(d.textlength(text, font=font)) + 26
    d.rounded_rectangle((x, y, x + w, y + 32), 16, fill=fill)
    d.text((x + w / 2, y + 16), text, font=font, fill=ink, anchor="mm")
    return x + w


def _total_text(cards: list[Card]) -> str:
    total, soft = hand_value(cards)
    return f"{total}" if not soft or total == 21 else f"{total} (soft)"


@lru_cache(maxsize=256)
def _table_png(
    hands: tuple[tuple[str, ...], ...], dealer: tuple[str, ...], hide_hole: bool, banners: tuple[str, ...], active: int
) -> bytes:
    player_hands = [[Card(c[:-1], c[-1]) for c in hand] for hand in hands]
    de = [Card(c[:-1], c[-1]) for c in dealer]

    img = ImageOps.colorize(Image.linear_gradient("L").resize((WIDTH, HEIGHT)), "#0f5a31", "#0a3d22").convert("RGB")
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((8, 8, WIDTH - 9, HEIGHT - 9), 22, outline="#c9a23c", width=3)
    d.rounded_rectangle((16, 16, WIDTH - 17, HEIGHT - 17), 17, outline="#1b7a46", width=1)
    d.text((WIDTH / 2, HEIGHT / 2), f"BLACKJACK PAYS {NATURAL_LABEL.upper()}", font=_font(16), fill="#3f9a69", anchor="mm")
    d.line((190, HEIGHT / 2, 250, HEIGHT / 2), fill="#2c8556", width=1)
    d.line((WIDTH - 250, HEIGHT / 2, WIDTH - 190, HEIGHT / 2), fill="#2c8556", width=1)

    # dealer
    right = _pill(d, 28, 22, "DEALER", "#0a2a14", "#e8f5ec")
    shown = de[:1] if hide_hole else de
    _pill(d, right + 8, 22, _total_text(shown) if not hide_hole else f"showing {hand_value(shown)[0]}", "#e8f5ec", "#0a2a14")
    _row(img, [de[0], None] if hide_hole else de, 60)

    # player: one hand across the table, or two side by side (the one being played is outlined in gold)
    count = len(player_hands)
    column = WIDTH // count
    for i, cards in enumerate(player_hands):
        left = i * column
        banner = banners[i] if i < len(banners) else ""
        pad = 28 if count == 1 else left + 24
        if count > 1 and i == active:
            d.rounded_rectangle((left + 10, 252, left + column - 10, HEIGHT - 22), 16, outline="#f4c542", width=3)
        label = "YOU" if count == 1 else f"HAND {i + 1}"
        right = _pill(d, pad, 262, label, "#f4c542" if (count > 1 and i == active) else "#0a2a14",
                      "#3a2a00" if (count > 1 and i == active) else "#e8f5ec")
        right = _pill(d, right + 8, 262, _total_text(cards), "#e8f5ec", "#0a2a14")
        if banner in _BANNERS:
            fill, ink = _BANNERS[banner]
            _pill(d, right + 8, 262, banner, fill, ink)
        _row(img, cards, 304, left, column)

    out = BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def table_attachment(
    hands: list[list[Card]], dealer: list[Card], *, hide_hole: bool, banners: Optional[list[str]] = None,
    active: Optional[int] = None,
) -> discord.File:
    """The table as a Discord attachment (reference it from an embed as attachment://blackjack.png).

    `hands` is one list of cards per player hand (two after a split), `banners` an optional result label for each, and
    `active` the index of the hand currently being played (it gets highlighted when there are two hands)."""
    png = _table_png(
        tuple(tuple(str(c) for c in hand) for hand in hands), tuple(str(c) for c in dealer), hide_hole,
        tuple(banners or ()), -1 if active is None else active,
    )
    up = f", showing {dealer[0]}" if hide_hole else f"; dealer has {' '.join(map(str, dealer))}"
    mine = "; ".join(
        (f"hand {i + 1}: " if len(hands) > 1 else "your hand ") + f"{' '.join(map(str, h))} (total {hand_value(h)[0]})"
        for i, h in enumerate(hands)
    )
    return discord.File(BytesIO(png), filename="blackjack.png", description=f"Blackjack table: {mine}{up}.")
