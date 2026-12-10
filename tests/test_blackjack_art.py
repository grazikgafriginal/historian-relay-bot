"""The table drawing: every card renders, and the picture changes with the hand."""
import io

from PIL import Image

from historian_relay_bot.cogs.blackjack_art import HEIGHT, WIDTH, table_attachment
from historian_relay_bot.utils.blackjack import RANKS, SUITS, Card


def png(file):
    return file.fp.read()


def test_every_card_in_the_deck_can_be_drawn():
    deck = [Card(r, s) for s in SUITS for r in RANKS]
    for i in range(0, 52, 6):
        chunk = deck[i:i + 6]
        data = png(table_attachment(chunk, [deck[(i + 1) % 52], deck[(i + 2) % 52]], hide_hole=False))
        image = Image.open(io.BytesIO(data))
        assert image.format == "PNG" and image.size == (WIDTH, HEIGHT)


def test_the_hole_card_stays_hidden_and_the_picture_changes_with_every_state():
    player = [Card("10", "♠"), Card("7", "♥")]
    dealer = [Card("K", "♦"), Card("6", "♣")]
    hidden = table_attachment(player, dealer, hide_hole=True)
    shown = table_attachment(player, dealer, hide_hole=False)
    won = table_attachment(player, dealer, hide_hole=False, banner="WIN")
    more = table_attachment(player + [Card("2", "♠")], dealer, hide_hole=False)
    images = {png(f) for f in (hidden, shown, won, more)}
    assert len(images) == 4
    assert hidden.filename == "blackjack.png"
    assert "showing K♦" in hidden.description and "6♣" not in hidden.description   # alt text must not leak the hole card
    assert "6♣" in shown.description


def test_a_long_hand_still_fits_on_the_table():
    many = [Card("2", "♠"), Card("A", "♥"), Card("3", "♦"), Card("2", "♣"), Card("A", "♠"), Card("3", "♥"), Card("2", "♥")]
    image = Image.open(io.BytesIO(png(table_attachment(many, many[:3], hide_hole=False))))
    assert image.size == (WIDTH, HEIGHT)
