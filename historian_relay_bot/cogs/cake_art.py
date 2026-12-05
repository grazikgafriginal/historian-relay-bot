from functools import lru_cache
from io import BytesIO
from random import Random

import discord
from PIL import Image, ImageDraw, ImageFont, ImageOps

_PALETTES = {
    "candles": ("#19172e", "#49406b"),
    "wish": ("#0d1023", "#241b43"),
    "celebration": ("#28143b", "#71405c"),
}
_CANDLE_COLORS = ("#dd92ad", "#e7b369", "#a9a2df", "#82b7ae", "#ed9e86")


@lru_cache(maxsize=32)
def _cake_image(candle_count: int, blown_out: int, scene: str) -> bytes:
    width, height = 800, 360
    image = ImageOps.colorize(
        Image.linear_gradient("L").resize((width, height)), *_PALETTES[scene]
    )
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((14, 14, 785, 345), 18, outline="#a78072", width=2)
    draw.rounded_rectangle((21, 21, 778, 338), 15, outline="#6b5368")
    draw.arc((226, 31, 574, 327), 180, 360, fill="#876d80", width=2)
    draw.arc((235, 39, 565, 318), 180, 360, fill="#66556f", width=1)

    rng = Random(5)
    for _ in range(75 if scene == "celebration" else 36):
        x, y = rng.randrange(38, 762), rng.randrange(35, 310)
        if 252 < x < 548 and 75 < y < 292:
            continue
        if scene == "celebration":
            draw.line((x, y, x + rng.randrange(-8, 9), y + 7),
                      fill=rng.choice(_CANDLE_COLORS), width=3)
        else:
            draw.ellipse((x, y, x + 2, y + 2), fill="#a28393")
    for x, y in ((98, 102), (161, 197), (651, 77), (701, 195)):
        draw.polygon(((x, y - 10), (x + 3, y - 3), (x + 9, y),
                      (x + 3, y + 3), (x, y + 10), (x - 3, y + 3),
                      (x - 9, y), (x - 3, y - 3)), fill="#e0b48d")

    draw.ellipse((236, 280, 564, 316), fill="#241b33")
    draw.rounded_rectangle((384, 276, 416, 307), 8, fill="#ad7e76")
    draw.ellipse((332, 295, 468, 312), fill="#ca9783")
    draw.ellipse((248, 258, 552, 291), fill="#bb8980", outline="#eec6a3", width=2)
    draw.rounded_rectangle((269, 207, 531, 274), 17, fill="#c78786")
    draw.ellipse((269, 187, 531, 226), fill="#ffdec0")
    draw.rounded_rectangle((300, 158, 500, 220), 15, fill="#dd9c99")
    draw.ellipse((300, 138, 500, 179), fill="#ffe1c6")
    draw.arc((314, 143, 486, 172), 190, 349, fill="#edae9b", width=2)
    draw.line((285, 239, 515, 239), fill="#f3c1a8", width=2)
    for x in range(289, 520, 20):
        draw.ellipse((x, 250, x + 5, 255), fill="#ffe1bd")

    font = ImageFont.load_default(size=13)
    for index in range(candle_count):
        x = 400 + (2 * index - candle_count + 1) * 19
        lit = index >= blown_out
        draw.rounded_rectangle((x - 8, 106, x + 8, 158), 4,
                               fill=_CANDLE_COLORS[index] if lit else "#a29aab",
                               outline="#f2d5be")
        draw.line((x - 6, 117, x + 6, 111), fill="#f4d0bd", width=2)
        draw.line((x - 6, 128, x + 6, 122), fill="#f4d0bd", width=2)
        draw.line((x, 99, x, 107), fill="#533746", width=2)
        if lit:
            draw.ellipse((x - 14, 72, x + 14, 105), fill="#805359")
            draw.polygon(((x, 73), (x + 9, 91), (x + 7, 99),
                          (x, 103), (x - 7, 99), (x - 9, 91)), fill="#ffc16d")
            draw.ellipse((x - 4, 88, x + 4, 100), fill="#fff1bc")
        draw.text((x, 144), str(index + 1), font=font, anchor="mm", fill="#302237")

    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def cake_attachment(candle_count: int, blown_out: int, scene: str) -> discord.File:
    return discord.File(
        BytesIO(_cake_image(candle_count, blown_out, scene)),
        filename="anniversary-cake.png",
        description=f"Illustrated anniversary cake with {candle_count - blown_out} lit candles.",
    )
