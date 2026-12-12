"""Player-guidance features: the 'What next?' line, the one-time welcome, the tidier card and 'you need N more' errors."""
import asyncio
import tempfile
import types
from pathlib import Path

from historian_relay_bot.cogs import candy
from historian_relay_bot.db import CANDY_STARTING_BALANCE as START
from historian_relay_bot.db import Database
from historian_relay_bot.utils.candy_text import need_more

SCHEMA = str(Path(__file__).resolve().parent.parent / "schema.sql")
G = 1
NOW = 1_800_000_000


def member(uid, manager=False):
    return types.SimpleNamespace(
        id=uid, display_name=f"P{uid}", bot=False, display_avatar=types.SimpleNamespace(url="http://x/a.png"),
        guild_permissions=types.SimpleNamespace(manage_guild=manager), roles=[],
    )


def build(db, uid=1):
    sent = []

    async def send(*args, **kw):
        sent.append((kw.get("embed"), kw.get("ephemeral", False), args[0] if args else None))

    ctx = types.SimpleNamespace(
        guild=types.SimpleNamespace(id=G, get_role=lambda rid: None), author=member(uid), send=send,
        channel=types.SimpleNamespace(id=5, parent_id=None),
    )
    cfg = types.SimpleNamespace(CANDY_COMMAND_CHANNEL_IDS=[], CANDY_WORK_CHANNEL_IDS=[])
    return candy.CandyCog(types.SimpleNamespace(db=db, cfg=cfg)), ctx, sent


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


def sections(embed):
    """The `### Heading` sections of an embed's description, as {heading: body}, in order."""
    found, current = {}, None
    for line in (embed.description or "").split("\n"):
        if line.startswith("### "):
            current = line[4:]
            found[current] = []
        elif current is not None:
            found[current].append(line)
    return {k: "\n".join(v).strip() for k, v in found.items()}


def names(embed):
    return list(sections(embed))


def field(embed, name):
    return sections(embed)[name]


# ---------------------------------------------------------------- wording


def test_need_more_says_exactly_how_much_is_missing():
    assert need_more(2660, 3000, "to upgrade") == "You need **340** more candy to upgrade (3,000 needed, you have 2,660)."
    assert need_more(0, 25, "for 1 ticket(s)") == "You need **25** more candy for 1 ticket(s) (25 needed, you have 0)."
    # if funds changed in the meantime and the player could now afford it, never print "0 more" or a negative
    assert "**1** more" in need_more(500, 400, "to x")


# ---------------------------------------------------------------- the card and "What next?"


def test_a_brand_new_players_first_card_welcomes_them_and_shows_what_is_ready_and_the_first_goal():
    async def body(db):
        cog, ctx, sent = build(db)
        await cog.work.callback(cog, ctx)
        embed = sent[0][0]
        assert names(embed) == ["Welcome to the candy event!", "Goal complete!"]   # First Shift just done; no "What next?" on a reply
        welcome = field(embed, "Welcome to the candy event!")
        assert "1,000" in welcome and "/work" in welcome and "/candy goals" in welcome
        await cog.candy.callback(cog, ctx, None)                   # the balance card is where "What next?" lives
        nxt = field(sent[1][0], "What next?")
        assert "**Ready now:** `/daily`" in nxt                    # work was just used...
        assert "`/work` <t:" in nxt and ":R>" in nxt                  # ...so it shows when it's ready again
        assert "**Goal:** Daily Grind: Claim your `/daily` (0/1) for **+100**" in nxt   # First Shift was just earned

    scenario(body)


def test_the_welcome_is_shown_once_and_a_failed_command_does_not_use_it_up():
    async def body(db):
        cog, ctx, sent = build(db)
        await cog.upgrade.callback(cog, ctx)                               # can't afford it: a red reply
        assert sent[0][1] is True and "Welcome" not in " ".join(names(sent[0][0]))
        await cog.daily.callback(cog, ctx)                                 # first successful reply: welcome
        assert "Welcome to the candy event!" in names(sent[1][0])
        await cog.work.callback(cog, ctx)
        assert "Welcome to the candy event!" not in names(sent[2][0])   # never again
        fresh, ctx2, sent2 = build(db, uid=1)                              # even after a bot restart (new cog, same db)
        await fresh.pay.callback(fresh, ctx2, member(9), 5)
        assert "Welcome to the candy event!" not in names(sent2[0][0])

    scenario(body)


def test_reading_help_counts_as_the_welcome_and_existing_players_are_never_welcomed():
    async def body(db):
        cog, ctx, sent = build(db)
        await cog.help_cmd.callback(cog, ctx)
        assert "New here? Start with these three" in sent[0][0].description
        await cog.work.callback(cog, ctx)
        assert "Welcome to the candy event!" not in names(sent[1][0])

    scenario(body)

    async def migrated():
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(str(Path(tmp) / "t.db"))
            await db.connect()
            await db.init_schema(SCHEMA)
            await db.candy_get(G, 1)                                       # an account from before the update
            await db._conn.execute("ALTER TABLE candy_users DROP COLUMN welcomed")
            await db._conn.commit()
            await db.init_schema(SCHEMA)                                   # the deploy adds the column
            assert await db.candy_mark_welcomed(G, 1) is False             # the veteran is not welcomed
            assert await db.candy_mark_welcomed(G, 2) is True              # a newcomer is, exactly once
            assert await db.candy_mark_welcomed(G, 2) is False
            await db.close()

    asyncio.run(migrated())


