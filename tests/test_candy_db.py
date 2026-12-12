import asyncio
import tempfile
from pathlib import Path

from historian_relay_bot.cogs.candy import steal_success_chance
from historian_relay_bot.db import CANDY_STARTING_BALANCE, CANDY_TICKET_PRICE, Database

SCHEMA = str(Path(__file__).resolve().parent.parent / "schema.sql")
G = 1


def run_with_db(coro_fn):
    async def runner():
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(str(Path(tmp) / "t.db"))
            await db.connect()
            await db.init_schema(SCHEMA)
            try:
                await coro_fn(db)
            finally:
                await db.close()

    asyncio.run(runner())


def test_new_accounts_start_with_starting_balance():
    async def body(db):
        row = await db.candy_get(G, 10)
        assert row["candy"] == CANDY_STARTING_BALANCE
        assert await db.candy_get(G, 11, create=False) is None

    run_with_db(body)


def test_concurrent_spends_never_overdraw():
    async def body(db):
        # 1000 candy, ten simultaneous 300-candy bets: exactly three can be afforded.
        results = await asyncio.gather(
            *[db.candy_update(G, 1, candy=-300, require_candy=300) for _ in range(10)]
        )
        assert sum(results) == 3
        assert (await db.candy_get(G, 1))["candy"] == 100

    run_with_db(body)


def test_transfer_is_atomic_and_refuses_overdraft():
    async def body(db):
        assert await db.candy_transfer(G, 1, 2, 400)
        assert not await db.candy_transfer(G, 1, 2, 700)  # only 600 left
        assert (await db.candy_get(G, 1))["candy"] == 600
        assert (await db.candy_get(G, 2))["candy"] == 1400

    run_with_db(body)


def test_cooldown_only_starts_once():
    async def body(db):
        assert await db.candy_claim_cooldown(G, 1, "last_work_ts", 1000, 300)
        assert not await db.candy_claim_cooldown(G, 1, "last_work_ts", 1100, 300)
        assert await db.candy_claim_cooldown(G, 1, "last_work_ts", 1300, 300)

    run_with_db(body)


def test_upgrade_cost_scales_and_caps():
    async def body(db):
        await db.candy_update(G, 1, candy=1_000_000)
        spent = 0
        for level in range(1, 10):
            assert await db.candy_upgrade(G, 1, base_cost=1000, step_cost=2000, max_multiplier=10)
            spent += 1000 + 2000 * level  # cost at the multiplier you're upgrading *from*
        row = await db.candy_get(G, 1)
        assert row["multiplier"] == 10
        assert not await db.candy_upgrade(G, 1, base_cost=1000, step_cost=2000, max_multiplier=10)
        assert row["candy"] == CANDY_STARTING_BALANCE + 1_000_000 - spent

    run_with_db(body)


def test_workers_cap_cost_and_hourly_pay():
    async def body(db):
        assert await db.candy_buy_workers(G, 1, number=5, base_cost=100, step_cost=0, max_workers=100)
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE - 500
        assert not await db.candy_buy_workers(G, 1, number=96, base_cost=100, step_cost=0, max_workers=100)  # cap
        await db.candy_upgrade(G, 1, base_cost=0, step_cost=0, max_multiplier=10)  # multiplier -> 2
        assert await db.candy_pay_workers(3) == 1  # 5 workers x 2 multiplier x 3 per hour
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE - 500 + 5 * 2 * 3

    run_with_db(body)


def test_shield_price_follows_income_and_a_cooldown_follows_every_shield():
    async def body(db):
        buy = lambda hours, now, **kw: db.candy_buy_shield(
            G, 1, hours=hours, now=now, base_per_hour=100, income_pct=50, worker_yield=50, cooldown_s=86_400)
        await db.candy_update(G, 1, candy=10_000)
        await db.candy_buy_workers(G, 1, number=4, base_cost=0, step_cost=0, max_workers=100)
        await db.execute("UPDATE candy_users SET multiplier=2 WHERE user_id='1'"); await db.commit()
        start = (await db.candy_get(G, 1))["candy"]
        # price per hour: 100 + 50% of (4 workers x 2 x 50 = 400/hour) = 300; two hours = 600
        assert await buy(2, 10_000) == ("ok", 600)
        row = await db.candy_get(G, 1)
        assert row["candy"] == start - 600 and row["shield_until"] == 10_000 + 7200
        # the cooldown starts when the shield ENDS: nothing can be bought until a day after that
        assert row["shield_cooldown_until"] == 10_000 + 7200 + 86_400
        assert await buy(1, 10_500) == ("cooldown", 10_000 + 7200 + 86_400)          # shielded right now
        assert await buy(1, 10_000 + 7200 + 100) == ("cooldown", 10_000 + 7200 + 86_400)   # shield over, still cooling down
        assert (await db.candy_get(G, 1))["candy"] == start - 600                      # failed attempts cost nothing
        assert await buy(1, 10_000 + 7200 + 86_400) == ("ok", 300)                       # the moment the cooldown ends
        # can't afford it: nothing changes and no cooldown is started
        await db.candy_update(G, 2, candy=-900)
        assert await db.candy_buy_shield(G, 2, hours=24, now=5, base_per_hour=100, income_pct=50, worker_yield=50, cooldown_s=86_400) == ("funds", 2400)
        assert (await db.candy_get(G, 2))["shield_cooldown_until"] == 0

    run_with_db(body)


def test_lottery_buy_draw_pays_pot_and_resets():
    async def body(db):
        assert await db.candy_lottery_draw(G) is None
        assert await db.candy_lottery_buy(G, 1, 4)
        assert await db.candy_lottery_buy(G, 2, 6)
        assert not await db.candy_lottery_buy(G, 2, 10_000)  # can't afford
        assert await db.candy_lottery_tickets(G) == 10
        assert await db.candy_lottery_tickets(G, 2) == 6
        winner, pot = await db.candy_lottery_draw(G)
        assert pot == 10 * CANDY_TICKET_PRICE
        assert winner in (1, 2)
        total = (await db.candy_get(G, 1))["candy"] + (await db.candy_get(G, 2))["candy"]
        assert total == 2 * CANDY_STARTING_BALANCE  # candy only moved, none created or lost
        assert await db.candy_lottery_tickets(G) == 0

    run_with_db(body)


def test_reset_scales_with_multiplier():
    async def body(db):
        await db.candy_upgrade(G, 1, base_cost=0, step_cost=0, max_multiplier=10)
        await db.candy_update(G, 1, candy=12345)
        await db.candy_reset_all(G)
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE * 2

    run_with_db(body)


