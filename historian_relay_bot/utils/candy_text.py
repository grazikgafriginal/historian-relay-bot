"""Wording shared by the candy cogs, so every "you can't afford that" message tells the player the same useful thing."""


def need_more(have: int, cost: int, what: str) -> str:
    """"You need **340** more candy to upgrade (3,000 needed, you have 2,660)." (never negative, even if funds changed meanwhile)"""
    missing = max(1, cost - have)
    return f"You need **{missing:,}** more candy {what} ({cost:,} needed, you have {have:,})."