def test_the_new_card_layout_is_compact_and_puts_income_first():
    async def body(db):
        cog, ctx, sent = build(db)
        await db.candy_get(G, 1)
        await db.execute("UPDATE candy_users SET worker_count=4, multiplier=2, gifts_claimed=3, stolen_from=1, "
                         "stealing_attempts=2 WHERE user_id='1'")
        await db.commit()
        await cog.pay.callback(cog, ctx, member(9), 1)
        # an everyday reply (here /pay): three short lines, the avatar as a thumbnail, no footer
        embed = sent[0][0]
        lines = embed.description.split("\n\n")[0].split("\n")   # the stat block, ahead of the ### sections
        # 1 paid away, plus the goal bonuses this reply settles first: Hired Help (+100) and Climbing the Ladder (+500)
        assert lines[0] == f"**{START - 1 + 100 + 500:,}** candy"
        assert lines[1] == f"**{4 * 2 * candy.WORKER_YIELD:,}**/hour · 4 worker(s) · **2x**"
        assert lines[2].startswith("Streak **0**") and "No shield" in lines[2] and len(lines) == 3
        assert embed.thumbnail.url == "http://x/a.png" and embed.footer.text is None
        assert "What to buy" not in names(embed)

        # /balance is the detailed card: adds the lucky-flip line, the trivia footer and the buy hint
        await cog.candy.callback(cog, ctx, None)
        full = sent[1][0]
        assert full.description.split("\n")[3].startswith("Lucky flip:")
        assert full.footer.text == "3 gifts claimed · 2 steal attempts · robbed 1×"
        assert "What to buy" in names(full)

        cog2, ctx2, sent2 = build(db, uid=2)
        await cog2.pay.callback(cog2, ctx2, member(9), 1)
        assert "No workers yet · **1x** multiplier" in sent2[0][0].description

    scenario(body)


def test_looking_at_your_own_balance_shows_what_next_but_someone_elses_does_not():
    async def body(db):
        cog, ctx, sent = build(db)
        await db.candy_get(G, 1)
        await db.candy_get(G, 2)
        await cog.candy.callback(cog, ctx, None)
        assert "What next?" in names(sent[0][0])
        await cog.candy.callback(cog, ctx, member(2))                      # someone else's card: just their stats
        assert names(sent[1][0]) == []

    scenario(body)


def test_next_step_picks_what_is_ready_what_is_waiting_and_the_first_unfinished_goal():
    row = {"last_work_ts": NOW - 100, "last_daily_ts": None, "work_count": 3, "best_streak": 0, "worker_count": 0,
           "candy": 500, "gambling_count": 0, "steals_won": 0, "multiplier": 1, "daily_streak": 0}
    text = candy.CandyCog._next_step(row, {"first_shift"}, NOW)
    lines = text.split("\n")
    assert lines[0] == "**Ready now:** `/daily`"
    assert lines[1] == f"Waiting: `/work` <t:{NOW - 100 + candy.WORK_COOLDOWN_S}:R>"
    assert lines[2].startswith("**Goal:** Daily Grind")

    both_ready = dict(row, last_work_ts=None)
    assert candy.CandyCog._next_step(both_ready, set(), NOW).split("\n")[0] == "**Ready now:** `/work` · `/daily`"

    neither = dict(row, last_daily_ts=NOW - 10)
    first = candy.CandyCog._next_step(neither, set(), NOW).split("\n")[0]
    assert first.startswith("Waiting: `/work` <t:") and "`/daily` <t:" in first and "Ready now" not in first

    # goals are suggested in order, skipping the finished ones, and progress is capped at the target
    row2 = dict(row, worker_count=30, candy=7000, multiplier=1)
    done = {"first_shift", "daily_grind", "hired_help", "nest_egg"}
    goal_line = candy.CandyCog._next_step(row2, done, NOW).split("\n")[-1]
    assert "Feeling Lucky" in goal_line and "(0/5)" in goal_line

    everything = {g.id for g in candy.GOALS}
    last = candy.CandyCog._next_step(row, everything, NOW).split("\n")[-1]
    assert last.startswith("Every goal is done!") and "/bj" in last


# ---------------------------------------------------------------- "you need N more"