def test_steal_chance_shape():
    assert steal_success_chance(10, 1000, 0) > 0.99  # tiny slice: nearly certain
    assert abs(steal_success_chance(200, 1000, 0) - 0.5) < 1e-9  # a fifth: coin flip
    assert steal_success_chance(1000, 1000, 0) < 0.001  # everything: hopeless
    assert abs(steal_success_chance(200, 1000, 10) - 0.4) < 1e-9  # each attempt costs 1%
    assert steal_success_chance(1, 1, 0) > 0  # tiny balances don't divide by zero


def test_leaderboard_order_ties_and_rank():
    async def body(db):
        assert await db.candy_top(G) == []
        assert await db.candy_rank(G, 1) is None
        for uid, extra in ((1, 0), (2, 500), (3, 500), (4, -400)):
            await db.candy_update(G, uid, candy=extra)
        await db.candy_update(2, 99, candy=10_000)  # other guilds never leak in
        top = await db.candy_top(G, 3)
        # 2 and 3 tie on 1500; the earlier account ranks first. Limit is respected.
        assert [r["user_id"] for r in top] == ["2", "3", "1"]
        assert await db.candy_rank(G, 2) == (1, 4)
        assert await db.candy_rank(G, 3) == (2, 4)
        assert await db.candy_rank(G, 4) == (4, 4)

    run_with_db(body)


def _add(db, name="Gold Star", price=300, role_id=None, stock=None):
    return db.candy_shop_add(G, name=name, description="d", price=price, role_id=role_id, stock=stock)


def test_shop_add_validates_and_find_is_case_insensitive():
    async def body(db):
        item_id = await _add(db)
        assert isinstance(item_id, int)
        assert await _add(db, name="gold star") == "duplicate"  # names are unique, ignoring case
        assert (await db.candy_shop_find(G, "GOLD STAR"))["id"] == item_id
        assert (await db.candy_shop_find(G, f"#{item_id}"))["id"] == item_id  # by number too
        assert await db.candy_shop_find(2, "Gold Star") is None  # per guild
        from historian_relay_bot.db import CANDY_SHOP_MAX_ITEMS
        for n in range(CANDY_SHOP_MAX_ITEMS - 1):
            assert isinstance(await _add(db, name=f"item{n}"), int)
        assert await _add(db, name="one too many") == "full"

    run_with_db(body)


def test_shop_buy_charges_and_records_inventory():
    async def body(db):
        item_id = await _add(db, price=300)
        status, item = await db.candy_shop_buy(G, 1, item_id)
        assert status == "ok" and item["name"] == "Gold Star"
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE - 300
        # perks (no role) are repeatable and stack in the inventory
        assert (await db.candy_shop_buy(G, 1, item_id))[0] == "ok"
        inv = await db.candy_inventory(G, 1)
        assert [(r["name"], r["quantity"]) for r in inv] == [("Gold Star", 2)]
        assert (await db.candy_shop_buy(G, 1, item_id))[0] == "ok"
        assert (await db.candy_shop_buy(G, 1, item_id))[0] == "funds"  # 1000 - 3*300 = 100 left
        assert (await db.candy_get(G, 1))["candy"] == 100  # a refused purchase costs nothing
        assert (await db.candy_shop_buy(G, 1, 999))[0] == "missing"

    run_with_db(body)


def test_role_items_can_only_be_bought_once():
    async def body(db):
        item_id = await _add(db, role_id=555)
        assert (await db.candy_shop_buy(G, 1, item_id))[0] == "ok"
        assert (await db.candy_shop_buy(G, 1, item_id))[0] == "owned"
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE - 300

    run_with_db(body)


def test_limited_stock_cannot_be_oversold_under_concurrency():
    async def body(db):
        item_id = await _add(db, price=10, stock=2)
        results = await asyncio.gather(*[db.candy_shop_buy(G, u, item_id) for u in range(1, 8)])
        statuses = sorted(r[0] for r in results)
        assert statuses.count("ok") == 2 and statuses.count("sold_out") == 5
        assert (await db.candy_shop_list(G))[0]["stock"] == 0
        # only the two real buyers were charged
        charged = sum([(await db.candy_get(G, u))["candy"] < CANDY_STARTING_BALANCE for u in range(1, 8)])
        assert charged == 2

    run_with_db(body)


def test_refund_restores_candy_stock_and_inventory():
    async def body(db):
        item_id = await _add(db, price=300, role_id=555, stock=3)
        assert (await db.candy_shop_buy(G, 1, item_id))[0] == "ok"
        await db.candy_shop_refund(G, 1, item_id)
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE
        assert (await db.candy_shop_list(G))[0]["stock"] == 3
        assert await db.candy_inventory(G, 1) == []
        assert (await db.candy_shop_buy(G, 1, item_id))[0] == "ok"  # and they can buy it again

    run_with_db(body)


def test_removed_items_vanish_from_shop_but_stay_in_inventories():
    async def body(db):
        item_id = await _add(db)
        await db.candy_shop_buy(G, 1, item_id)
        assert await db.candy_shop_remove(G, item_id)
        assert not await db.candy_shop_remove(G, item_id)
        assert await db.candy_shop_list(G) == []
        assert (await db.candy_shop_buy(G, 2, item_id))[0] == "missing"
        inv = await db.candy_inventory(G, 1)
        assert inv[0]["name"] == "Gold Star" and not inv[0]["active"]
        assert isinstance(await _add(db), int)  # the name is free to reuse

    run_with_db(body)


def test_starter_items_are_valid_and_seedable():
    from historian_relay_bot.cogs.candy import STARTER_ITEMS
    from historian_relay_bot.db import CANDY_SHOP_MAX_ITEMS

    names = [n.lower() for n, *_ in STARTER_ITEMS]
    assert len(names) == len(set(names)) and len(names) <= CANDY_SHOP_MAX_ITEMS
    for name, price, stock, description in STARTER_ITEMS:
        assert 1 <= len(name) <= 40 and len(description) <= 150 and price >= 1 and (stock is None or stock >= 1)

    async def body(db):
        for name, price, stock, description in STARTER_ITEMS:
            assert isinstance(await db.candy_shop_add(G, name=name, description=description, price=price, role_id=None, stock=stock), int)
        # seeding twice never duplicates
        for name, price, stock, description in STARTER_ITEMS:
            assert await db.candy_shop_add(G, name=name, description=description, price=price, role_id=None, stock=stock) == "duplicate"
        assert len(await db.candy_shop_list(G)) == len(STARTER_ITEMS)

    run_with_db(body)


# ---------------- streaks, goals, seasonal items, migration ----------------

H = 3600


