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
        assert await db.candy_buy_workers(G, 1, number=5, unit_cost=100, max_workers=100)
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE - 500
        assert not await db.candy_buy_workers(G, 1, number=96, unit_cost=100, max_workers=100)  # cap
        await db.candy_upgrade(G, 1, base_cost=0, step_cost=0, max_multiplier=10)  # multiplier -> 2
        assert await db.candy_pay_workers() == 1
        assert (await db.candy_get(G, 1))["candy"] == CANDY_STARTING_BALANCE - 500 + 5 * 2

    run_with_db(body)


def test_shield_stacks_and_charges_per_worker():
    async def body(db):
        await db.candy_buy_workers(G, 1, number=1, unit_cost=100, max_workers=100)  # 900 left
        # (1 worker + 1) * 5 candy * 2h = 20
        assert await db.candy_buy_shield(G, 1, hours=2, now=10_000, cost_per_worker_hour=5)
        row = await db.candy_get(G, 1)
        assert row["candy"] == 880 and row["shield_until"] == 10_000 + 7200
        # buying again while active extends it rather than overwriting
        assert await db.candy_buy_shield(G, 1, hours=1, now=10_500, cost_per_worker_hour=5)
        assert (await db.candy_get(G, 1))["shield_until"] == 10_000 + 7200 + 3600
        assert not await db.candy_buy_shield(G, 1, hours=10_000, now=10_500, cost_per_worker_hour=5)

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
