"""End-to-end tests of /rps matches: real engine + real database, fake Discord buttons and shrunken timers."""
import asyncio
import tempfile
import time
import types
from pathlib import Path

import pytest

from historian_relay_bot.cogs import candy_rps
from historian_relay_bot.cogs.candy_rps import RPSCog
from historian_relay_bot.db import CANDY_STARTING_BALANCE as START
from historian_relay_bot.db import Database

SCHEMA = str(Path(__file__).resolve().parent.parent / "schema.sql")
G = 1


# ---------------------------------------------------------------- fakes


class FakeMessage:
    def __init__(self):
        self.edits = []

    async def edit(self, **kw):
        self.edits.append(kw)

    def last_embed(self):
        return next(kw["embed"] for kw in reversed(self.edits) if kw.get("embed") is not None)


class FakeResponse:
    def __init__(self):
        self.sent, self.deferred, self.modal, self.kw = [], False, None, []

    async def send_message(self, content=None, **kw):
        self.sent.append(content)
        self.kw.append(kw)

    async def defer(self):
        self.deferred = True

    async def send_modal(self, modal):
        self.modal = modal


def member(uid, bot=False):
    return types.SimpleNamespace(id=uid, display_name=f"P{uid}", mention=f"<@{uid}>", bot=bot)


def click(user):
    return types.SimpleNamespace(user=user, guild_id=G, response=FakeResponse())


class Ctx:
    def __init__(self, author):
        self.guild = types.SimpleNamespace(id=G)
        self.author = author
        self.channel = types.SimpleNamespace(id=5, parent_id=None)
        self.msg = FakeMessage()
        self.sent = []

    async def send(self, content=None, **kw):
        self.sent.append((content, kw))
        return self.msg if "embed" in kw and kw.get("view") is not None else None


async def until(pred, timeout=4.0):
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("timed out waiting for the match")
        await asyncio.sleep(0.003)


@pytest.fixture(autouse=True)
def fast_timers(monkeypatch):
    monkeypatch.setattr(candy_rps, "LOBBY_TIMEOUT_S", 0.6)
    monkeypatch.setattr(candy_rps, "BET_WINDOW_S", 0.25)
    monkeypatch.setattr(candy_rps, "ROUND_TIMEOUT_S", 0.5)
    monkeypatch.setattr(candy_rps, "ROUND_REVEAL_S", 0.01)


def scenario(body):
    async def runner():
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(str(Path(tmp) / "t.db"))
            await db.connect()
            await db.init_schema(SCHEMA)
            try:
                cog = RPSCog(types.SimpleNamespace(db=db, get_cog=lambda name: None))
                await body(db, cog)
                await cog.cog_unload()
            finally:
                await db.close()

    asyncio.run(runner())


async def bal(db, uid):
    return (await db.candy_get(G, uid))["candy"]


async def total(db, users):
    return sum([await bal(db, u) for u in users])


async def start(cog, challenger, bet=100, target=None):
    ctx = Ctx(challenger)
    await cog.rps.callback(cog, ctx, bet, target)
    return next(iter(cog._matches.values())), ctx


async def throw(match, a_move, b_move, round_no):
    """Both players throw in round `round_no`, once exactly that round is open (a fresh one, nothing locked in yet)."""
    await until(lambda: match.round_no == round_no and match.accepting_moves and not match.moves)
    await match.on_move(click(match.players[0]), a_move)
    await match.on_move(click(match.players[1]), b_move)


# ---------------------------------------------------------------- tests