def test_daily_streak_builds_resets_and_respects_cooldown():
    async def body(db):
        claim = lambda now: db.candy_claim_daily(G, 1, now, cooldown=20 * H, streak_window=48 * H)
        t = 1_000_000
        assert await claim(t) == 1
        assert await claim(t + 19 * H) is None  # still on cooldown
        assert await claim(t + 24 * H) == 2  # next day: streak continues
        assert await claim(t + 24 * H + 47 * H) == 3  # late but inside the 48h window
        assert await claim(t + 24 * H + 47 * H + 49 * H) == 1  # missed the window: back to 1
        row = await db.candy_get(G, 1)
        assert row["daily_streak"] == 1 and row["best_streak"] == 3  # best is kept

    run_with_db(body)


def test_concurrent_daily_claims_only_succeed_once():
    async def body(db):
        results = await asyncio.gather(
            *[db.candy_claim_daily(G, 1, 5_000, cooldown=20 * H, streak_window=48 * H) for _ in range(8)]
        )
        assert results.count(1) == 1 and results.count(None) == 7

    run_with_db(body)


def test_goal_reward_is_paid_exactly_once_even_concurrently():
    async def body(db):
        results = await asyncio.gather(*[db.candy_goal_award(G, 1, "first_shift", 50) for _ in range(6)])
        assert results.count(True) == 1
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE + 50
        assert await db.candy_goals_done(G, 1) == {"first_shift"}
        assert await db.candy_goals_done(G, 2) == set()

    run_with_db(body)


def test_goal_definitions_are_a_sane_path():
    from historian_relay_bot.cogs.candy import GOALS, MAX_MULTIPLIER

    ids = [g.id for g in GOALS]
    assert len(ids) == len(set(ids)) and 5 <= len(GOALS) <= 12
    assert all(g.reward > 0 and g.target >= 1 for g in GOALS)
    assert max(g.target for g in GOALS if g.id == "maxed_out") == MAX_MULTIPLIER
    # rewards grow along the path (later steps are harder and pay more)
    rewards = [g.reward for g in GOALS]
    assert rewards[-1] == max(rewards)
    row = {"work_count": 1, "best_streak": 0, "worker_count": 0, "candy": 0, "steals_won": 0, "multiplier": 1, "gambling_count": 0}
    assert [g.id for g in GOALS if g.stat(row) >= g.target] == ["first_shift"]


def test_seasonal_items_stop_selling_and_free_their_slot():
    from historian_relay_bot.db import now_ts

    async def body(db):
        soon = now_ts() + 3600
        item = await db.candy_shop_add(G, name="Evergreen", description="", price=10, role_id=555, stock=None, available_until=soon)
        assert (await db.candy_shop_list(G))[0]["available_until"] == soon
        assert (await db.candy_shop_buy(G, 1, item))[0] == "ok"
        # the season ends
        await db.execute("UPDATE candy_shop_items SET available_until=? WHERE id=?", (now_ts() - 1, item))
        await db.commit()
        assert await db.candy_shop_list(G) == []  # hidden
        assert (await db.candy_shop_buy(G, 2, item))[0] == "expired"  # can't be bought
        assert (await db.candy_inventory(G, 1))[0]["name"] == "Evergreen"  # buyers keep it
        # next year's "Evergreen" can be added: the expired one is retired automatically
        again = await db.candy_shop_add(G, name="Evergreen", description="", price=10, role_id=555, stock=None, available_until=now_ts() + 99)
        assert isinstance(again, int) and again != item

    run_with_db(body)


def test_steals_won_counter():
    async def body(db):
        await db.candy_update(G, 1, steals_won=1)
        await db.candy_update(G, 1, steals_won=1)
        assert (await db.candy_get(G, 1))["steals_won"] == 2

    run_with_db(body)


def test_parse_last_day():
    import datetime
    import pytest
    from historian_relay_bot.cogs.candy import _parse_last_day

    future = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()
    ts = _parse_last_day(future)
    d = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)
    assert (d.hour, d.minute) == (0, 0) and d.date() == datetime.date.fromisoformat(future) + datetime.timedelta(days=1)
    with pytest.raises(ValueError):
        _parse_last_day("2001-01-01")  # past
    with pytest.raises(ValueError):
        _parse_last_day("christmas")


def test_migration_upgrades_tables_from_the_earlier_deploy():
    """Production already has candy tables without the new columns; init_schema must upgrade them in place."""
    import sqlite3

    async def runner():
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "old.db")
            old = sqlite3.connect(path)
            old.executescript(
                """
                CREATE TABLE candy_users (guild_id TEXT NOT NULL, user_id TEXT NOT NULL, candy INTEGER NOT NULL DEFAULT 1000,
                  multiplier INTEGER NOT NULL DEFAULT 1, worker_count INTEGER NOT NULL DEFAULT 0,
                  stealing_attempts INTEGER NOT NULL DEFAULT 0, stolen_from INTEGER NOT NULL DEFAULT 0,
                  gifts_claimed INTEGER NOT NULL DEFAULT 0, work_count INTEGER NOT NULL DEFAULT 0,
                  gambling_count INTEGER NOT NULL DEFAULT 0, shield_until INTEGER NOT NULL DEFAULT 0,
                  last_work_ts INTEGER, last_daily_ts INTEGER, PRIMARY KEY (guild_id, user_id));
                CREATE TABLE candy_shop_items (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id TEXT NOT NULL, name TEXT NOT NULL,
                  description TEXT NOT NULL DEFAULT '', price INTEGER NOT NULL, role_id TEXT, stock INTEGER,
                  active INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL);
                INSERT INTO candy_users(guild_id, user_id, candy, multiplier, work_count) VALUES ('1', '42', 777, 4, 9);
                INSERT INTO candy_shop_items(guild_id, name, price, created_at) VALUES ('1', 'Old Item', 5, 1);
                """
            )
            old.commit(); old.close()

            db = Database(path)
            await db.connect()
            await db.init_schema(SCHEMA)
            await db.init_schema(SCHEMA)  # and re-running is harmless
            try:
                row = await db.candy_get(G, 42, create=False)
                assert (row["candy"], row["multiplier"], row["work_count"]) == (777, 4, 9)  # data intact
                assert (row["steals_won"], row["daily_streak"], row["best_streak"]) == (0, 0, 0)  # new columns, defaulted
                assert (row["flip_bonus_day"], row["flip_bonus_used"]) == (0, 0)  # lucky-flip columns too
                assert (row["coinflip_net"], row["rps_wins"], row["rps_net"]) == (0, 0, 0)  # coinflip/RPS stats too
                items = await db.candy_shop_list(G)
                assert items[0]["name"] == "Old Item" and items[0]["available_until"] is None  # still on sale
                assert await db.candy_claim_daily(G, 42, 9_999, cooldown=1, streak_window=100) == 1  # new code works on old data
            finally:
                await db.close()

    asyncio.run(runner())


