"""The table drawing: every card renders, and the picture changes with the hand."""
import io

from PIL import Image

from historian_relay_bot.cogs.blackjack_art import HEIGHT, WIDTH, table_attachment
from historian_relay_bot.utils.blackjack import RANKS, SUITS, Card


def png(file):
    file.fp.seek(0)
    return file.fp.read()


def test_every_card_in_the_deck_can_be_drawn():
    deck = [Card(r, s) for s in SUITS for r in RANKS]
    for i in range(0, 52, 6):
        chunk = deck[i:i + 6]
        data = png(table_attachment([chunk], [deck[(i + 1) % 52], deck[(i + 2) % 52]], hide_hole=False))
        image = Image.open(io.BytesIO(data))
        assert image.format == "PNG" and image.size == (WIDTH, HEIGHT)


def test_the_hole_card_stays_hidden_and_the_picture_changes_with_every_state():
    player = [Card("10", "♠"), Card("7", "♥")]
    dealer = [Card("K", "♦"), Card("6", "♣")]
    hidden = table_attachment([player], dealer, hide_hole=True)
    shown = table_attachment([player], dealer, hide_hole=False)
    won = table_attachment([player], dealer, hide_hole=False, banners=["WIN"])
    more = table_attachment([player + [Card("2", "♠")]], dealer, hide_hole=False)
    images = {png(f) for f in (hidden, shown, won, more)}
    assert len(images) == 4
    assert hidden.filename == "blackjack.png"
    assert "showing K♦" in hidden.description and "6♣" not in hidden.description   # alt text must not leak the hole card
    assert "6♣" in shown.description


def test_a_long_hand_still_fits_on_the_table():
    many = [Card("2", "♠"), Card("A", "♥"), Card("3", "♦"), Card("2", "♣"), Card("A", "♠"), Card("3", "♥"), Card("2", "♥")]
    image = Image.open(io.BytesIO(png(table_attachment([many], many[:3], hide_hole=False))))
    assert image.size == (WIDTH, HEIGHT)


def test_a_split_table_shows_both_hands_and_highlights_the_active_one():
    h1 = [Card("8", "♠"), Card("3", "♥")]
    h2 = [Card("8", "♣"), Card("10", "♦")]
    dealer = [Card("9", "♦"), Card("7", "♣")]
    first = table_attachment([h1, h2], dealer, hide_hole=True, active=0)
    second = table_attachment([h1, h2], dealer, hide_hole=True, active=1)
    done = table_attachment([h1, h2], dealer, hide_hole=False, banners=["LOSE", "WIN"])
    assert len({png(first), png(second), png(done), png(table_attachment([h1], dealer, hide_hole=True))}) == 4
    assert "hand 1: 8♠ 3♥ (total 11)" in first.description and "hand 2: 8♣ 10♦ (total 18)" in first.description
    for f in (first, second, done):
        assert Image.open(io.BytesIO(png(f))).size == (WIDTH, HEIGHT)


def test_a_split_hand_with_many_cards_still_renders():
    many = [Card("A", "♠"), Card("A", "♥"), Card("A", "♦"), Card("A", "♣"), Card("2", "♠"), Card("2", "♥"), Card("2", "♦"), Card("2", "♣")]
    image = Image.open(io.BytesIO(png(table_attachment([many, many[:2]], many[:2], hide_hole=False, banners=["BUST", "PUSH"]))))
    assert image.size == (WIDTH, HEIGHT)


def test_every_number_card_has_as_many_pips_as_its_value_and_all_52_cards_draw():
    from historian_relay_bot.cogs import blackjack_art as art

    for rank in "2 3 4 5 6 7 8 9 10".split():
        assert len(art._PIP_LAYOUTS[rank]) == int(rank), rank            # a 7 shows seven suit symbols, like a real deck
    assert len(art._PIP_LAYOUTS["A"]) == 1
    for suit in "♥♦♠♣":
        for rank in "A 2 3 4 5 6 7 8 9 10 J Q K".split():
            face = art._card_face(rank, suit)
            assert face.size == (art.CARD_W, art.CARD_H) and face.mode == "RGBA"
    # the layouts only use columns 0-2 and heights between 0 and 1, so no pip can fall off the card
    assert all(c in (0, 1, 2) and 0 <= y <= 1 for layout in art._PIP_LAYOUTS.values() for c, y in layout)