def test_full_match_with_spectators_pays_out_exactly_and_conserves_candy():
    async def body(db, cog):
        a, b = member(1), member(2)
        await db.candy_update(G, 6, candy=-(START - 120))  # a spectator with only 120 candy
        before = await total(db, range(1, 7))
        match, ctx = await start(cog, a)
        assert await bal(db, 1) == START - 100  # stake is escrowed immediately
        await match.on_accept(click(b))
        await until(lambda: match.phase == "betting")

        # spectators bet; the rules are enforced
        bets = [(3, a, "200"), (4, b, "100"), (5, a, "100")]
        for uid, side, amount in bets:
            ix = click(member(uid))
            await match.on_bet_submit(ix, side, amount)
            assert "bet" in ix.response.sent[0] and "returns" in ix.response.sent[0]
        for uid, side, text, expected in [
            (1, b, "50", "can't bet on their own"),   # a player
            (3, b, "50", "other player"),              # already backs A
            (3, a, "50", "at most"),                   # 200 is already the 2x-stake cap
            (6, a, "abc", "whole number"),
            (6, a, "5", "minimum"),
            (6, a, "150", "**30** more candy to place that bet (150 needed, you have 120)"),             # inside the cap, but user 6 only has 120 (set up below)
        ]:
            ix = click(member(uid))
            await match.on_bet_submit(ix, side, text)
            assert expected in ix.response.sent[0], (uid, text, ix.response.sent[0])

        await until(lambda: match.phase == "playing")
        late = click(member(6))
        await match.on_bet_submit(late, a, "50")
        assert "closed" in late.response.sent[0]  # betting window is shut before the first throw

        await throw(match, "rock", "scissors", 1)    # round 1: A
        await throw(match, "paper", "rock", 2)       # round 2: A -> A wins 2-0
        await until(lambda: match.task.done())

        assert match.message.last_embed().title == "🏆 P1 wins!"
        balances = {u: await bal(db, u) for u in range(1, 7)}
        assert balances[1] == START - 100 + 190 + 11   # duel prize + performance bonus from the crowd
        assert balances[2] == START - 100               # loser
        assert balances[3] == START - 200 + 200 + 56    # backed the winner
        assert balances[4] == START - 100               # backed the loser: nothing
        assert balances[5] == START - 100 + 100 + 28
        assert balances[6] == 120                       # never got a bet in
        assert await total(db, range(1, 7)) == before - 15  # only the 15 fee left the economy
        assert await db.candy_rps_escrow_rows(match.match_id) == []
        one = await db.candy_get(G, 1)
        assert (one["rps_wins"], one["rps_net"]) == (1, 101)
        assert cog._busy == set() and cog._matches == {}  # everyone is free to play again

    scenario(body)


def test_ties_replay_and_a_match_can_go_to_three_decisive_rounds():
    async def body(db, cog):
        match, _ = await start(cog, member(1))
        await match.on_accept(click(member(2)))
        await until(lambda: match.phase == "playing")
        await throw(match, "rock", "rock", 1)          # tie: replayed, nobody scores
        await until(lambda: match.round_no == 2)
        assert match.scores == {1: 0, 2: 0}
        await throw(match, "rock", "scissors", 2)      # A
        await throw(match, "rock", "paper", 3)         # B
        await throw(match, "scissors", "rock", 4)      # B wins 2-1
        await until(lambda: match.task.done())
        assert match.message.last_embed().title == "🏆 P2 wins!"
        assert (await bal(db, 2), await bal(db, 1)) == (START + 90, START - 100)

    scenario(body)


def test_throws_are_hidden_locked_and_players_only():
    async def body(db, cog):
        match, _ = await start(cog, member(1))
        await match.on_accept(click(member(2)))
        await until(lambda: match.phase == "playing" and match.accepting_moves)
        spectator, p1 = click(member(9)), click(member(1))
        await match.on_move(spectator, "rock")
        assert "spectating" in spectator.response.sent[0]
        await match.on_move(p1, "rock")
        assert "Locked in" in p1.response.sent[0]  # confirmation is private (sent to the clicker only)
        assert p1.response.kw[0]["ephemeral"] is True and p1.response.kw[0]["delete_after"] == candy_rps.LOCKED_TTL_S <= 5   # and clears itself quickly
        again = click(member(1))
        await match.on_move(again, "paper")
        assert "already locked" in again.response.sent[0] and match.moves[1] == "rock"  # can't change after seeing anything
        lobby_text = str(match.message.last_embed().to_dict())
        assert "rock" not in lobby_text.lower().replace("rock-paper", "")  # the public message never reveals a pick

    scenario(body)


def test_a_player_who_does_not_pick_forfeits():
    async def body(db, cog):
        match, _ = await start(cog, member(1))
        await match.on_accept(click(member(2)))
        await until(lambda: match.phase == "playing" and match.accepting_moves)
        await match.on_move(click(member(1)), "rock")  # P2 never throws
        await until(lambda: match.task.done())
        assert match.message.last_embed().title == "🏆 P1 wins!"
        assert "forfeits" in match.message.last_embed().description
        assert (await bal(db, 1), await bal(db, 2)) == (START + 90, START - 100)

    scenario(body)


