"""/grantmany: one command pays a whole list, only after the manager confirms, and never pays a half-wrong list."""
import types

import discord

from historian_relay_bot.cogs import candy_batch
from historian_relay_bot.db import CANDY_STARTING_BALANCE as START
from tests.test_candy_golden import balance
from tests.test_candy_qol import G, member, scenario
from tests.test_candy_secret import Click

A, B, BOT_ID, GONE = 111111111111111111, 222222222222222222, 333333333333333333, 444444444444444444


def setup(db, manager=True):
    sent = []
    people = {A: member(A), B: member(B), BOT_ID: member(BOT_ID)}
    people[BOT_ID].bot = True

    async def send(content=None, **kw):
        sent.append((content, kw))

    async def fetch_member(uid):
        raise discord.NotFound(types.SimpleNamespace(status=404, reason="Not Found"), "Unknown Member")

    guild = types.SimpleNamespace(id=G, get_member=people.get, fetch_member=fetch_member)
    ctx = types.SimpleNamespace(guild=guild, author=member(1, manager=manager), send=send)
    bot = types.SimpleNamespace(db=db)
    cog = candy_batch.CandyBatch(bot)

    async def run(amount, members):
        await cog.grantmany.callback(cog, ctx, amount, members=members)

    return run, sent


def test_parse_takes_mentions_and_ids_and_reports_the_rest():
    ids, junk = candy_batch.parse_members(f"<@{A}><@!{B}>, {A} @someone 100000000")
    assert ids == [A, B, A] and junk == ["@someone", "100000000"]


def test_nothing_is_paid_until_confirmed_and_then_each_member_once():
    async def body(db):
        run, sent = setup(db)
        await run(100_000_000, f"<@{A}> {B} {A}")
        view = sent[0][1]["view"]
        assert await balance(db, A) == START and await balance(db, B) == START
        assert "200,000,000" in [f.value for f in sent[0][1]["embed"].fields]

        stranger, boss = Click(2), Click(1)
        await view.confirm.callback(stranger)
        assert stranger.sent and await balance(db, A) == START

        await view.confirm.callback(boss)
        await view.confirm.callback(Click(1))  # a second press
        assert await balance(db, A) == START + 100_000_000
        assert await balance(db, B) == START + 100_000_000
        assert boss.edited[0]["view"] is None

    scenario(body)


def test_cancel_pays_nobody():
    async def body(db):
        run, sent = setup(db)
        await run(500, f"{A} {B}")
        view = sent[0][1]["view"]
        await view.cancel.callback(Click(1))
        await view.confirm.callback(Click(1))
        assert await balance(db, A) == START and await balance(db, B) == START

    scenario(body)


def test_a_bad_entry_stops_the_whole_batch():
    async def body(db):
        run, sent = setup(db)
        for bad in ("@someone", str(GONE), str(BOT_ID)):
            await run(500, f"{A} {bad}")
            content, kw = sent[-1]
            assert content.startswith("Nobody got any candy") and "view" not in kw and kw["ephemeral"]
        assert await balance(db, A) == START

    scenario(body)


def test_members_without_manage_server_are_refused():
    async def body(db):
        run, sent = setup(db, manager=False)
        await run(500, str(A))
        assert "Only server managers" in sent[0][0] and await balance(db, A) == START

    scenario(body)
