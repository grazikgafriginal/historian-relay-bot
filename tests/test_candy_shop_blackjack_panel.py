"""The 'Top blackjack players' panel in /candy shop."""
import asyncio
import tempfile
import types
from pathlib import Path

from historian_relay_bot.cogs import candy
from historian_relay_bot.db import Database

SCHEMA = str(Path(__file__).resolve().parent.parent / "schema.sql")
G = 1


def scenario(body):
    async def runner():
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(str(Path(tmp) / "t.db"))
            await db.connect()
            await db.init_schema(SCHEMA)
            try:
                await db.candy_shop_add(G, name="Lucky Charm", description="A charm", price=100, role_id=None, stock=None)
                await body(db)
            finally:
                await db.close()

    asyncio.run(runner())


def shop_ctx(db, uid=1):
    sent = []

    async def send(*args, **kw):
        sent.append(kw["embed"])

    member = types.SimpleNamespace(id=uid, display_name=f"P{uid}", guild_permissions=types.SimpleNamespace(manage_guild=False))
    ctx = types.SimpleNamespace(guild=types.SimpleNamespace(id=G), author=member, send=send,
                                channel=types.SimpleNamespace(id=5, parent_id=None))
    cog = candy.CandyCog(types.SimpleNamespace(db=db, cfg=types.SimpleNamespace(CANDY_COMMAND_CHANNEL_IDS=[], CANDY_WORK_CHANNEL_IDS=[])))
    return cog, ctx, sent


async def play(db, uid, payouts):
    for n, payout in enumerate(payouts):
        hid = f"{uid}-{n}"
        await db.candy_bj_start(G, uid, hid, 100)
        await db.candy_bj_settle(hid, payout)


def panel(embed):
    """The 'Top blackjack players' section of the shop embed (a `###` heading in the description), or None."""
    import types
    from test_candy_qol import sections
    body = sections(embed).get("Top blackjack players")
    return None if body is None else types.SimpleNamespace(value=body)


def test_an_empty_board_invites_people_to_play():
    async def body(db):
        cog, ctx, sent = shop_ctx(db)
        await cog.shop.callback(cog, ctx)
        assert "Lucky Charm" in sent[0].description          # the shop itself is unchanged
        assert "Nobody has played yet" in panel(sent[0]).value and "/bj" in panel(sent[0]).value

    scenario(body)


def test_the_panel_shows_the_top_three_by_net_winnings_and_the_viewers_rank():
    async def body(db):
        await play(db, 1, [300])                 # +200
        await play(db, 2, [0, 0])                # -200
        await play(db, 3, [250, 100])            # +150
        await play(db, 4, [500])                 # +400
        await play(db, 5, [100])                 # +0  (pushes still count as played)
        cog, ctx, sent = shop_ctx(db, uid=2)     # the viewer is last of five
        await cog.shop.callback(cog, ctx)
        value = panel(sent[0]).value
        lines = value.split("\n")
        assert lines[0].startswith("🥇 <@4>") and "+400" in lines[0]
        assert lines[1].startswith("🥈 <@1>") and lines[2].startswith("🥉 <@3>")
        assert "<@5>" not in value and "<@2>" not in value.split("You're")[0]   # only three are listed
        assert "You're **#5** of 5" in value
        assert "/top board:blackjack" in value
        assert sent[0].fields == []                                     # one block: no separate field rows

        cog, ctx, sent = shop_ctx(db, uid=4)     # the leader doesn't get a "your rank" line
        await cog.shop.callback(cog, ctx)
        assert "You're" not in panel(sent[0]).value

    scenario(body)


def test_a_failing_panel_never_breaks_the_shop(monkeypatch):
    async def body(db):
        cog, ctx, sent = shop_ctx(db)

        async def boom(*a, **k):
            raise RuntimeError("db hiccup")

        monkeypatch.setattr(db, "candy_top", boom)
        await cog.shop.callback(cog, ctx)
        assert "Lucky Charm" in sent[0].description and panel(sent[0]) is None

    scenario(body)