def test_worker_price_escalates_with_workers_already_owned():
    from historian_relay_bot.db import candy_worker_cost

    # closed form == buying them one at a time
    for owned in (0, 3, 40):
        for n in (1, 2, 7):
            assert candy_worker_cost(owned, n, 100, 25) == sum(100 + 25 * (owned + i) for i in range(n))
    assert candy_worker_cost(0, 1, 100, 25) == 100 and candy_worker_cost(10, 1, 100, 25) == 350

    async def body(db):
        await db.candy_update(G, 1, candy=1_000_000)
        total = 0
        for n in (1, 3, 2):  # three separate purchases: 1, then 3, then 2 workers
            owned = (await db.candy_get(G, 1))["worker_count"]
            assert await db.candy_buy_workers(G, 1, number=n, base_cost=100, step_cost=25, max_workers=100)
            total += candy_worker_cost(owned, n, 100, 25)
        row = await db.candy_get(G, 1)
        assert row["worker_count"] == 6 and row["candy"] == CANDY_STARTING_BALANCE + 1_000_000 - total
        assert total == sum(100 + 25 * i for i in range(6))  # = 6 workers bought in order

    run_with_db(body)


def test_quadratic_worker_price_matches_buying_one_at_a_time_in_python_and_sql():
    from historian_relay_bot.db import candy_worker_cost

    # a purchase is rounded once overall, so compare against the exact (unrounded) sum
    for owned in (0, 5, 250):
        for n in (1, 4, 30):
            exact = sum(100 + 25 * (owned + i) + (owned + i) ** 2 / 10 for i in range(n))
            assert abs(candy_worker_cost(owned, n, 100, 25, 10) - exact) < 1
    assert candy_worker_cost(100, 1, 100, 25, 10) == 3_600 and candy_worker_cost(700, 1, 100, 25, 10) == 66_600

    async def body(db):
        await db.candy_update(G, 1, candy=10_000_000)
        total = 0
        for n in (1, 7, 40, 2):
            owned = (await db.candy_get(G, 1))["worker_count"]
            before = (await db.candy_get(G, 1))["candy"]
            assert await db.candy_buy_workers(G, 1, number=n, base_cost=100, step_cost=25, quad_div=10, max_workers=10_000)
            charged = before - (await db.candy_get(G, 1))["candy"]
            assert charged == candy_worker_cost(owned, n, 100, 25, 10)  # SQL and Python agree to the candy
        # and one that cannot be afforded changes nothing
        await db.candy_update(G, 1, candy=-(await db.candy_get(G, 1))["candy"] + 5)
        assert not await db.candy_buy_workers(G, 1, number=1, base_cost=100, step_cost=25, quad_div=10, max_workers=10_000)

    run_with_db(body)


def test_escalating_worker_purchases_cannot_be_underpriced_by_racing():
    from historian_relay_bot.db import candy_worker_cost

    async def body(db):
        await db.candy_update(G, 1, candy=9_000)  # 10,000 total
        results = await asyncio.gather(
            *[db.candy_buy_workers(G, 1, number=10, base_cost=100, step_cost=25, max_workers=100) for _ in range(6)]
        )
        row = await db.candy_get(G, 1)
        bought = results.count(True)
        # however the race resolves, they were charged exactly the escalating price for what they got
        assert row["worker_count"] == bought * 10
        assert row["candy"] == 10_000 - candy_worker_cost(0, bought * 10, 100, 25) and row["candy"] >= 0

    run_with_db(body)


def test_worker_tuning_stays_worth_buying():
    """Guardrails for the economy numbers, so a future tweak can't quietly make workers pointless or free."""
    from historian_relay_bot.cogs.candy import (
        MAX_MULTIPLIER, MAX_WORKERS, WORKER_BASE_COST, WORKER_COST_STEP, WORKER_YIELD,
    )

    from historian_relay_bot.cogs.candy import WORKER_COST_QUAD

    # the price of the worker you buy when you already own n - 1
    payback_h = lambda n, mult=1: (
        WORKER_BASE_COST + WORKER_COST_STEP * (n - 1) + (n - 1) ** 2 // WORKER_COST_QUAD
    ) / (WORKER_YIELD * mult)
    from historian_relay_bot.cogs.candy import DAILY_RANGE

    daily_avg = sum(DAILY_RANGE) / 2
    assert MAX_WORKERS >= 100_000  # there is no worker limit: only a technical ceiling far out of reach
    assert payback_h(1) <= 4  # the first worker pays for itself within hours
    # With no cap the price rise is what keeps growth in check: each extra worker pays back more slowly than the last.
    assert payback_h(100) <= 3 * 24 and payback_h(1000) > payback_h(100) * 5 and payback_h(10_000) > payback_h(1000) * 5
    assert payback_h(700) >= 30 * 24  # the 700th worker is a long-term investment, not a one-hour payback
    assert payback_h(1000, MAX_MULTIPLIER) <= 14 * 24  # but at a full multiplier even the 1,000th worker pays back within two weeks
    # Workers are the main income: five early workers earn a few dailies a day. Keep that from running away
    # (50/hour each; if you raise WORKER_YIELD, watch /candystats).
    five_workers_per_day = WORKER_YIELD * 24 * 5
    assert 2 * daily_avg <= five_workers_per_day <= 8 * daily_avg


def test_upgrade_price_curve_stays_gentle():
    """Guardrails: the first upgrade stays affordable and later ones climb slowly, not steeply."""
    from historian_relay_bot.cogs.candy import MAX_MULTIPLIER, UPGRADE_BASE_COST, UPGRADE_STEP_COST

    price = lambda m: UPGRADE_BASE_COST + UPGRADE_STEP_COST * m
    prices = [price(m) for m in range(1, MAX_MULTIPLIER)]
    assert prices[0] == 3000  # first upgrade unchanged from before, so early pacing and the goals line up
    assert prices == sorted(prices) and len(set(prices)) == len(prices)  # still gets dearer every level
    assert prices[-1] <= 4 * prices[0]  # but the last is at most ~4x the first (it used to be ~6x)
    assert sum(prices) <= 70_000  # and the full set is far below the old 99,000

    async def body(db):
        await db.candy_update(G, 1, candy=500_000)
        before = (await db.candy_get(G, 1))["candy"]
        for m in range(1, MAX_MULTIPLIER):
            assert await db.candy_upgrade(G, 1, base_cost=UPGRADE_BASE_COST, step_cost=UPGRADE_STEP_COST, max_multiplier=MAX_MULTIPLIER)
        row = await db.candy_get(G, 1)
        assert row["multiplier"] == MAX_MULTIPLIER and before - row["candy"] == sum(prices)

    run_with_db(body)