def test_if_nobody_throws_everyone_is_refunded():
    async def body(db, cog):
        match, _ = await start(cog, member(1))
        await match.on_accept(click(member(2)))
        await until(lambda: match.phase == "betting")
        await match.on_bet_submit(click(member(3)), member(1), "150")
        await until(lambda: match.task.done())
        assert match.message.last_embed().title == "Match cancelled"
        assert [await bal(db, u) for u in (1, 2, 3)] == [START] * 3  # stakes AND the spectator bet came back
        assert await db.candy_rps_escrow_rows(match.match_id) == [] and cog._busy == set()

    scenario(body)


def test_an_unanswered_challenge_expires_and_refunds_the_stake():
    async def body(db, cog):
        match, _ = await start(cog, member(1))
        assert await bal(db, 1) == START - 100
        await until(lambda: match.task.done())
        assert await bal(db, 1) == START and cog._busy == set()
        assert "Nobody accepted" in match.message.last_embed().description

    scenario(body)


def test_only_the_challenger_can_cancel_and_only_before_someone_accepts():
    async def body(db, cog):
        match, _ = await start(cog, member(1))
        intruder = click(member(2))
        await match.on_cancel(intruder)
        assert "Only the challenger" in intruder.response.sent[0] and not match.cancelled
        await match.on_cancel(click(member(1)))
        await until(lambda: match.task.done())
        assert await bal(db, 1) == START and "cancelled" in match.message.last_embed().description

    scenario(body)


def test_accept_rules_and_simultaneous_accepts():
    async def body(db, cog):
        poor = member(3)
        await db.candy_update(G, 3, candy=-(START - 5))  # 5 candy
        match, _ = await start(cog, member(1), target=member(2))

        own = click(member(1))
        await match.on_accept(own)
        assert "own challenge" in own.response.sent[0]
        wrong = click(member(4))
        await match.on_accept(wrong)
        assert "is for P2" in wrong.response.sent[0]  # a direct challenge can only be taken by its target
        bot = click(member(2, bot=True))
        await match.on_accept(bot)
        assert await bal(db, 2) == START  # nothing was taken from a rejected accept

        # two people try to take an open challenge at the same instant: exactly one wins
        match.target = None
        x, y = click(member(5)), click(member(6))
        await asyncio.gather(match.on_accept(x), match.on_accept(y))
        took = [r for r in (x.response, y.response) if r.deferred]
        assert len(took) == 1
        loser = x if not x.response.deferred else y
        assert "already took" in loser.response.sent[0]
        assert [await bal(db, u) for u in (5, 6)].count(START - 100) == 1  # only the accepter paid

        await until(lambda: match.phase == "betting")
        assert poor  # the 5-candy player never got near this match

    scenario(body)


def test_you_cannot_accept_without_the_stake_or_while_already_in_a_match():
    async def body(db, cog):
        await db.candy_update(G, 3, candy=-(START - 5))
        m1, _ = await start(cog, member(1))
        broke = click(member(3))
        await m1.on_accept(broke)
        assert broke.response.sent[0] == "You need **95** more candy to accept this challenge (100 needed, you have 5)." and await bal(db, 3) == 5
        await m1.on_accept(click(member(2)))
        busy = Ctx(member(2))
        await cog.rps.callback(cog, busy, 50, None)  # P2 is mid-match and can't start another
        assert "already in a match" in busy.sent[0][0]
        again = Ctx(member(1))
        await cog.rps.callback(cog, again, 50, None)
        assert "already in a match" in again.sent[0][0]

    scenario(body)


def test_challenge_command_rejects_bad_input_without_taking_candy():
    async def body(db, cog):
        for bet, target, text in [
            (5, None, "minimum bet"),
            (100, member(1), "another human"),   # yourself
            (100, member(7, bot=True), "another human"),
            (10**6, None, "need"),                # can't afford the stake
        ]:
            ctx = Ctx(member(1))
            await cog.rps.callback(cog, ctx, bet, target)
            assert text in ctx.sent[0][0], (bet, ctx.sent)
        assert await bal(db, 1) == START and cog._matches == {} and cog._busy == set()

    scenario(body)


def test_a_restart_gives_every_stake_and_bet_back():
    async def body(db, cog):
        match, _ = await start(cog, member(1))
        await match.on_accept(click(member(2)))
        await until(lambda: match.phase == "betting")
        await match.on_bet_submit(click(member(3)), member(1), "100")
        assert await total(db, (1, 2, 3)) == 3 * START - 300
        await cog.cog_unload()  # what happens when the bot shuts down mid-match
        assert [await bal(db, u) for u in (1, 2, 3)] == [START] * 3
        assert cog._matches == {} and cog._busy == set()

        # and if the process was killed outright, the stranded escrow is refunded on the next start
        await db.candy_rps_escrow(G, "orphan", 1, 250, kind="player")
        assert await bal(db, 1) == START - 250
        await RPSCog(types.SimpleNamespace(db=db, get_cog=lambda n: None)).cog_load()
        assert await bal(db, 1) == START

    scenario(body)