def test_every_insufficient_funds_message_says_how_much_more_is_needed():
    async def body(db):
        cog, ctx, sent = build(db)
        await db.candy_shop_add(G, name="Lucky Charm", description="A charm", price=300, role_id=None, stock=None)

        async def check(call, expected):
            await db.candy_update(G, 1, candy=50 - (await db.candy_get(G, 1))["candy"])   # exactly 50 candy
            await call
            embed, ephemeral, _ = sent[-1]
            assert embed.title == expected, embed.title
            assert ephemeral is True

        await check(cog.buy_worker.callback(cog, ctx, 1), "You need **50** more candy to hire 1 worker(s) (100 needed, you have 50).")
        await check(cog.upgrade.callback(cog, ctx), "You need **2,950** more candy to upgrade (3,000 needed, you have 50).")
        await check(cog.coinflip.callback(cog, ctx, 500), "You need **450** more candy to bet that much (500 needed, you have 50).")
        await check(cog.ticket.callback(cog, ctx, 10), "You need **200** more candy for 10 ticket(s) (250 needed, you have 50).")
        await check(cog.shield.callback(cog, ctx, 20), "You need **1,950** more candy for 20 hour(s) of shield (2,000 needed, you have 50).")
        await check(cog.pardon.callback(cog, ctx), "You need **950** more candy to clear your stealing attempts (1,000 needed, you have 50).")
        await check(cog.pay.callback(cog, ctx, member(2), 80), "You need **30** more candy to pay P2 that much (80 needed, you have 50).")
        await check(cog.buy.callback(cog, ctx, item="Lucky Charm"), "You need **250** more candy to buy Lucky Charm (300 needed, you have 50).")

    scenario(body)


# ---------------------------------------------------------------- "What to buy"


def test_buy_hint_gives_real_payback_numbers_and_marks_what_is_affordable():
    row = {"candy": 100, "worker_count": 0, "multiplier": 1}
    lines = candy.CandyCog._buy_hint(row).split("\n")
    # first worker: 100 candy, 50/hour => 2 hours
    assert lines[0] == "✅ **Next worker:** 100 candy → +50/hour (pays back in ~2h)"
    assert lines[1] == "**Upgrade to 2x:** 3,000 candy → +90 per `work`"     # no workers yet, so nothing per hour
    assert len(lines) == 2

    row = {"candy": 40, "worker_count": 4, "multiplier": 2}
    lines = candy.CandyCog._buy_hint(row).split("\n")
    assert lines[0] == "**Next worker:** 201 candy → +100/hour (pays back in ~2h)"   # 100 + 4*25 + 16/10 = 201; 50 x 2 per hour
    assert lines[1] == "**Upgrade to 3x:** 4,000 candy → +90 per `work`, +200/hour from your workers"
    assert len(lines) == 2                                                       # no extra "keep working" line any more

    rich = candy.CandyCog._buy_hint({"candy": 10**6, "worker_count": 10, "multiplier": 1})
    assert "✅ **Upgrade to 2x:**" in rich


def test_buy_hint_switches_to_days_for_slow_payback_and_disappears_when_everything_is_maxed():
    slow = candy.CandyCog._buy_hint({"candy": 0, "worker_count": 200, "multiplier": 1})
    assert "~" in slow and "days" in slow
    maxed = {"candy": 5, "worker_count": candy.MAX_WORKERS, "multiplier": candy.MAX_MULTIPLIER}
    assert candy.CandyCog._buy_hint(maxed) == ""
    only_upgrade = candy.CandyCog._buy_hint({"candy": 5, "worker_count": candy.MAX_WORKERS, "multiplier": 3})
    assert only_upgrade.startswith("**Upgrade to 4x:**") and "Next worker" not in only_upgrade


def test_the_hint_is_shown_on_your_own_card_only():
    async def body(db):
        cog, ctx, sent = build(db)
        await db.candy_get(G, 1)
        await db.candy_get(G, 2)
        await cog.candy.callback(cog, ctx, None)
        assert "What to buy" in names(sent[0][0]) and "Next worker" in field(sent[0][0], "What to buy")
        await cog.candy.callback(cog, ctx, member(2))
        assert names(sent[1][0]) == []

    scenario(body)


# ---------------------------------------------------------------- streak warning


def test_a_streak_about_to_lapse_gets_its_own_warning_and_only_then():
    day = 24 * 3600
    base = {"last_work_ts": NOW, "daily_streak": 5, "work_count": 3, "best_streak": 5, "worker_count": 0, "candy": 500,
            "gambling_count": 0, "steals_won": 0, "multiplier": 1}
    # daily is ready (claimed 21h ago); the 48h window ends in 27h, so no warning yet
    calm = candy.CandyCog._next_step(dict(base, last_daily_ts=NOW - 21 * 3600), set(), NOW)
    assert "streak" not in calm
    # claimed 40h ago: 8h left to keep the 5-day streak
    last = NOW - 40 * 3600
    warned = candy.CandyCog._next_step(dict(base, last_daily_ts=last), set(), NOW)
    assert f"**Claim `/daily` or lose your 5-day streak** <t:{last + 2 * day}:R>" in warned
    # a one-day streak isn't worth nagging about, and an already-lapsed one is gone
    assert "streak" not in candy.CandyCog._next_step(dict(base, daily_streak=1, last_daily_ts=last), set(), NOW)
    assert "streak" not in candy.CandyCog._next_step(dict(base, last_daily_ts=NOW - 50 * 3600), set(), NOW)
    # daily still on cooldown: nothing to claim yet, so nothing to warn about
    assert "streak" not in candy.CandyCog._next_step(dict(base, last_daily_ts=NOW - 3600), set(), NOW)