def test_work_payout_range():
    from historian_relay_bot.cogs.candy import DAILY_RANGE, WORK_COOLDOWN_S, WORK_RANGE

    lo, hi = WORK_RANGE
    assert 0 < lo < hi
    assert (lo + hi) / 2 == 90  # ~20% above the old 50-100 (avg 75)
    # work stays a supplement to /daily rather than overshadowing it: a daily is worth roughly a dozen shifts
    daily_avg = sum(DAILY_RANGE) / 2
    assert 8 <= daily_avg / ((lo + hi) / 2) <= 14 and WORK_COOLDOWN_S == 300


def test_daily_payout_range():
    from historian_relay_bot.cogs.candy import DAILY_RANGE, STREAK_BONUS_PCT, STREAK_MAX_STEPS

    lo, hi = DAILY_RANGE
    assert 0 < lo < hi and (lo + hi) / 2 == 1200  # ~20% above the old 500-1500 (avg 1000)
    assert STREAK_BONUS_PCT * STREAK_MAX_STEPS == 100  # streak still tops out at double
    assert hi * 2 == 3600  # so a 1x player's best possible daily is 3,600 (was 3,000)


def test_coinflip_goal_is_a_try_it_nudge_not_a_money_machine():
    from historian_relay_bot.cogs.candy import GOALS

    goal = next(g for g in GOALS if g.id == "feeling_lucky")
    assert goal.target >= 3 and goal.reward <= 500  # one-time and small: a push to try it, never farmable
    ids = [g.id for g in GOALS]
    assert ids.index("nest_egg") < ids.index("feeling_lucky") < ids.index("sticky_fingers")  # fits the path order


def test_losing_a_coinflip_still_settles_goals(monkeypatch):
    """A loss is a red reply, which normally skips goal settling; coinflip losses must not (regression)."""
    import types

    from historian_relay_bot.cogs import candy

    async def body(db):
        sent = []

        async def send(content=None, **kw):
            sent.append(kw["embed"])

        member = types.SimpleNamespace(
            id=1, display_name="P", display_avatar=types.SimpleNamespace(url="http://x/a.png"),
            guild_permissions=types.SimpleNamespace(manage_guild=False),
        )
        ctx = types.SimpleNamespace(guild=types.SimpleNamespace(id=G), author=member, send=send,
                                    channel=types.SimpleNamespace(id=5, parent_id=None))
        bot = types.SimpleNamespace(
            db=db, cfg=types.SimpleNamespace(CANDY_COMMAND_CHANNEL_IDS=[], CANDY_WORK_CHANNEL_IDS=[])
        )
        cog = candy.CandyCog(bot)

        await db.candy_update(G, 1, gambling_count=4)  # four flips already played
        monkeypatch.setattr(candy.random, "random", lambda: 0.99)  # force a LOSS on the fifth
        await cog.coinflip.callback(cog, ctx, 10)

        assert "lost" in sent[0].title
        assert [l[4:] for l in sent[0].description.split("\n") if l.startswith("### ")] == ["Goal complete!"]   # replies stay short; "What next?" is on /bal
        assert "feeling_lucky" in await db.candy_goals_done(G, 1)
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE - 10 + 250  # lost 10, +250 bonus

    run_with_db(body)


def test_coinflip_favours_the_player_by_four_percent_on_purpose():
    from historian_relay_bot.cogs.candy import COINFLIP_WIN_CHANCE, JACKPOT_MULT, JACKPOT_ODDS

    p, j = COINFLIP_WIN_CHANCE, 1 / JACKPOT_ODDS
    expected_gain = p * ((1 - j) * 1 + j * JACKPOT_MULT) - (1 - p)  # per candy wagered
    assert abs(expected_gain - 0.04) < 1e-9  # the mirror image of the fair 49.02%: players gain 4% of every bet on average
    assert abs(p - 0.5098) < 1e-4  # win 50.98%, lose 49.02%
    assert JACKPOT_MULT > 1 and JACKPOT_ODDS >= 10  # a jackpot is rare and actually bigger than a normal win


def test_flip_coin_matches_its_odds_empirically():
    import random

    from historian_relay_bot.cogs.candy import COINFLIP_WIN_CHANCE, JACKPOT_MULT, JACKPOT_ODDS, flip_coin

    random.seed(2024)
    n, wins, jackpots, net = 400_000, 0, 0, 0
    for _ in range(n):
        won, jackpot = flip_coin()
        assert won or not jackpot  # a jackpot is always a win
        wins += won
        jackpots += jackpot
        net += (JACKPOT_MULT if jackpot else 1) if won else -1
    assert abs(wins / n - COINFLIP_WIN_CHANCE) < 0.005
    assert abs(jackpots / wins - 1 / JACKPOT_ODDS) < 0.003  # ~1 in 50 wins
    assert abs(net / n - 0.04) < 0.012  # per-candy profit is about +4% (std error ~0.0016)


def test_jackpot_pays_triple_and_a_plain_win_pays_double_the_stake(monkeypatch):
    import types

    from historian_relay_bot.cogs import candy

    async def body(db):
        sent = []

        async def send(content=None, **kw):
            sent.append((kw["embed"], kw.get("ephemeral")))

        member = types.SimpleNamespace(
            id=1, display_name="P", display_avatar=types.SimpleNamespace(url="http://x/a.png"),
            guild_permissions=types.SimpleNamespace(manage_guild=False),
        )
        ctx = types.SimpleNamespace(guild=types.SimpleNamespace(id=G), author=member, send=send,
                                    channel=types.SimpleNamespace(id=5, parent_id=None))
        bot = types.SimpleNamespace(db=db, cfg=types.SimpleNamespace(CANDY_COMMAND_CHANNEL_IDS=[], CANDY_WORK_CHANNEL_IDS=[]))
        cog = candy.CandyCog(bot)
        await db.candy_goal_award(G, 1, "feeling_lucky", 0)  # keep goal bonuses out of the balance maths
        monkeypatch.setattr(candy, "LUCKY_BONUS_PCT", 0)  # this test is about the jackpot, not the daily bonus

        monkeypatch.setattr(candy, "flip_coin", lambda: (True, True))
        await cog.coinflip.callback(cog, ctx, 100)
        assert "JACKPOT" in sent[-1][0].title and sent[-1][1] is False  # announced publicly
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE + 300  # triple the bet

        monkeypatch.setattr(candy, "flip_coin", lambda: (True, False))
        await cog.coinflip.callback(cog, ctx, 100)
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE + 400  # plain win: +1x

        monkeypatch.setattr(candy, "flip_coin", lambda: (False, False))
        await cog.coinflip.callback(cog, ctx, 100)
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE + 300  # loss: -1x

        await cog.coinflip.callback(cog, ctx, 10**9)  # can't bet what you don't have, win or lose
        assert "You need **" in sent[-1][0].title and "more candy to bet that much" in sent[-1][0].title

    run_with_db(body)