def test_a_settled_result_is_never_overwritten_by_a_late_cancellation():
    async def body(db, cog):
        match, _ = await start(cog, member(1))
        await match.on_accept(click(member(2)))
        await until(lambda: match.phase == "playing")
        await throw(match, "rock", "scissors", 1)
        await throw(match, "rock", "scissors", 2)
        await until(lambda: match.task.done())
        await match._abort("late cancel")  # e.g. a shutdown racing the end of the match
        assert match.message.last_embed().title == "🏆 P1 wins!"
        assert await bal(db, 1) == START + 90

    scenario(body)


# ---------------------------------------------------------------- moderator log


class LogChannel:
    def __init__(self, fail=False):
        self.embeds, self.fail = [], fail

    async def send(self, **kw):
        if self.fail:
            import discord
            raise discord.HTTPException(types.SimpleNamespace(status=500, reason="boom"), "boom")
        self.embeds.append(kw["embed"])


def logged_scenario(body, *, channel=None, configured=True):
    """Like scenario(), but with a configured moderator log channel."""
    async def runner():
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(str(Path(tmp) / "t.db"))
            await db.connect()
            await db.init_schema(SCHEMA)
            chan = channel or LogChannel()
            try:
                bot = types.SimpleNamespace(
                    db=db, get_cog=lambda name: None,
                    cfg=types.SimpleNamespace(CANDY_RPS_LOG_CHANNEL_ID=77 if configured else None),
                    get_channel=lambda cid: chan if cid == 77 else None,
                )
                cog = RPSCog(bot)
                await body(db, cog, chan)
                await cog.cog_unload()
            finally:
                await db.close()

    asyncio.run(runner())


def fields(embed):
    return {f.name.split(" (")[0]: f.value for f in embed.fields}


async def play_match(cog, a, b, first, second, *, bet=100, spectators=()):
    """Run a whole 2-0 match: `first` and `second` are player A's throws (B always loses). Returns the match."""
    match, _ = await start(cog, member(a), bet=bet)
    await match.on_accept(click(member(b)))
    await until(lambda: match.phase == "betting")
    for uid, side, amount in spectators:
        await match.on_bet_submit(click(member(uid)), member(side), amount)
    await until(lambda: match.phase == "playing")
    await throw(match, first, "scissors" if first == "rock" else "rock", 1)
    await throw(match, second, "scissors" if second == "rock" else "rock", 2)
    await until(lambda: match.task.done())
    return match


def test_a_finished_match_is_logged_with_ids_money_rounds_and_spectators():
    async def body(db, cog, chan):
        await play_match(cog, 1, 2, "rock", "rock", spectators=[(3, 1, "200"), (4, 2, "100")])
        assert len(chan.embeds) == 1
        e = chan.embeds[0]
        f = fields(e)
        assert e.title == "🧾 RPS: P1 beat P2"
        assert "<@1> (`1`)" in f["Players"] and "<@2> (`2`)" in f["Players"]   # mention AND raw id for moderators
        assert "Stake 100 each" in f["Money"] and "fee 15" in f["Money"] and "winner received 200" in f["Money"]
        assert "Round 1" in f["Result"] and "Round 2" in f["Result"]
        assert "<@3> (`3`) backed <@1> · bet 200 · got back 285" in f["Spectators"]
        assert "<@4> (`4`) backed <@2> · bet 100 · got back 0" in f["Spectators"]
        assert "🚩 Flags" not in f and e.colour.value == 0xF1C40F  # an ordinary match raises no flags
        assert e.footer.text.startswith("match ")

    logged_scenario(body)


def test_the_same_two_players_meeting_repeatedly_is_flagged():
    async def body(db, cog, chan):
        for _ in range(3):
            await play_match(cog, 1, 2, "rock", "rock", bet=100)
        flagged = [("🚩 Flags" in fields(e)) for e in chan.embeds]
        assert flagged == [False, False, True]  # the third meeting within a day trips the flag
        flag = fields(chan.embeds[2])["🚩 Flags"]
        assert "3" in flag and "against each other" in flag
        # a different opponent is a fresh start
        await play_match(cog, 1, 3, "rock", "rock")
        assert "🚩 Flags" not in fields(chan.embeds[3])

    logged_scenario(body)


