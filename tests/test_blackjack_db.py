"""The blackjack money layer: stakes are taken atomically and every hand pays out exactly once."""
import asyncio
import tempfile
from pathlib import Path

from historian_relay_bot.db import CANDY_STARTING_BALANCE as START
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
                await body(db)
            finally:
                await db.close()

    asyncio.run(runner())


async def bal(db, uid):
    return (await db.candy_get(G, uid))["candy"]


async def open_hands(db):
    return [r["hand_id"] for r in await db.fetchall("SELECT hand_id FROM candy_blackjack_hands")]


def test_starting_takes_the_stake_and_an_unaffordable_hand_changes_nothing():
    async def body(db):
        assert await db.candy_bj_start(G, 1, "h1", 300)
        assert await bal(db, 1) == START - 300 and await open_hands(db) == ["h1"]
        assert not await db.candy_bj_start(G, 1, "h2", START)  # only START - 300 left
        assert await bal(db, 1) == START - 300 and await open_hands(db) == ["h1"]

    scenario(body)


def test_extra_stake_for_a_double_or_split_is_taken_atomically_or_not_at_all():
    async def body(db):
        await db.candy_bj_start(G, 1, "h1", 300)
        assert await db.candy_bj_add_stake("h1", 300) == 600       # a double down: the hand's stake doubles
        assert await bal(db, 1) == START - 600
        assert await db.candy_bj_add_stake("h1", 300) == 900       # ...and a split adds another equal stake
        assert await db.candy_bj_add_stake("h1", 5000) is None     # can't afford it: nothing changes
        assert await db.candy_bj_add_stake("h1", 101) is None      # 100 left, 101 is one too many
        assert await bal(db, 1) == START - 900
        assert await db.candy_bj_add_stake("nope", 100) is None
        assert await db.candy_bj_add_stake("h1", 0) is None and await db.candy_bj_add_stake("h1", -50) is None
        assert await db.candy_bj_settle("h1", 1800) == 900         # the settled stake is the total in play
        assert await bal(db, 1) == START + 900
        assert (await db.candy_get(G, 1))["blackjack_net"] == 900

    scenario(body)


def test_simultaneous_extra_stakes_cannot_overspend():
    async def body(db):
        await db.candy_update(G, 1, candy=-(START - 500))           # 500 candy
        await db.candy_bj_start(G, 1, "h1", 100)                    # 400 left
        results = await asyncio.gather(*[db.candy_bj_add_stake("h1", 100) for _ in range(8)])
        assert sorted(r for r in results if r is not None) == [200, 300, 400, 500]   # exactly four got through
        assert await bal(db, 1) == 0                                # never negative

    scenario(body)


def test_a_hand_pays_exactly_once_and_records_the_stats():
    async def body(db):
        await db.candy_bj_start(G, 1, "h1", 100)
        assert await db.candy_bj_settle("h1", 250, natural=True) == 100
        assert await db.candy_bj_settle("h1", 250, natural=True) is None   # a second settle pays nothing
        assert await db.candy_bj_refund("h1") is False                     # ...and neither does a late refund
        assert await bal(db, 1) == START + 150
        row = await db.candy_get(G, 1)
        assert (row["blackjack_hands"], row["blackjack_wins"], row["blackjack_naturals"], row["blackjack_net"]) == (1, 1, 1, 150)

        await db.candy_bj_start(G, 1, "h2", 100)
        await db.candy_bj_settle("h2", 0)                                  # a loss
        await db.candy_bj_start(G, 1, "h3", 100)
        await db.candy_bj_settle("h3", 100)                                # a push counts as played, not won
        row = await db.candy_get(G, 1)
        assert (row["blackjack_hands"], row["blackjack_wins"], row["blackjack_net"]) == (3, 1, 50)
        assert await open_hands(db) == []

    scenario(body)


def test_simultaneous_settles_pay_once():
    async def body(db):
        await db.candy_bj_start(G, 1, "h1", 100)
        results = await asyncio.gather(*[db.candy_bj_settle("h1", 200) for _ in range(5)])
        assert sorted(r is None for r in results) == [False, True, True, True, True]
        assert await bal(db, 1) == START + 100

    scenario(body)


def test_refunds_restore_the_stake_without_counting_a_hand():
    async def body(db):
        await db.candy_bj_start(G, 1, "h1", 100)
        await db.candy_bj_start(G, 2, "h2", 250)
        await db.candy_bj_add_stake("h2", 250)
        assert await db.candy_bj_refund_all() == 2
        assert (await bal(db, 1), await bal(db, 2)) == (START, START)
        assert (await db.candy_get(G, 1))["blackjack_hands"] == 0
        assert await db.candy_bj_refund_all() == 0

    scenario(body)


def test_the_blackjack_leaderboard_ranks_by_net_and_ignores_non_players():
    async def body(db):
        for uid, payout in ((1, 300), (2, 0), (3, 150)):
            await db.candy_bj_start(G, uid, f"h{uid}", 100)
            await db.candy_bj_settle(f"h{uid}", payout)
        await db.candy_get(G, 4)  # has an account but never played
        top = await db.candy_top(G, 10, "blackjack")
        assert [(r["user_id"], r["blackjack_net"]) for r in top] == [("1", 200), ("3", 50), ("2", -100)]
        assert await db.candy_rank(G, 2, "blackjack") == (3, 3)
        assert await db.candy_rank(G, 4, "blackjack") is None

    scenario(body)


def test_old_databases_get_the_new_columns():
    async def runner():
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(str(Path(tmp) / "t.db"))
            await db.connect()
            await db.init_schema(SCHEMA)
            for col in ("blackjack_hands", "blackjack_wins", "blackjack_naturals", "blackjack_net"):
                await db._conn.execute(f"ALTER TABLE candy_users DROP COLUMN {col}")
            await db._conn.commit()
            await db.init_schema(SCHEMA)  # what a deploy does on an existing database
            row = await db.candy_get(G, 1)
            assert row["blackjack_hands"] == 0 and row["blackjack_net"] == 0
            await db.close()

    asyncio.run(runner())