# ---------------- daily lucky coinflip bonus ----------------

POOL, PCT, DAY = 2000, 20, 20_000


def _settle(db, amount, won, *, day=DAY, win_multiple=1, user=1):
    return db.candy_flip_settle(G, user, amount=amount, won=won, win_multiple=win_multiple, day=day,
                                pool_per_mult=POOL, bonus_pct=PCT)


def test_lucky_bonus_pays_extra_on_wins_inside_the_daily_pool():
    async def body(db):
        # win 100 inside the pool: +100 stake win, +20% of 100 lucky = +20
        assert await _settle(db, 100, True) == (20, 100)
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE + 120
        # a loss costs the plain bet (no bonus) but still uses up pool
        assert await _settle(db, 100, False) == (0, 100)
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE + 20
        # a jackpot pays 3x plus the bonus
        assert await _settle(db, 100, True, win_multiple=3) == (20, 100)
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE + 20 + 320

    run_with_db(body)


def test_lucky_bonus_stops_at_the_pool_and_splits_a_bet_across_the_edge():
    async def body(db):
        await db.candy_update(G, 1, candy=100_000)
        assert await _settle(db, 1500, True) == (300, 1500)  # 1500 of the 2000 pool used
        # a 1000 bet only has 500 pool left: bonus on those 500 only (20% = 100)
        assert await _settle(db, 1000, True) == (100, 500)
        # pool is now empty: the flip is plain and fair
        assert await _settle(db, 1000, True) == (0, 0)
        row = await db.candy_get(G, 1)
        assert row["flip_bonus_used"] == POOL and row["gambling_count"] == 3

    run_with_db(body)


def test_lucky_pool_resets_each_utc_day_and_scales_with_multiplier():
    async def body(db):
        await db.candy_update(G, 1, candy=100_000)
        assert await _settle(db, 2000, True) == (400, 2000)  # whole pool today
        assert await _settle(db, 500, True) == (0, 0)  # nothing left today
        assert await _settle(db, 500, True, day=DAY + 1) == (100, 500)  # fresh pool tomorrow
        await db.execute("UPDATE candy_users SET multiplier=5"); await db.commit()
        assert await _settle(db, 9000, True, day=DAY + 2) == (1800, 9000)  # pool is 2000 x 5 = 10,000, so all 9,000 is lucky: 20% = 1,800

    run_with_db(body)


def test_a_bet_you_cannot_afford_is_refused_and_uses_no_pool():
    async def body(db):
        assert await _settle(db, 10_000, True) is None
        row = await db.candy_get(G, 1)
        assert row["candy"] == CANDY_STARTING_BALANCE and row["flip_bonus_used"] == 0 and row["gambling_count"] == 0

    run_with_db(body)


def test_concurrent_flips_can_never_draw_more_than_one_pool_a_day():
    async def body(db):
        await db.candy_update(G, 1, candy=1_000_000)
        results = await asyncio.gather(*[_settle(db, 500, True) for _ in range(40)])  # 20,000 wagered vs a 2,000 pool
        assert sum(lucky for _, lucky in results) == POOL
        assert sum(bonus for bonus, _ in results) == POOL * PCT // 100

    run_with_db(body)


def test_lucky_bonus_is_worth_a_small_bounded_amount_per_day():
    """Guardrail: a real reason to flip daily, but far too small (and capped) to farm."""
    from historian_relay_bot.cogs.candy import (
        COINFLIP_WIN_CHANCE, DAILY_RANGE, LUCKY_BONUS_PCT, LUCKY_POOL_PER_MULT, MAX_MULTIPLIER,
    )

    daily_avg = sum(DAILY_RANGE) / 2
    for mult in (1, MAX_MULTIPLIER):
        expected_per_day = COINFLIP_WIN_CHANCE * (LUCKY_BONUS_PCT / 100) * LUCKY_POOL_PER_MULT * mult
        assert 0.05 * daily_avg * mult <= expected_per_day <= 0.25 * daily_avg * mult  # 5-25% of a /daily, at any level
    assert 0 < LUCKY_BONUS_PCT <= 25  # a bonus on top of a fair game, never a doubling


def test_a_winning_flip_shows_the_lucky_bonus(monkeypatch):
    import types

    from historian_relay_bot.cogs import candy

    async def body(db):
        sent = []

        async def send(content=None, **kw):
            sent.append(kw["embed"])

        member = types.SimpleNamespace(
            id=1, display_name="P", display_avatar=types.SimpleNamespace(url="http://x/a.png"),
            guild_permissions=types.SimpleNamespace(manage_guild=False),
        )
        ctx = types.SimpleNamespace(guild=types.SimpleNamespace(id=G), author=member, send=send,
                                    channel=types.SimpleNamespace(id=5, parent_id=None))
        cog = candy.CandyCog(types.SimpleNamespace(db=db, cfg=types.SimpleNamespace(CANDY_COMMAND_CHANNEL_IDS=[], CANDY_WORK_CHANNEL_IDS=[])))
        await db.candy_goal_award(G, 1, "feeling_lucky", 0)
        monkeypatch.setattr(candy, "flip_coin", lambda: (True, False))

        await cog.coinflip.callback(cog, ctx, 100)
        assert "You won 120 candy" in sent[-1].title and "20 lucky bonus" in sent[-1].title
        # the balance card tells the player how much of today's pool is left
        card = sent[-1].description
        assert f"**{candy.LUCKY_POOL_PER_MULT - 100:,}** left today" in card

        monkeypatch.setattr(candy, "flip_coin", lambda: (True, True))
        await cog.coinflip.callback(cog, ctx, 100)
        assert "JACKPOT" in sent[-1].title and "You won 320 candy" in sent[-1].title  # 3x + bonus

        await db.execute("UPDATE candy_users SET flip_bonus_used=?", (candy.LUCKY_POOL_PER_MULT,)); await db.commit()
        await cog.coinflip.callback(cog, ctx, 100)
        assert "lucky bonus" not in sent[-1].title and "Lucky flip used up" in sent[-1].description

    run_with_db(body)


# ---------------- coinflip leaderboard stats + boards ----------------


