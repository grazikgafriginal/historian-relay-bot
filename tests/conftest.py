import sys
from pathlib import Path

import pytest

# Make sure `import historian_relay_bot` works regardless of how pytest is invoked.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def no_coin_animation(monkeypatch):
    """Most tests don't care about the coin-toss GIF; tests of the animation itself switch it back on."""
    from historian_relay_bot.cogs import candy

    monkeypatch.setattr(candy, "FLIP_ANIMATION", False)