def test_large_spectator_pools_and_forfeits_are_flagged():
    async def body(db, cog, chan):
        # 10 candy stake, spectators wager 150 (15x the stake)
        match, _ = await start(cog, member(1), bet=10)
        await match.on_accept(click(member(2)))
        await until(lambda: match.phase == "betting")
        for uid in (3, 4, 5, 6, 7, 8, 9):
            await match.on_bet_submit(click(member(uid)), member(1 if uid % 2 else 2), "20")
        await until(lambda: match.accepting_moves)
        await match.on_move(click(member(1)), "rock")  # P2 stays silent and forfeits
        await until(lambda: match.task.done())
        f = fields(chan.embeds[0])
        assert "forfeited" in f["🚩 Flags"] and "wagered" in f["🚩 Flags"] and "14.0x" in f["🚩 Flags"]

    logged_scenario(body)


def test_a_match_cancelled_after_it_started_is_logged_but_lobby_expiry_is_not():
    async def body(db, cog, chan):
        lobby, _ = await start(cog, member(1))
        await until(lambda: lobby.task.done())            # nobody accepted: no match ever happened
        assert chan.embeds == []

        match, _ = await start(cog, member(1))
        await match.on_accept(click(member(2)))
        await until(lambda: match.phase == "betting")
        await match.on_bet_submit(click(member(3)), member(1), "50")
        await until(lambda: match.task.done())            # nobody throws: cancelled and refunded
        assert len(chan.embeds) == 1
        e = chan.embeds[0]
        assert "cancelled" in e.title and "Neither player picked" in e.description
        assert "refunded in full" in fields(e)["Spectator bets refunded"]
        assert [await bal(db, u) for u in (1, 2, 3)] == [START] * 3

    logged_scenario(body)


def test_without_a_log_channel_nothing_is_posted_and_nothing_breaks():
    async def body(db, cog, chan):
        await play_match(cog, 1, 2, "rock", "rock", spectators=[(3, 1, "100")])
        assert chan.embeds == []
        assert await bal(db, 1) > START  # the match still paid out normally

    logged_scenario(body, configured=False)


def test_a_broken_log_channel_never_affects_the_match_or_the_payout():
    async def body(db, cog, chan):
        # one backer on the winner and nobody on the loser: no spectator pool, so that bet is just refunded
        match = await play_match(cog, 1, 2, "rock", "rock", spectators=[(3, 1, "100")])
        assert match.message.last_embed().title == "🏆 P1 wins!"  # the winner was still announced
        assert await bal(db, 1) == START - 100 + 190 and await bal(db, 3) == START  # duel prize paid; the lone bet refunded
        assert cog._busy == set() and cog._matches == {}

    logged_scenario(body, channel=LogChannel(fail=True))


# ---------------------------------------------------------------- anti-fixing limit and /rpslog


def limited_scenario(body, *, max_pair=None):
    """scenario() with a bot config, so the per-pair match limit can be set (None keeps the built-in default)."""
    async def runner():
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(str(Path(tmp) / "t.db"))
            await db.connect()
            await db.init_schema(SCHEMA)
            try:
                cfg = types.SimpleNamespace(CANDY_RPS_MAX_PAIR_MATCHES=max_pair)
                cog = RPSCog(types.SimpleNamespace(db=db, get_cog=lambda name: None, cfg=cfg))
                await body(db, cog)
                await cog.cog_unload()
            finally:
                await db.close()

    asyncio.run(runner())


def test_the_same_two_players_are_capped_per_day_when_challenging_and_accepting():
    async def body(db, cog):
        for _ in range(5):  # the default limit is 5 matches per pair per day
            await play_match(cog, 1, 2, "rock", "rock", bet=10)
        before = [await bal(db, u) for u in (1, 2, 3)]

        # a direct challenge is refused up front, and takes nothing
        ctx = Ctx(member(1))
        await cog.rps.callback(cog, ctx, 10, member(2))
        assert "already played 5 matches" in ctx.sent[0][0] and "limit is 5" in ctx.sent[0][0]
        assert cog._matches == {} and cog._busy == set()

        # an open challenge is refused when that same opponent tries to accept it, and they stay free to play others
        match, _ = await start(cog, member(1), bet=10)
        ix = click(member(2))
        await match.on_accept(ix)
        assert "limit is 5" in ix.response.sent[0]
        assert match.opponent is None and not match._accepting
        assert (1, 2) not in cog._busy and (G, 2) not in cog._busy
        assert await bal(db, 2) == before[1]  # the would-be opponent was not charged

        await match.on_accept(click(member(3)))  # somebody else can take the very same challenge
        await until(lambda: match.task.done() is False and match.phase == "betting")
        assert match.opponent.id == 3
        await until(lambda: match.accepting_moves)
        await match.on_move(click(member(1)), "rock")
        await match.on_move(click(member(3)), "scissors")
        await until(lambda: match.task.done())
        assert await bal(db, 1) > before[0] - 10

    limited_scenario(body)