def test_coinflip_stats_track_net_wins_and_jackpots():
    async def body(db):
        kw = dict(day=DAY, pool_per_mult=0, bonus_pct=0)  # no lucky pool: isolate the stats
        await db.candy_flip_settle(G, 1, amount=100, won=True, win_multiple=1, **kw)  # +100
        await db.candy_flip_settle(G, 1, amount=100, won=False, win_multiple=1, **kw)  # -100
        await db.candy_flip_settle(G, 1, amount=100, won=True, win_multiple=3, **kw)  # +300 jackpot
        await db.candy_flip_settle(G, 1, amount=50, won=False, win_multiple=1, **kw)  # -50
        row = await db.candy_get(G, 1)
        assert (row["coinflip_net"], row["coinflip_wins"], row["coinflip_jackpots"], row["gambling_count"]) == (250, 2, 1, 4)
        assert row["candy"] == CANDY_STARTING_BALANCE + 250  # the stat is exactly the balance change

    run_with_db(body)


def test_leaderboard_boards_rank_by_their_own_stat_and_only_list_players():
    async def body(db):
        kw = dict(day=DAY, pool_per_mult=0, bonus_pct=0)
        await db.candy_update(G, 9, candy=500_000)  # richest, but never flipped or played RPS
        await db.candy_flip_settle(G, 1, amount=100, won=True, win_multiple=1, **kw)   # +100
        await db.candy_flip_settle(G, 2, amount=300, won=True, win_multiple=1, **kw)   # +300
        await db.candy_flip_settle(G, 3, amount=200, won=False, win_multiple=1, **kw)  # -200
        top = await db.candy_top(G, 10, "coinflip")
        assert [r["user_id"] for r in top] == ["2", "1", "3"]  # by net winnings; user 9 hasn't flipped so isn't listed
        assert [r["coinflip_net"] for r in top] == [300, 100, -200]
        assert await db.candy_rank(G, 3, "coinflip") == (3, 3)
        assert await db.candy_rank(G, 9, "coinflip") is None
        assert (await db.candy_top(G, 1, "balance"))[0]["user_id"] == "9"  # the balance board is unchanged
        assert await db.candy_top(G, 10, "rps") == []  # nobody has played yet

    run_with_db(body)


# ---------------- rock-paper-scissors escrow and settlement ----------------

FEE_PCT, PERF_PCT = 5, 10


def test_escrow_takes_candy_atomically_and_refuses_what_you_cannot_afford():
    async def body(db):
        assert await db.candy_rps_escrow(G, "m1", 1, 400, kind="player") == "ok"
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE - 400
        assert await db.candy_rps_escrow(G, "m1", 2, 5000, kind="player") == "funds"  # can't cover it: nothing taken
        assert (await db.candy_get(G, 2))["candy"] == CANDY_STARTING_BALANCE
        # ten spectators fire bets of 300 at once with 1000 candy each: nobody can overspend
        results = await asyncio.gather(*[db.candy_rps_escrow(G, "m1", 3, 300, kind="spec", backing=1) for _ in range(10)])
        assert results.count("ok") == 3 and results.count("funds") == 7
        assert (await db.candy_get(G, 3))["candy"] == CANDY_STARTING_BALANCE - 900

    run_with_db(body)


def test_spectators_cannot_back_both_sides_or_exceed_their_cap():
    async def body(db):
        assert await db.candy_rps_escrow(G, "m1", 3, 100, kind="spec", backing=1, max_total=200) == "ok"
        assert await db.candy_rps_escrow(G, "m1", 3, 100, kind="spec", backing=2, max_total=200) == "other_side"
        assert await db.candy_rps_escrow(G, "m1", 3, 150, kind="spec", backing=1, max_total=200) == "over_cap"
        assert await db.candy_rps_escrow(G, "m1", 3, 100, kind="spec", backing=1, max_total=200) == "ok"  # topping up to the cap is fine
        assert (await db.candy_get(G, 3))["candy"] == CANDY_STARTING_BALANCE - 200  # refused bets took nothing
        rows = await db.candy_rps_escrow_rows("m1")
        assert len(rows) == 1 and rows[0]["amount"] == 200  # repeat bets are merged into one row

    run_with_db(body)


def test_refund_returns_everything_and_leaves_no_stats():
    async def body(db):
        await db.candy_rps_escrow(G, "m1", 1, 400, kind="player")
        await db.candy_rps_escrow(G, "m1", 2, 400, kind="player")
        await db.candy_rps_escrow(G, "m1", 3, 250, kind="spec", backing=1)
        assert await db.candy_rps_refund("m1") == 3
        for u in (1, 2, 3):
            assert (await db.candy_get(G, u))["candy"] == CANDY_STARTING_BALANCE
        assert await db.candy_rps_escrow_rows("m1") == []
        assert await db.candy_rps_refund("m1") == 0  # idempotent
        assert (await db.candy_get(G, 1))["rps_wins"] == 0

    run_with_db(body)


def test_a_restart_refunds_every_orphaned_match():
    async def body(db):
        await db.candy_rps_escrow(G, "old1", 1, 100, kind="player")
        await db.candy_rps_escrow(G, "old2", 2, 700, kind="player")
        await db.candy_rps_escrow(G, "old2", 3, 50, kind="spec", backing=2)
        assert await db.candy_rps_refund_all() == 3
        assert [(await db.candy_get(G, u))["candy"] for u in (1, 2, 3)] == [CANDY_STARTING_BALANCE] * 3

    run_with_db(body)


def test_settle_pays_from_escrow_records_stats_and_conserves_candy():
    async def body(db):
        await db.candy_rps_escrow(G, "m1", 1, 100, kind="player")           # A
        await db.candy_rps_escrow(G, "m1", 2, 100, kind="player")           # B
        await db.candy_rps_escrow(G, "m1", 3, 200, kind="spec", backing=1)  # backs A
        await db.candy_rps_escrow(G, "m1", 4, 100, kind="spec", backing=2)  # backs B
        await db.candy_rps_escrow(G, "m1", 5, 100, kind="spec", backing=1)  # backs A
        total_before = sum([(await db.candy_get(G, u))["candy"] for u in range(1, 6)])  # everything outside escrow
        res = await db.candy_rps_settle("m1", 1, 2, fee_pct=FEE_PCT, performance_pct=PERF_PCT)  # A beats B
        assert res is not None and res.fee == 15
        bal = {u: (await db.candy_get(G, u))["candy"] for u in range(1, 6)}
        start = CANDY_STARTING_BALANCE
        assert bal[1] == start - 100 + 201 + 0   # staked 100, won 190 + 11 from the losing spectators
        assert bal[2] == start - 100             # loser lost their stake
        assert bal[3] == start - 200 + 256       # backed the winner: bet back + share
        assert bal[4] == start - 100             # backed the loser: nothing back
        assert bal[5] == start - 100 + 128
        # conservation: candy outside escrow afterwards == before + everything in escrow - the fee
        assert sum(bal.values()) == total_before + (100 + 100 + 200 + 100 + 100) - res.fee
        a, b = await db.candy_get(G, 1), await db.candy_get(G, 2)
        assert (a["rps_wins"], a["rps_losses"], a["rps_streak"], a["rps_net"]) == (1, 0, 1, 101)
        assert (b["rps_wins"], b["rps_losses"], b["rps_streak"], b["rps_net"]) == (0, 1, 0, -100)
        assert await db.candy_rps_escrow_rows("m1") == []
        # a settled match can never be paid twice
        assert await db.candy_rps_settle("m1", 1, 2, fee_pct=FEE_PCT, performance_pct=PERF_PCT) is None
        assert (await db.candy_get(G, 1))["candy"] == bal[1]

    run_with_db(body)


def test_streak_resets_on_a_loss_and_the_rps_board_ranks_by_net():
    async def body(db):
        for i, (w, l) in enumerate([(1, 2), (1, 2), (2, 1)]):
            await db.candy_rps_escrow(G, f"m{i}", w, 100, kind="player")
            await db.candy_rps_escrow(G, f"m{i}", l, 100, kind="player")
            await db.candy_rps_settle(f"m{i}", w, l, fee_pct=FEE_PCT, performance_pct=PERF_PCT)
        one, two = await db.candy_get(G, 1), await db.candy_get(G, 2)
        assert (one["rps_wins"], one["rps_losses"], one["rps_streak"]) == (2, 1, 0)  # lost the third: streak reset
        assert (two["rps_wins"], two["rps_losses"], two["rps_streak"]) == (1, 2, 1)
        top = await db.candy_top(G, 10, "rps")
        assert [r["user_id"] for r in top] == ["1", "2"]  # +90 +90 -100 = +80 vs -100 -100 +90 = -110
        assert [r["rps_net"] for r in top] == [80, -110]

    run_with_db(body)


def test_leaderboard_command_renders_each_board(monkeypatch):
    import types

    from historian_relay_bot.cogs import candy

    async def body(db):
        sent = []

        async def send(content=None, **kw):
            sent.append((content, kw.get("embed"), kw.get("ephemeral")))

        member = types.SimpleNamespace(id=7, display_name="Me", display_avatar=types.SimpleNamespace(url="http://x"),
                                       guild_permissions=types.SimpleNamespace(manage_guild=False))
        ctx = types.SimpleNamespace(guild=types.SimpleNamespace(id=G), author=member, send=send,
                                    channel=types.SimpleNamespace(id=5, parent_id=None))
        cog = candy.CandyCog(types.SimpleNamespace(db=db, cfg=types.SimpleNamespace(CANDY_COMMAND_CHANNEL_IDS=[], CANDY_WORK_CHANNEL_IDS=[])))

        for board in ("candy", "coinflip", "rps"):  # empty boards say so, privately
            await cog.leaderboard.callback(cog, ctx, board)
            assert sent[-1][0] and sent[-1][2] is True
        kw = dict(day=DAY, pool_per_mult=0, bonus_pct=0)
        await db.candy_flip_settle(G, 1, amount=100, won=True, win_multiple=3, **kw)   # +300, a jackpot
        await db.candy_flip_settle(G, 1, amount=100, won=False, win_multiple=1, **kw)  # -100
        await cog.leaderboard.callback(cog, ctx, "coinflip")
        embed = sent[-1][1]
        assert embed.title == "Coinflip Winnings"
        assert "<@1> — **+200**\n↳ *1/2 won (50%) · jackpots ×1*" in embed.description
        for u in (1, 2):  # u1 beats u2 twice
            await db.candy_rps_escrow(G, "m", u, 100, kind="player")
        await db.candy_rps_settle("m", 1, 2, fee_pct=5, performance_pct=10)
        await cog.leaderboard.callback(cog, ctx, "rps")
        assert "<@1> — **+90**\n↳ *1W-0L (100%)*" in sent[-1][1].description and "<@2> — **-100**\n↳ *0W-1L (0%)*" in sent[-1][1].description

    run_with_db(body)


def test_unbet_returns_a_late_bet_and_leaves_earlier_ones():
    async def body(db):
        await db.candy_rps_escrow(G, "m", 3, 100, kind="spec", backing=1)
        await db.candy_rps_escrow(G, "m", 3, 50, kind="spec", backing=1)  # merged: 150 in escrow
        await db.candy_rps_unbet("m", 3, 50)  # undo only the late 50
        assert (await db.candy_get(G, 3))["candy"] == CANDY_STARTING_BALANCE - 100
        assert (await db.candy_rps_escrow_rows("m"))[0]["amount"] == 100
        await db.candy_rps_unbet("m", 3, 100)  # undo the rest: the row disappears
        assert await db.candy_rps_escrow_rows("m") == [] and (await db.candy_get(G, 3))["candy"] == CANDY_STARTING_BALANCE
        await db.candy_rps_unbet("m", 3, 100)  # nothing there: harmless

    run_with_db(body)


def test_settle_keeps_an_audit_trail_and_counts_repeat_pairings():
    async def body(db):
        now = int(__import__("time").time())

        async def play(match_id, w, l):
            await db.candy_rps_escrow(G, match_id, w, 50, kind="player")
            await db.candy_rps_escrow(G, match_id, l, 50, kind="player")
            await db.candy_rps_escrow(G, match_id, 9, 30, kind="spec", backing=w)
            return await db.candy_rps_settle(match_id, w, l, fee_pct=FEE_PCT, performance_pct=PERF_PCT)

        await play("m1", 1, 2)
        await play("m2", 2, 1)  # the pair meets again with roles swapped: still the same pair
        await play("m3", 1, 3)  # a different opponent
        assert await db.candy_rps_pair_count(G, 1, 2, now - 60) == 2
        assert await db.candy_rps_pair_count(G, 2, 1, now - 60) == 2  # order doesn't matter
        assert await db.candy_rps_pair_count(G, 1, 3, now - 60) == 1
        assert await db.candy_rps_pair_count(G, 1, 2, now + 60) == 0  # outside the window
        assert await db.candy_rps_pair_count(2, 1, 2, now - 60) == 0   # other guilds don't count
        row = await db.fetchone("SELECT * FROM candy_rps_matches WHERE match_id='m1'")
        assert (row["winner_id"], row["loser_id"], row["stake"], row["spectator_total"], row["outcome"]) == ("1", "2", 50, 30, "win")
        # refunded/cancelled matches never reach the audit table (nothing was decided)
        await db.candy_rps_escrow(G, "m4", 1, 50, kind="player")
        await db.candy_rps_refund("m4")
        assert (await db.fetchone("SELECT COUNT(*) FROM candy_rps_matches"))[0] == 3

    run_with_db(body)