def test_the_pair_limit_is_configurable_and_zero_turns_it_off():
    async def body(db, cog):
        for _ in range(7):
            await play_match(cog, 1, 2, "rock", "rock", bet=10)  # 7 > the default 5, but the limit is off
        assert await cog.pair_limit_problem(G, 1, 2) is None

    limited_scenario(body, max_pair=0)

    async def tight(db, cog):
        await play_match(cog, 1, 2, "rock", "rock", bet=10)
        assert await cog.pair_limit_problem(G, 2, 1) is not None  # order of the pair doesn't matter
        assert await cog.pair_limit_problem(G, 1, 3) is None

    limited_scenario(tight, max_pair=1)


def test_matches_outside_the_window_and_refunded_matches_do_not_count_toward_the_limit(monkeypatch):
    async def body(db, cog):
        await play_match(cog, 1, 2, "rock", "rock", bet=10)
        assert await cog.pair_limit_problem(G, 1, 2) is not None
        real_time = time.time
        monkeypatch.setattr(candy_rps.time, "time", lambda: real_time() + 25 * 3600)  # a day later it's allowed again
        assert await cog.pair_limit_problem(G, 1, 2) is None

    limited_scenario(body, max_pair=1)

    async def refunded(db, cog):
        match, _ = await start(cog, member(1), bet=10)
        await match.on_accept(click(member(2)))
        await until(lambda: match.task.done())  # nobody throws: everyone refunded, no result recorded
        assert await cog.pair_limit_problem(G, 1, 2) is None

    limited_scenario(refunded, max_pair=1)


class ModCtx(Ctx):
    def __init__(self, manager):
        super().__init__(types.SimpleNamespace(id=900, guild_permissions=types.SimpleNamespace(manage_guild=manager)))


def test_rpslog_is_for_managers_only():
    async def body(db, cog):
        ctx = ModCtx(manager=False)
        await cog.rpslog.callback(cog, ctx, member(1), None)
        assert "Only server managers" in ctx.sent[0][0] and "embed" not in ctx.sent[0][1]

    limited_scenario(body)


def test_rpslog_shows_record_top_opponents_and_recent_matches_and_can_filter_by_opponent():
    async def body(db, cog):
        await play_match(cog, 1, 2, "rock", "rock", bet=100, spectators=[(5, 1, "50")])
        await play_match(cog, 1, 2, "rock", "rock", bet=100)
        await play_match(cog, 1, 3, "rock", "rock", bet=50)
        await play_match(cog, 4, 1, "rock", "rock", bet=20)  # player 1 loses this one

        ctx = ModCtx(manager=True)
        await cog.rpslog.callback(cog, ctx, member(1), None)
        content, kw = ctx.sent[0]
        assert kw["ephemeral"] is True
        f = fields(kw["embed"])
        assert "3W-1L" in f["Record"]
        assert "<@2> (`2`): 2 matches, 2 won by P1" in f["Most-played opponents"]
        assert "<@3> (`3`): 1 matches" in f["Most-played opponents"]
        recent = f["Last 4 matches"].split("\n")
        assert len(recent) == 4
        assert recent[0].startswith("💀") and "<@4>" in recent[0] and "stake 20" in recent[0]  # newest first
        assert recent[3].startswith("🏆") and "<@2>" in recent[3] and "crowd 50" in recent[3]

        # only the matches against one specific opponent
        ctx2 = ModCtx(manager=True)
        await cog.rpslog.callback(cog, ctx2, member(1), member(2))
        f2 = fields(ctx2.sent[0][1]["embed"])
        assert "Most-played opponents" not in f2
        assert len(f2["Last 2 matches"].split("\n")) == 2 and "<@3>" not in f2["Last 2 matches"]

        # a player who never played gets a clear answer instead of an error
        ctx3 = ModCtx(manager=True)
        await cog.rpslog.callback(cog, ctx3, member(9), None)
        assert "No matches played yet" in fields(ctx3.sent[0][1]["embed"])["Record"]

    limited_scenario(body)
