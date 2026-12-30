from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Tuple

import aiosqlite
import re

from historian_relay_bot.utils.rps import Bet, rps_payouts

log = logging.getLogger("historian_relay.db")

@dataclass(slots=True)
class QuestionRow:
    id: int
    guild_id: str
    created_by_user_id: str
    question_text: str
    tag: Optional[str]
    era: Optional[str]
    status: str
    created_at: int
    updated_at: int
    origin_channel_id: str
    origin_message_id: str
    origin_thread_id: Optional[str]
    queue_message_id: Optional[str]
    hist_message_id: Optional[str]
    claimed_by_user_id: Optional[str]
    claimed_at: Optional[int]
    answer_text: Optional[str]
    answered_by_user_id: Optional[str]
    answered_at: Optional[int]

@dataclass(slots=True)
class SourceSubmissionRow:
    id: int
    guild_id: str
    user_id: str
    title: str
    authors: str
    publisher: str
    year: int
    original_year: Optional[int]
    era: str
    topic: str
    secondary_topic: Optional[str]
    covers: str
    type: str
    link: Optional[str]
    filename_author: Optional[str]
    filename_short_title: Optional[str]
    file_ext: Optional[str]
    status: str
    review_message_id: Optional[str]
    forum_thread_id: Optional[str]
    forum_message_id: Optional[str]
    reviewer_id: Optional[str]
    reject_reason: Optional[str]
    created_at: int
    decided_at: Optional[int]

def now_ts() -> int:
    return int(time.time())

# Candy event: every account starts with this balance.
CANDY_STARTING_BALANCE = 1000
CANDY_TICKET_PRICE = 25
CANDY_SHOP_MAX_ITEMS = 25


def _sq_sum(m: int) -> int:
    """Sum of k*k for k in 0..m-1."""
    return (m - 1) * m * (2 * m - 1) // 6


def candy_worker_cost(owned: int, number: int, base: int, step: int, quad_div: int = 0) -> int:
    """Total price of `number` more workers when you already own `owned`.

    The worker with k workers already owned costs `base + step*k + k*k/quad_div` (the last term is left out when
    `quad_div` is 0), so the price keeps climbing faster the more you own. The sum is closed-form, and the quadratic part
    is rounded down once over the whole purchase.
    """
    total = number * base + step * (number * owned + number * (number - 1) // 2)
    if quad_div:
        total += (_sq_sum(owned + number) - _sq_sum(owned)) // quad_div
    return total


# sum of k*k over the `n` workers bought on top of `worker_count` (placeholders: n, n, n -> m = worker_count + n)
_SQ_SQL = (
    "((worker_count + ? - 1) * (worker_count + ?) * (2 * (worker_count + ?) - 1)"
    " - (worker_count - 1) * worker_count * (2 * worker_count - 1)) / 6"
)


class Database:
    def __init__(self, path: str):
        self.path = path
        self._conn: Optional[aiosqlite.Connection] = None
        self._lock = asyncio.Lock()

    @property
    def conn(self) -> aiosqlite.Connection:
        assert self._conn is not None
        return self._conn



    async def connect(self) -> None:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    async def init_schema(self, schema_path: str) -> None:
        if not self._conn:
            raise RuntimeError("DB not connected.")

        sql = Path(schema_path).read_text(encoding="utf-8")

        # The GuessYear feature should only enforce "one ACTIVE round per channel".
        # Older schema versions used a strict UNIQUE index on (guild_id, channel_id),
        # which breaks as soon as you have multiple historical rounds in the same channel.
        sql = self._sanitize_schema_sql(sql)
        # Prevent UNIQUE index creation from failing due to stale duplicate 'active' rounds.
        await self._pre_schema_guessyear_cleanup()


        await self._conn.executescript(sql)
        await self._conn.commit()

        # Post-migration guardrails (idempotent).
        await self._ensure_guessyear_constraints()
        await self._ensure_source_submissions_constraints()
        await self._ensure_candy_columns()



    async def _ensure_candy_columns(self) -> None:
        """Add candy columns introduced after the tables first shipped (CREATE IF NOT EXISTS won't). Idempotent."""
        wanted = {
            "candy_users": {
                "steals_won": "INTEGER NOT NULL DEFAULT 0",
                "daily_streak": "INTEGER NOT NULL DEFAULT 0",
                "best_streak": "INTEGER NOT NULL DEFAULT 0",
                "flip_bonus_day": "INTEGER NOT NULL DEFAULT 0",
                "flip_bonus_used": "INTEGER NOT NULL DEFAULT 0",
                "coinflip_net": "INTEGER NOT NULL DEFAULT 0",
                "coinflip_wins": "INTEGER NOT NULL DEFAULT 0",
                "coinflip_jackpots": "INTEGER NOT NULL DEFAULT 0",
                "rps_wins": "INTEGER NOT NULL DEFAULT 0",
                "rps_losses": "INTEGER NOT NULL DEFAULT 0",
                "rps_net": "INTEGER NOT NULL DEFAULT 0",
                "rps_streak": "INTEGER NOT NULL DEFAULT 0",
                "blackjack_hands": "INTEGER NOT NULL DEFAULT 0",
                "blackjack_wins": "INTEGER NOT NULL DEFAULT 0",
                "blackjack_naturals": "INTEGER NOT NULL DEFAULT 0",
                "blackjack_net": "INTEGER NOT NULL DEFAULT 0",
                "minigame_net": "INTEGER NOT NULL DEFAULT 0",
                "secret_cards": "INTEGER NOT NULL DEFAULT 0",
                "secret_last_target": "TEXT",
                "shield_cooldown_until": "INTEGER NOT NULL DEFAULT 0",
                "golden_until": "INTEGER NOT NULL DEFAULT 0",
                "crate_day": "INTEGER NOT NULL DEFAULT 0",
                "crate_count": "INTEGER NOT NULL DEFAULT 0",
                "welcomed": "INTEGER NOT NULL DEFAULT 0",
                "jar_given": "INTEGER NOT NULL DEFAULT 0",
                "pinata_hits": "INTEGER NOT NULL DEFAULT 0",
                "last_steal_ts": "INTEGER NOT NULL DEFAULT 0",
            },
            "candy_shop_items": {"available_until": "INTEGER"},
        }
        for table, cols in wanted.items():
            async with self._conn.execute(f"PRAGMA table_info({table})") as cur:
                have = {r[1] for r in await cur.fetchall()}
            for col, decl in cols.items():
                if col not in have:
                    await self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
                    if (table, col) == ("candy_users", "welcomed"):
                        # Everyone who already has an account knows their way around: only newcomers get the welcome.
                        await self._conn.execute("UPDATE candy_users SET welcomed = 1")
        await self._conn.commit()

    @staticmethod
    def _sanitize_schema_sql(sql: str) -> str:
        """Remove the *wrong* GuessYear unique index from schema.sql.

        The GuessYear feature only needs **one ACTIVE round per channel**. A strict
        UNIQUE index on (guild_id, channel_id) breaks history (you can't store more
        than one round per channel) and may prevent the bot from starting if the DB
        already contains historical rounds.

        We intentionally do NOT remove a partial unique index like:
            CREATE UNIQUE INDEX ... ON guessyear_rounds(guild_id, channel_id) WHERE status='active';
        """
        # Match both (guild_id, channel_id) and (channel_id, guild_id), possibly multi-line.
        patterns = [
            r"(?is)\bCREATE\s+UNIQUE\s+INDEX\b[^;]*?\bON\s+guessyear_rounds\s*\(\s*guild_id\s*,\s*channel_id\s*\)[^;]*?;\s*",
            r"(?is)\bCREATE\s+UNIQUE\s+INDEX\b[^;]*?\bON\s+guessyear_rounds\s*\(\s*channel_id\s*,\s*guild_id\s*\)[^;]*?;\s*",
        ]

        removed = False

        def repl(m: re.Match) -> str:
            nonlocal removed
            stmt = m.group(0)
            # Keep partial indexes.
            if re.search(r"\bWHERE\b", stmt, flags=re.IGNORECASE):
                return stmt
            removed = True
            return "\n"

        for pat in patterns:
            sql = re.sub(pat, repl, sql)

        if removed:
            log.warning(
                "Schema contained an incompatible GuessYear UNIQUE index; it was removed and will be replaced with a partial unique index (active rounds only)."  # noqa: E501
            )
        return sql


    async def _pre_schema_guessyear_cleanup(self) -> None:
        """Best-effort cleanup so schema migrations don't crash on existing DBs.

        If schema.sql contains a UNIQUE index (strict or partial), it can fail when the DB
        already has multiple ACTIVE rounds for the same channel (e.g., after crashes).
        This runs before executing schema.sql and ends expired/duplicate active rounds.
        """
        assert self._conn

        row = await self.fetchone("SELECT name FROM sqlite_master WHERE type='table' AND name='guessyear_rounds'")
        if not row:
            return

        # Ensure required columns exist before we touch them.
        async with self._conn.execute("PRAGMA table_info('guessyear_rounds')") as cur:
            cols = {str(r[1]) for r in await cur.fetchall()}

        if "status" not in cols:
            await self._conn.execute("ALTER TABLE guessyear_rounds ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
        if "hints_used" not in cols:
            await self._conn.execute("ALTER TABLE guessyear_rounds ADD COLUMN hints_used INTEGER NOT NULL DEFAULT 0")

        now = int(time.time())
        await self._conn.execute(
            "UPDATE guessyear_rounds SET status='ended' WHERE status='active' AND ends_at<=?",
            (now,),
        )

        # End duplicate ACTIVE rounds per (guild_id, channel_id), keeping newest round_id.
        async with self._conn.execute(
            "SELECT round_id, guild_id, channel_id FROM guessyear_rounds WHERE status='active' ORDER BY round_id DESC"
        ) as cur:
            active = await cur.fetchall()

        seen: set[tuple[str, str]] = set()
        to_end: list[int] = []
        for r in active:
            key = (str(r[1]), str(r[2]))
            if key in seen:
                to_end.append(int(r[0]))
            else:
                seen.add(key)

        if to_end:
            log.warning("Ending %d duplicate active GuessYear rounds (pre-schema cleanup)", len(to_end))
            await self._conn.executemany(
                "UPDATE guessyear_rounds SET status='ended' WHERE round_id=?",
                [(rid,) for rid in to_end],
            )

        await self._conn.commit()

    async def _ensure_guessyear_constraints(self) -> None:
        """Idempotent post-schema migration for GuessYear tables."""
        assert self._conn

        # If the GuessYear tables aren't present, nothing to do.
        row = await self.fetchone(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='guessyear_rounds'"
        )
        if not row:
            return

        # If guessyear_rounds has a table-level UNIQUE constraint on (guild_id, channel_id),
        # SQLite creates an autoindex we cannot drop. Rebuild the table to remove it.
        strict_autoindex = False

        async with self._conn.execute("PRAGMA index_list('guessyear_rounds')") as cur:
            idxs = await cur.fetchall()

        for idx in idxs:
            # With Row factory, columns are: seq, name, unique, origin, partial
            name = str(idx[1])
            unique = int(idx[2])
            partial = int(idx[4])

            if unique != 1 or partial == 1:
                continue

            async with self._conn.execute(f"PRAGMA index_info('{name}')") as cur:
                cols = [r[2] for r in await cur.fetchall()]

            if cols not in (["guild_id", "channel_id"], ["channel_id", "guild_id"]):
                continue

            if name.startswith("sqlite_autoindex_"):
                strict_autoindex = True
            else:
                log.warning("Dropping incompatible unique index %s on guessyear_rounds", name)
                await self._conn.execute(f'DROP INDEX IF EXISTS "{name}"')

        if strict_autoindex:
            await self._rebuild_guessyear_rounds_table()

        # End any duplicate ACTIVE rounds (keep the most recent per channel).
        async with self._conn.execute(
            """
            SELECT round_id, guild_id, channel_id, started_at, ends_at
            FROM guessyear_rounds
            WHERE status='active'
            ORDER BY started_at DESC, round_id DESC
            """
        ) as cur:
            active = await cur.fetchall()

        seen: set[tuple[str, str]] = set()
        to_end: list[int] = []
        for r in active:
            key = (str(r[1]), str(r[2]))
            if key in seen:
                to_end.append(int(r[0]))
            else:
                seen.add(key)

        if to_end:
            log.warning("Ending %d duplicate active GuessYear rounds", len(to_end))
            await self._conn.executemany(
                "UPDATE guessyear_rounds SET status='ended' WHERE round_id=?",
                [(rid,) for rid in to_end],
            )

        # Enforce: at most one ACTIVE round per (guild_id, channel_id).
        await self._conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_guessyear_active_round
            ON guessyear_rounds(guild_id, channel_id)
            WHERE status='active'
            """
        )

        # Migrate guessyear_stats: add new columns if missing.
        stats_row = await self.fetchone(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='guessyear_stats'"
        )
        if stats_row:
            async with self._conn.execute("PRAGMA table_info('guessyear_stats')") as cur:
                stats_cols = {str(r[1]) for r in await cur.fetchall()}
            new_cols = {
                "exact_hits": "INTEGER NOT NULL DEFAULT 0",
                "current_streak": "INTEGER NOT NULL DEFAULT 0",
                "best_streak": "INTEGER NOT NULL DEFAULT 0",
                "total_distance": "INTEGER NOT NULL DEFAULT 0",
                "duel_wins": "INTEGER NOT NULL DEFAULT 0",
                "duel_losses": "INTEGER NOT NULL DEFAULT 0",
                "xp": "INTEGER NOT NULL DEFAULT 0",
                "daily_streak": "INTEGER NOT NULL DEFAULT 0",
                "daily_streak_date": "TEXT NOT NULL DEFAULT ''",
                "weekly_xp": "INTEGER NOT NULL DEFAULT 0",
                "weekly_wins": "INTEGER NOT NULL DEFAULT 0",
            }
            for col_name, col_def in new_cols.items():
                if col_name not in stats_cols:
                    await self._conn.execute(f"ALTER TABLE guessyear_stats ADD COLUMN {col_name} {col_def}")

        # Create channel categories table if missing.
        await self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS guessyear_channel_categories (
              guild_id TEXT NOT NULL,
              channel_id TEXT NOT NULL,
              categories_json TEXT NOT NULL DEFAULT '[]',
              PRIMARY KEY (guild_id, channel_id)
            )
            """
        )

        # Create duel matchups table if missing.
        await self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS guessyear_duel_matchups (
              guild_id TEXT NOT NULL,
              user_a TEXT NOT NULL,
              user_b TEXT NOT NULL,
              wins_a INTEGER NOT NULL DEFAULT 0,
              wins_b INTEGER NOT NULL DEFAULT 0,
              PRIMARY KEY (guild_id, user_a, user_b)
            )
            """
        )

        # Create achievements table if missing.
        await self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS guessyear_achievements (
              guild_id TEXT NOT NULL,
              user_id TEXT NOT NULL,
              achievement_key TEXT NOT NULL,
              earned_at INTEGER NOT NULL,
              PRIMARY KEY (guild_id, user_id, achievement_key)
            )
            """
        )

        # Create daily challenge tables if missing.
        await self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS guessyear_daily (
              guild_id TEXT NOT NULL,
              date_key TEXT NOT NULL,
              event_id TEXT NOT NULL,
              correct_year INTEGER NOT NULL,
              message_id TEXT,
              PRIMARY KEY (guild_id, date_key)
            )
            """
        )
        await self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS guessyear_daily_guesses (
              guild_id TEXT NOT NULL,
              date_key TEXT NOT NULL,
              user_id TEXT NOT NULL,
              guess_year INTEGER NOT NULL,
              guessed_at INTEGER NOT NULL,
              PRIMARY KEY (guild_id, date_key, user_id)
            )
            """
        )

        # Create referral tracking table if missing.
        await self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS guessyear_referrals (
              guild_id TEXT NOT NULL,
              invited_user_id TEXT NOT NULL,
              inviter_user_id TEXT NOT NULL,
              joined_at INTEGER NOT NULL,
              rewarded INTEGER NOT NULL DEFAULT 0,
              PRIMARY KEY (guild_id, invited_user_id)
            )
            """
        )

        # Create bot-wide DM opt-out table if missing (applies across all cogs/guilds).
        await self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_dm_optout (
              user_id TEXT PRIMARY KEY,
              opted_out INTEGER NOT NULL DEFAULT 0,
              updated_at INTEGER NOT NULL
            )
            """
        )

        await self._conn.commit()

    async def _rebuild_guessyear_rounds_table(self) -> None:
        """Rebuild guessyear_rounds to remove a too-strict table-level UNIQUE constraint."""
        assert self._conn
        log.warning("Rebuilding guessyear_rounds to remove incompatible UNIQUE constraint…")

        # Some older DBs might not have the hints_used column yet.
        async with self._conn.execute("PRAGMA table_info('guessyear_rounds')") as cur:
            cols = [r[1] for r in await cur.fetchall()]
        has_hints = "hints_used" in set(map(str, cols))
        hints_expr = "COALESCE(hints_used, 0)" if has_hints else "0"

        await self._conn.executescript(
            f"""
            PRAGMA foreign_keys=OFF;
            BEGIN;

            CREATE TABLE IF NOT EXISTS guessyear_rounds__new (
                round_id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                started_by_user_id TEXT NOT NULL,
                event_id TEXT NOT NULL,
                correct_year INTEGER NOT NULL,
                started_at INTEGER NOT NULL,
                ends_at INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                hints_used INTEGER NOT NULL DEFAULT 0
            );

            INSERT INTO guessyear_rounds__new
            (round_id, guild_id, channel_id, started_by_user_id, event_id, correct_year, started_at, ends_at, status, hints_used)
            SELECT
                round_id, guild_id, channel_id, started_by_user_id, event_id, correct_year, started_at, ends_at, status,
                {hints_expr}
            FROM guessyear_rounds;

            DROP TABLE guessyear_rounds;
            ALTER TABLE guessyear_rounds__new RENAME TO guessyear_rounds;

            COMMIT;
            PRAGMA foreign_keys=ON;
            """
        )
        await self._conn.commit()

    async def _ensure_source_submissions_constraints(self) -> None:
        """Idempotent post-schema migration for source_submissions (added after initial release)."""
        assert self._conn

        row = await self.fetchone(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='source_submissions'"
        )
        if not row:
            return

        async with self._conn.execute("PRAGMA table_info('source_submissions')") as cur:
            cols = {str(r[1]) for r in await cur.fetchall()}

        if "forum_message_id" not in cols:
            await self._conn.execute("ALTER TABLE source_submissions ADD COLUMN forum_message_id TEXT")
            await self._conn.commit()

        if "era" not in cols:
            # Every row that predates multi-era support was a World Wars submission.
            await self._conn.execute(
                "ALTER TABLE source_submissions ADD COLUMN era TEXT NOT NULL DEFAULT 'WORLDWARS'"
            )
            await self._conn.commit()

    async def fetchone(self, sql: str, params: Tuple[Any, ...] = ()) -> Optional[aiosqlite.Row]:
        assert self._conn
        async with self._conn.execute(sql, params) as cur:
            return await cur.fetchone()

    async def fetchall(self, sql: str, params: Tuple[Any, ...] = ()) -> list[aiosqlite.Row]:
        assert self._conn
        async with self._conn.execute(sql, params) as cur:
            return await cur.fetchall()

    async def execute(self, sql: str, params: Tuple[Any, ...] = ()) -> None:
        assert self._conn
        await self._conn.execute(sql, params)

    async def commit(self) -> None:
        assert self._conn
        await self._conn.commit()

    # --------------------------
    # Questions
    # --------------------------

    async def create_question(
        self,
        *,
        guild_id: int,
        created_by_user_id: int,
        question_text: str,
        tag: Optional[str],
        era: Optional[str],
        status: str,
        origin_channel_id: int,
        origin_message_id: int,
        origin_thread_id: Optional[int],
    ) -> int:
        ts = now_ts()
        assert self._conn

        async with self._lock:
            cur = await self._conn.execute(
                """
                INSERT INTO questions(
                  guild_id, created_by_user_id, question_text, tag, era, status,
                  created_at, updated_at,
                  origin_channel_id, origin_message_id, origin_thread_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(guild_id),
                    str(created_by_user_id),
                    question_text,
                    tag,
                    era,
                    status,
                    ts,
                    ts,
                    str(origin_channel_id),
                    str(origin_message_id),
                    str(origin_thread_id) if origin_thread_id else None,
                ),
            )
            await self._conn.commit()
            return int(cur.lastrowid)

    async def get_question(self, guild_id: int, qid: int) -> Optional[QuestionRow]:
        row = await self.fetchone(
            "SELECT * FROM questions WHERE guild_id=? AND id=?",
            (str(guild_id), qid),
        )
        return QuestionRow(**dict(row)) if row else None

    async def set_question_message_refs(
        self,
        guild_id: int,
        qid: int,
        *,
        queue_message_id: Optional[int] = None,
        hist_message_id: Optional[int] = None,
        origin_thread_id: Optional[int] = None,
    ) -> None:
        ts = now_ts()
        await self.execute(
            """
            UPDATE questions
            SET queue_message_id=COALESCE(?, queue_message_id),
                hist_message_id=COALESCE(?, hist_message_id),
                origin_thread_id=COALESCE(?, origin_thread_id),
                updated_at=?
            WHERE guild_id=? AND id=?
            """,
            (
                str(queue_message_id) if queue_message_id else None,
                str(hist_message_id) if hist_message_id else None,
                str(origin_thread_id) if origin_thread_id else None,
                ts,
                str(guild_id),
                qid,
            ),
        )
        await self.commit()

    async def update_status(self, guild_id: int, qid: int, status: str) -> None:
        ts = now_ts()
        await self.execute(
            "UPDATE questions SET status=?, updated_at=? WHERE guild_id=? AND id=?",
            (status, ts, str(guild_id), qid),
        )
        await self.commit()

    async def try_claim(self, guild_id: int, qid: int, user_id: int) -> bool:
        """
        First-come-first-serve claim. Uses an IMMEDIATE transaction.
        """
        assert self._conn
        async with self._lock:
            await self._conn.execute("BEGIN IMMEDIATE;")
            row = await self.fetchone(
                "SELECT status, claimed_by_user_id FROM questions WHERE guild_id=? AND id=?",
                (str(guild_id), qid),
            )
            if not row:
                await self._conn.execute("ROLLBACK;")
                return False

            status = row["status"]
            claimed_by = row["claimed_by_user_id"]
            if status not in ("pending", "claimed", "needs_context") or claimed_by:
                await self._conn.execute("ROLLBACK;")
                return False

            ts = now_ts()
            await self._conn.execute(
                """
                UPDATE questions
                SET status='claimed',
                    claimed_by_user_id=?,
                    claimed_at=?,
                    updated_at=?
                WHERE guild_id=? AND id=? AND claimed_by_user_id IS NULL
                """,
                (str(user_id), ts, ts, str(guild_id), qid),
            )
            await self._conn.commit()
            return True

    async def unclaim(self, guild_id: int, qid: int) -> None:
        ts = now_ts()
        await self.execute(
            """
            UPDATE questions
            SET status='pending',
                claimed_by_user_id=NULL,
                claimed_at=NULL,
                updated_at=?
            WHERE guild_id=? AND id=?
            """,
            (ts, str(guild_id), qid),
        )
        await self.commit()

    async def set_answer(
        self,
        guild_id: int,
        qid: int,
        *,
        answer_text: str,
        answered_by_user_id: int,
    ) -> None:
        ts = now_ts()
        await self.execute(
            """
            UPDATE questions
            SET status='answered',
                answer_text=?,
                answered_by_user_id=?,
                answered_at=?,
                updated_at=?
            WHERE guild_id=? AND id=?
            """,
            (answer_text, str(answered_by_user_id), ts, ts, str(guild_id), qid),
        )
        await self.commit()

    async def find_by_hist_message(self, guild_id: int, hist_message_id: int) -> Optional[QuestionRow]:
        row = await self.fetchone(
            "SELECT * FROM questions WHERE guild_id=? AND hist_message_id=?",
            (str(guild_id), str(hist_message_id)),
        )
        return QuestionRow(**dict(row)) if row else None

    async def find_by_queue_message(self, guild_id: int, queue_message_id: int) -> Optional[QuestionRow]:
        row = await self.fetchone(
            "SELECT * FROM questions WHERE guild_id=? AND queue_message_id=?",
            (str(guild_id), str(queue_message_id)),
        )
        return QuestionRow(**dict(row)) if row else None

    async def list_messages_to_restore(self, guild_id: int) -> dict[str, list[QuestionRow]]:
        """
        Returns questions that have message IDs stored, for reattaching views after restart.
        """
        rows_hist = await self.fetchall(
            """
            SELECT * FROM questions
            WHERE guild_id=? AND hist_message_id IS NOT NULL
              AND status IN ('pending','claimed','needs_context','answered')
            """,
            (str(guild_id),),
        )
        rows_queue = await self.fetchall(
            """
            SELECT * FROM questions
            WHERE guild_id=? AND queue_message_id IS NOT NULL
              AND status IN ('queued')
            """,
            (str(guild_id),),
        )
        return {
            "hist": [QuestionRow(**dict(r)) for r in rows_hist],
            "queue": [QuestionRow(**dict(r)) for r in rows_queue],
        }

    # --------------------------
    # Cooldowns / blacklist
    # --------------------------

    async def is_blacklisted(self, guild_id: int, user_id: int) -> Optional[str]:
        row = await self.fetchone(
            "SELECT reason FROM blacklist WHERE guild_id=? AND user_id=?",
            (str(guild_id), str(user_id)),
        )
        return row["reason"] if row else None

    async def set_blacklist(self, guild_id: int, user_id: int, reason: str | None, added_by_user_id: int) -> None:
        ts = now_ts()
        await self.execute(
            """
            INSERT INTO blacklist(guild_id, user_id, reason, added_by_user_id, added_at)
            VALUES(?,?,?,?,?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
              reason=excluded.reason,
              added_by_user_id=excluded.added_by_user_id,
              added_at=excluded.added_at
            """,
            (str(guild_id), str(user_id), reason, str(added_by_user_id), ts),
        )
        await self.commit()

    async def remove_blacklist(self, guild_id: int, user_id: int) -> None:
        await self.execute(
            "DELETE FROM blacklist WHERE guild_id=? AND user_id=?",
            (str(guild_id), str(user_id)),
        )
        await self.commit()

    async def get_cooldown(self, guild_id: int, user_id: int) -> Optional[aiosqlite.Row]:
        return await self.fetchone(
            "SELECT * FROM cooldowns WHERE guild_id=? AND user_id=?",
            (str(guild_id), str(user_id)),
        )

    async def upsert_cooldown(self, guild_id: int, user_id: int, *, last_asked_at: int, daily_count: int, daily_reset_at: int) -> None:
        await self.execute(
            """
            INSERT INTO cooldowns(guild_id, user_id, last_asked_at, daily_count, daily_reset_at)
            VALUES(?,?,?,?,?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
              last_asked_at=excluded.last_asked_at,
              daily_count=excluded.daily_count,
              daily_reset_at=excluded.daily_reset_at
            """,
            (str(guild_id), str(user_id), last_asked_at, daily_count, daily_reset_at),
        )
        await self.commit()

    # --------------------------
    # Ask Historians forwarding (triggered by @mentioning the bot, or by a
    # moderator's "Ask Historians" context-menu action)
    # --------------------------

    async def askhist_forward_create(
        self,
        *,
        guild_id: int,
        channel_id: int,
        message_id: int,
        author_id: int,
        question_text: str,
        created_at: int,
    ) -> int:
        ts = now_ts()
        async with self._lock:
            await self._conn.execute(
                """
                INSERT OR IGNORE INTO askhist_forward(
                  guild_id, channel_id, message_id, author_id, question_text,
                  created_at, status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'new', ?)
                """,
                (
                    str(guild_id), str(channel_id), str(message_id), str(author_id),
                    question_text, int(created_at), ts,
                ),
            )
            await self._conn.commit()
        row = await self.fetchone(
            "SELECT id FROM askhist_forward WHERE guild_id=? AND message_id=?",
            (str(guild_id), str(message_id)),
        )
        return int(row["id"]) if row else 0

    async def askhist_forward_get(self, guild_id: int, forward_id: int) -> Optional[aiosqlite.Row]:
        return await self.fetchone(
            "SELECT * FROM askhist_forward WHERE guild_id=? AND id=?",
            (str(guild_id), forward_id),
        )

    async def askhist_forward_get_by_id(self, forward_id: int) -> Optional[aiosqlite.Row]:
        """Look up a forward row by its globally-unique id alone.

        Needed for view callbacks where the interaction has no guild_id handy.
        """
        return await self.fetchone("SELECT * FROM askhist_forward WHERE id=?", (forward_id,))

    async def askhist_forward_get_by_message(self, guild_id: int, message_id: int) -> Optional[aiosqlite.Row]:
        return await self.fetchone(
            "SELECT * FROM askhist_forward WHERE guild_id=? AND message_id=?",
            (str(guild_id), str(message_id)),
        )

    async def askhist_forward_find_by_ref(
        self, guild_id: int, ref_message_id: int
    ) -> Optional[Tuple[aiosqlite.Row, str]]:
        """Find a forward row referenced by a reply, either to the original question
        or to the Historian Request message. Returns (row, "original"|"request")."""
        row = await self.fetchone(
            "SELECT * FROM askhist_forward WHERE guild_id=? AND message_id=?",
            (str(guild_id), str(ref_message_id)),
        )
        if row:
            return row, "original"
        row = await self.fetchone(
            "SELECT * FROM askhist_forward WHERE guild_id=? AND historian_request_message_id=?",
            (str(guild_id), str(ref_message_id)),
        )
        if row:
            return row, "request"
        return None

    async def askhist_forward_set_request_message(self, guild_id: int, forward_id: int, message_id: int) -> None:
        ts = now_ts()
        await self.execute(
            "UPDATE askhist_forward SET historian_request_message_id=?, updated_at=? WHERE guild_id=? AND id=?",
            (str(message_id), ts, str(guild_id), forward_id),
        )
        await self.commit()

    async def askhist_forward_try_escalate(self, guild_id: int, forward_id: int, user_id: int) -> bool:
        """Atomically transition new -> escalated.

        Returns False if the question was already escalated/resolved/cancelled
        (guards against double-pinging the Historian role).
        """
        assert self._conn
        async with self._lock:
            await self._conn.execute("BEGIN IMMEDIATE;")
            row = await self.fetchone(
                "SELECT status FROM askhist_forward WHERE guild_id=? AND id=?",
                (str(guild_id), forward_id),
            )
            if not row or row["status"] in ("escalated", "resolved", "cancelled"):
                await self._conn.execute("ROLLBACK;")
                return False

            ts = now_ts()
            await self._conn.execute(
                """
                UPDATE askhist_forward
                SET status='escalated', escalated=1, escalated_by_user_id=?, escalated_at=?, updated_at=?
                WHERE guild_id=? AND id=?
                """,
                (str(user_id), ts, ts, str(guild_id), forward_id),
            )
            await self._conn.commit()
            return True

    async def askhist_forward_try_resolve(self, guild_id: int, forward_id: int, resolved_by_user_id: int) -> bool:
        """Atomically mark a question resolved. Returns False if already resolved/cancelled."""
        assert self._conn
        async with self._lock:
            await self._conn.execute("BEGIN IMMEDIATE;")
            row = await self.fetchone(
                "SELECT status FROM askhist_forward WHERE guild_id=? AND id=?",
                (str(guild_id), forward_id),
            )
            if not row or row["status"] in ("resolved", "cancelled"):
                await self._conn.execute("ROLLBACK;")
                return False

            ts = now_ts()
            await self._conn.execute(
                """
                UPDATE askhist_forward
                SET status='resolved', resolved=1, resolved_by_user_id=?, resolved_at=?, updated_at=?
                WHERE guild_id=? AND id=?
                """,
                (str(resolved_by_user_id), ts, ts, str(guild_id), forward_id),
            )
            await self._conn.commit()
            return True

    async def askhist_forward_list_escalated(self) -> list[aiosqlite.Row]:
        return await self.fetchall("SELECT * FROM askhist_forward WHERE status='escalated'")

    # --------------------------
    # Historian ping cooldowns (anti-spam for the "Ask Historians" trigger)
    # --------------------------

    async def historian_ping_cooldown_get(self, guild_id: int, user_id: int) -> Optional[aiosqlite.Row]:
        return await self.fetchone(
            "SELECT * FROM historian_ping_cooldowns WHERE guild_id=? AND user_id=?",
            (str(guild_id), str(user_id)),
        )

    async def historian_ping_cooldown_upsert(
        self, guild_id: int, user_id: int, *, last_ping_at: int, daily_count: int, daily_reset_at: int
    ) -> None:
        await self.execute(
            """
            INSERT INTO historian_ping_cooldowns(guild_id, user_id, last_ping_at, daily_count, daily_reset_at)
            VALUES(?,?,?,?,?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
              last_ping_at=excluded.last_ping_at,
              daily_count=excluded.daily_count,
              daily_reset_at=excluded.daily_reset_at
            """,
            (str(guild_id), str(user_id), last_ping_at, daily_count, daily_reset_at),
        )
        await self.commit()

    # --------------------------
    # Historian response tracking (internal KPI data, not shown publicly)
    # --------------------------

    async def historian_response_record(
        self,
        *,
        guild_id: int,
        watch_id: int,
        question_message_id: int,
        historian_user_id: int,
        response_message_id: int,
        after_official_request: bool,
    ) -> bool:
        ts = now_ts()
        try:
            await self.execute(
                """
                INSERT OR IGNORE INTO historian_responses(
                  guild_id, watch_id, question_message_id, historian_user_id,
                  response_message_id, responded_at, after_official_request
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(guild_id), watch_id, str(question_message_id), str(historian_user_id),
                    str(response_message_id), ts, 1 if after_official_request else 0,
                ),
            )
            await self.commit()
            return True
        except Exception:
            log.warning("Failed to record historian response (watch #%s)", watch_id, exc_info=True)
            return False

    async def historian_response_list(self, guild_id: int, since_ts: int = 0) -> list[aiosqlite.Row]:
        """Raw response events for later KPI aggregation (not used for any public display)."""
        return await self.fetchall(
            "SELECT * FROM historian_responses WHERE guild_id=? AND responded_at>=? ORDER BY responded_at ASC",
            (str(guild_id), since_ts),
        )

    # --------------------------
    # Topic of the Day
    # --------------------------

    async def topic_log_record(
        self,
        *,
        guild_id: int,
        channel_id: int,
        topic_id: str,
        message_id: Optional[int],
        date_key: str,
        auto: bool,
    ) -> int:
        ts = now_ts()
        async with self._lock:
            cur = await self._conn.execute(
                """
                INSERT INTO topic_of_day_log(guild_id, channel_id, topic_id, message_id, posted_at, date_key, auto)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(guild_id), str(channel_id), str(topic_id),
                    str(message_id) if message_id else None, ts, date_key, 1 if auto else 0,
                ),
            )
            await self._conn.commit()
            return int(cur.lastrowid)

    async def topic_log_already_posted_today(self, guild_id: int, date_key: str) -> bool:
        row = await self.fetchone(
            "SELECT 1 FROM topic_of_day_log WHERE guild_id=? AND date_key=? AND auto=1 LIMIT 1",
            (str(guild_id), date_key),
        )
        return row is not None

    async def topic_log_recent_topic_ids(self, guild_id: int, limit: int) -> list[str]:
        """Most recently posted topic ids, newest first — used to avoid repeats until the pool cycles."""
        if limit <= 0:
            return []
        rows = await self.fetchall(
            "SELECT topic_id FROM topic_of_day_log WHERE guild_id=? ORDER BY posted_at DESC LIMIT ?",
            (str(guild_id), limit),
        )
        return [str(r["topic_id"]) for r in rows]

        ### GUESS THE YEAR BOT

    async def guessyear_create_round(self, guild_id: int, channel_id: int, started_by_user_id: int,
                                     event_id: str, correct_year: int, started_at: int, ends_at: int) -> int:
        q = """
        INSERT INTO guessyear_rounds
        (guild_id, channel_id, started_by_user_id, event_id, correct_year, started_at, ends_at, status, hints_used)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'active', 0)
        """
        cur = await self.conn.execute(q, (str(guild_id), str(channel_id), str(started_by_user_id), event_id,
                                         int(correct_year), int(started_at), int(ends_at)))
        await self.conn.commit()
        return cur.lastrowid

    async def guessyear_get_active_round(self, guild_id: int, channel_id: int, now_ts: int):
        q = """
        SELECT round_id, guild_id, channel_id, event_id, correct_year, started_at, ends_at, status, hints_used
        FROM guessyear_rounds
        WHERE guild_id=? AND channel_id=? AND status='active' AND ends_at>?
        ORDER BY round_id DESC
        LIMIT 1
        """
        cur = await self.conn.execute(q, (str(guild_id), str(channel_id), int(now_ts)))
        row = await cur.fetchone()
        if not row:
            return None
        cols = [c[0] for c in cur.description]
        return dict(zip(cols, row))

    async def guessyear_list_active_rounds(self, now_ts: int):
        q = """
        SELECT round_id, guild_id, channel_id, event_id, correct_year, started_at, ends_at, status, hints_used
        FROM guessyear_rounds
        WHERE status='active' AND ends_at>?
        """
        cur = await self._conn.execute(q, (int(now_ts),))
        rows = await cur.fetchall()
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in rows]

    async def guessyear_mark_round_ended(self, round_id: int) -> None:
        await self.conn.execute(
            "UPDATE guessyear_rounds SET status='ended' WHERE round_id=? AND status='active'",
            (int(round_id),),
        )
        await self.conn.commit()

    async def guessyear_mark_round_cancelled(self, round_id: int) -> None:
        await self.conn.execute(
            "UPDATE guessyear_rounds SET status='cancelled' WHERE round_id=? AND status='active'",
            (int(round_id),),
        )
        await self.conn.commit()

    async def guessyear_increment_hints_used(self, round_id: int) -> int:
        await self.conn.execute(
            "UPDATE guessyear_rounds SET hints_used = hints_used + 1 WHERE round_id=?",
            (int(round_id),),
        )
        await self.conn.commit()
        cur = await self.conn.execute("SELECT hints_used FROM guessyear_rounds WHERE round_id=?", (int(round_id),))
        row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def guessyear_upsert_guess(self, round_id: int, user_id: int, guess_year: int, guessed_at: int, policy: str):
        """
        Returns (ok, existing_guess_year_or_None)
        """
        cur = await self.conn.execute(
            "SELECT guess_year FROM guessyear_guesses WHERE round_id=? AND user_id=?",
            (int(round_id), str(user_id)),
        )
        existing = await cur.fetchone()
        already = int(existing[0]) if existing is not None else None

        if already is not None and policy == "first":
            return True, already

        if policy == "latest":
            q = """
            INSERT INTO guessyear_guesses (round_id, user_id, guess_year, guessed_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(round_id, user_id) DO UPDATE SET
              guess_year=excluded.guess_year,
              guessed_at=excluded.guessed_at
            """
            await self.conn.execute(q, (int(round_id), str(user_id), int(guess_year), int(guessed_at)))
        else:
            # first
            await self.conn.execute(
                "INSERT OR IGNORE INTO guessyear_guesses (round_id, user_id, guess_year, guessed_at) VALUES (?, ?, ?, ?)",
                (int(round_id), str(user_id), int(guess_year), int(guessed_at)),
            )

        await self.conn.commit()
        return True, already

    async def guessyear_list_guesses(self, round_id: int):
        q = """
        SELECT round_id, user_id, guess_year, guessed_at
        FROM guessyear_guesses
        WHERE round_id=?
        """
        cur = await self.conn.execute(q, (int(round_id),))
        rows = await cur.fetchall()
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in rows]

    # --- optional stats ---
    async def guessyear_stats_record_play(self, guild_id: int, user_ids: list[int]) -> None:
        now = int(time.time())
        for uid in set(user_ids):
            await self.conn.execute(
                """
                INSERT INTO guessyear_stats (guild_id, user_id, wins, plays, exact_hits, current_streak,
                    best_streak, total_distance, duel_wins, duel_losses, xp, last_played_at)
                VALUES (?, ?, 0, 1, 0, 0, 0, 0, 0, 0, 0, ?)
                ON CONFLICT(guild_id, user_id) DO UPDATE SET
                  plays = plays + 1,
                  last_played_at = excluded.last_played_at
                """,
                (str(guild_id), str(uid), now),
            )
        await self.conn.commit()

    async def guessyear_stats_record_win(self, guild_id: int, user_id: int) -> None:
        now = int(time.time())
        await self.conn.execute(
            """
            INSERT INTO guessyear_stats (guild_id, user_id, wins, plays, exact_hits, current_streak,
                best_streak, total_distance, duel_wins, duel_losses, xp, last_played_at, weekly_wins)
            VALUES (?, ?, 1, 0, 0, 1, 1, 0, 0, 0, 0, ?, 1)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
              wins = wins + 1,
              weekly_wins = weekly_wins + 1,
              last_played_at = excluded.last_played_at
            """,
            (str(guild_id), str(user_id), now),
        )
        await self.conn.commit()

    async def guessyear_stats_get_top(self, guild_id: int, limit: int = 10) -> list[dict[str, Any]]:
        """Return top GuessYear stats rows for a guild.

        Ordering favors wins, then plays, then recency.
        """
        q = """
        SELECT user_id, wins, plays, exact_hits, current_streak, best_streak,
               total_distance, duel_wins, duel_losses, xp, last_played_at
        FROM guessyear_stats
        WHERE guild_id=?
        ORDER BY wins DESC, plays DESC, last_played_at DESC
        LIMIT ?
        """
        cur = await self.conn.execute(q, (str(guild_id), int(limit)))
        rows = await cur.fetchall()
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in rows]

    async def guessyear_stats_get_user(self, guild_id: int, user_id: int) -> Optional[dict[str, Any]]:
        """Return a single user's GuessYear stats plus rank + total.

        Uses window functions (available in modern SQLite).
        """
        q = """
        WITH ranked AS (
          SELECT
            user_id,
            wins,
            plays,
            exact_hits,
            current_streak,
            best_streak,
            total_distance,
            duel_wins,
            duel_losses,
            xp,
            last_played_at,
            daily_streak,
            weekly_xp,
            weekly_wins,
            RANK() OVER (ORDER BY wins DESC, plays DESC, last_played_at DESC) AS rank,
            COUNT(*) OVER () AS total
          FROM guessyear_stats
          WHERE guild_id=?
        )
        SELECT user_id, wins, plays, exact_hits, current_streak, best_streak,
               total_distance, duel_wins, duel_losses, xp, last_played_at,
               daily_streak, weekly_xp, weekly_wins, rank, total
        FROM ranked
        WHERE user_id=?
        """
        cur = await self.conn.execute(q, (str(guild_id), str(user_id)))
        row = await cur.fetchone()
        if not row:
            return None
        cols = [c[0] for c in cur.description]
        return dict(zip(cols, row))

    async def guessyear_try_end_round(self, round_id: int) -> bool:
        """
        Returns True only for the first caller that successfully ends the round.
        All later callers get False (prevents duplicate end messages).
        """
        async with self._lock:
            cur = await self._conn.execute(
                """
                UPDATE guessyear_rounds
                SET status='ended'
                WHERE round_id=? AND status='active'
                """,
                (int(round_id),),
            )
            await self._conn.commit()
            return (cur.rowcount or 0) > 0

    # --- category persistence ---

    async def guessyear_get_channel_categories(self, guild_id: int, channel_id: int) -> Optional[str]:
        cur = await self.conn.execute(
            "SELECT categories_json FROM guessyear_channel_categories WHERE guild_id=? AND channel_id=?",
            (str(guild_id), str(channel_id)),
        )
        row = await cur.fetchone()
        return str(row[0]) if row else None

    async def guessyear_set_channel_categories(self, guild_id: int, channel_id: int, categories_json: str) -> None:
        await self.conn.execute(
            """
            INSERT INTO guessyear_channel_categories (guild_id, channel_id, categories_json)
            VALUES (?, ?, ?)
            ON CONFLICT(guild_id, channel_id) DO UPDATE SET categories_json=excluded.categories_json
            """,
            (str(guild_id), str(channel_id), categories_json),
        )
        await self.conn.commit()

    async def guessyear_delete_channel_categories(self, guild_id: int, channel_id: int) -> None:
        await self.conn.execute(
            "DELETE FROM guessyear_channel_categories WHERE guild_id=? AND channel_id=?",
            (str(guild_id), str(channel_id)),
        )
        await self.conn.commit()

    async def guessyear_load_all_channel_categories(self) -> list[dict[str, Any]]:
        cur = await self.conn.execute("SELECT guild_id, channel_id, categories_json FROM guessyear_channel_categories")
        rows = await cur.fetchall()
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in rows]

    # --- extended stats ---

    async def guessyear_stats_record_exact_hit(self, guild_id: int, user_id: int) -> None:
        await self.conn.execute(
            """
            UPDATE guessyear_stats SET exact_hits = exact_hits + 1
            WHERE guild_id=? AND user_id=?
            """,
            (str(guild_id), str(user_id)),
        )
        await self.conn.commit()

    async def guessyear_stats_record_distance(self, guild_id: int, user_id: int, distance: int) -> None:
        await self.conn.execute(
            """
            UPDATE guessyear_stats SET total_distance = total_distance + ?
            WHERE guild_id=? AND user_id=?
            """,
            (int(distance), str(guild_id), str(user_id)),
        )
        await self.conn.commit()

    async def guessyear_stats_update_streak(self, guild_id: int, user_id: int, won: bool) -> None:
        if won:
            await self.conn.execute(
                """
                UPDATE guessyear_stats
                SET current_streak = current_streak + 1,
                    best_streak = MAX(best_streak, current_streak + 1)
                WHERE guild_id=? AND user_id=?
                """,
                (str(guild_id), str(user_id)),
            )
        else:
            await self.conn.execute(
                "UPDATE guessyear_stats SET current_streak = 0 WHERE guild_id=? AND user_id=?",
                (str(guild_id), str(user_id)),
            )
        await self.conn.commit()

    async def guessyear_stats_record_duel_result(self, guild_id: int, winner_id: int, loser_id: int) -> None:
        now = int(time.time())
        for uid, w, l in [(winner_id, 1, 0), (loser_id, 0, 1)]:
            await self.conn.execute(
                """
                INSERT INTO guessyear_stats (guild_id, user_id, wins, plays, exact_hits, current_streak,
                    best_streak, total_distance, duel_wins, duel_losses, xp, last_played_at)
                VALUES (?, ?, 0, 0, 0, 0, 0, 0, ?, ?, 0, ?)
                ON CONFLICT(guild_id, user_id) DO UPDATE SET
                  duel_wins = duel_wins + ?,
                  duel_losses = duel_losses + ?,
                  last_played_at = excluded.last_played_at
                """,
                (str(guild_id), str(uid), w, l, now, w, l),
            )
        await self.conn.commit()

    async def guessyear_stats_add_xp(self, guild_id: int, user_id: int, amount: int) -> int:
        now = int(time.time())
        await self.conn.execute(
            """
            INSERT INTO guessyear_stats (guild_id, user_id, wins, plays, exact_hits, current_streak,
                best_streak, total_distance, duel_wins, duel_losses, xp, last_played_at, weekly_xp)
            VALUES (?, ?, 0, 0, 0, 0, 0, 0, 0, 0, ?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
              xp = xp + ?,
              weekly_xp = weekly_xp + ?,
              last_played_at = excluded.last_played_at
            """,
            (str(guild_id), str(user_id), int(amount), now, int(amount), int(amount), int(amount)),
        )
        await self.conn.commit()
        cur = await self.conn.execute(
            "SELECT xp FROM guessyear_stats WHERE guild_id=? AND user_id=?",
            (str(guild_id), str(user_id)),
        )
        row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def guessyear_stats_get_last_played_bulk(self, guild_id: int, user_ids: list[int]) -> dict[int, int]:
        if not user_ids:
            return {}
        placeholders = ",".join("?" for _ in user_ids)
        q = f"SELECT user_id, last_played_at FROM guessyear_stats WHERE guild_id=? AND user_id IN ({placeholders})"
        cur = await self.conn.execute(q, (str(guild_id), *[str(u) for u in user_ids]))
        rows = await cur.fetchall()
        return {int(r[0]): int(r[1]) for r in rows}

    async def guessyear_stats_touch_daily_streak(self, guild_id: int, user_id: int, today_key: str, yesterday_key: str) -> int:
        """Advance (or reset) a user's daily-play streak. Returns the streak after this call."""
        cur = await self.conn.execute(
            "SELECT daily_streak, daily_streak_date FROM guessyear_stats WHERE guild_id=? AND user_id=?",
            (str(guild_id), str(user_id)),
        )
        row = await cur.fetchone()
        prev_streak = int(row[0]) if row else 0
        prev_date = str(row[1]) if row else ""

        if prev_date == today_key:
            return prev_streak
        new_streak = prev_streak + 1 if prev_date == yesterday_key else 1

        await self.conn.execute(
            """
            INSERT INTO guessyear_stats (guild_id, user_id, wins, plays, exact_hits, current_streak,
                best_streak, total_distance, duel_wins, duel_losses, xp, last_played_at, daily_streak, daily_streak_date)
            VALUES (?, ?, 0, 0, 0, 0, 0, 0, 0, 0, 0, ?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
              daily_streak = ?,
              daily_streak_date = ?
            """,
            (str(guild_id), str(user_id), int(time.time()), new_streak, today_key, new_streak, today_key),
        )
        await self.conn.commit()
        return new_streak

    async def guessyear_stats_streak_at_risk(self, guild_id: int, yesterday_key: str) -> list[dict[str, Any]]:
        """Users whose daily streak is still alive (last played yesterday) but who haven't played today yet."""
        cur = await self.conn.execute(
            """
            SELECT user_id, daily_streak FROM guessyear_stats
            WHERE guild_id=? AND daily_streak_date=? AND daily_streak >= 2
            """,
            (str(guild_id), yesterday_key),
        )
        rows = await cur.fetchall()
        return [{"user_id": str(r[0]), "daily_streak": int(r[1])} for r in rows]

    async def guessyear_weekly_league_top(self, guild_id: int, limit: int = 3) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            """
            SELECT user_id, weekly_xp, weekly_wins FROM guessyear_stats
            WHERE guild_id=? AND weekly_xp > 0
            ORDER BY weekly_xp DESC
            LIMIT ?
            """,
            (str(guild_id), int(limit)),
        )
        rows = await cur.fetchall()
        return [{"user_id": str(r[0]), "weekly_xp": int(r[1]), "weekly_wins": int(r[2])} for r in rows]

    async def guessyear_weekly_league_reset(self, guild_id: int) -> None:
        await self.conn.execute(
            "UPDATE guessyear_stats SET weekly_xp=0, weekly_wins=0 WHERE guild_id=?",
            (str(guild_id),),
        )
        await self.conn.commit()

    async def guessyear_count_ended_rounds(self, guild_id: int) -> int:
        cur = await self.conn.execute(
            "SELECT COUNT(*) FROM guessyear_rounds WHERE guild_id=? AND status='ended'",
            (str(guild_id),),
        )
        row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def guessyear_onthisday_guess(self, guild_id: int, user_id: int, month_day: str) -> Optional[dict[str, Any]]:
        cur = await self.conn.execute(
            """
            SELECT g.guess_year, g.guessed_at, r.correct_year, r.event_id
            FROM guessyear_guesses g
            JOIN guessyear_rounds r ON g.round_id = r.round_id
            WHERE r.guild_id=? AND g.user_id=? AND strftime('%m-%d', g.guessed_at, 'unixepoch') = ?
            ORDER BY g.guessed_at ASC
            LIMIT 1
            """,
            (str(guild_id), str(user_id), month_day),
        )
        row = await cur.fetchone()
        if not row:
            return None
        return {
            "guess_year": int(row[0]),
            "guessed_at": int(row[1]),
            "correct_year": int(row[2]),
            "event_id": str(row[3]),
        }

    # --- referrals ---

    async def guessyear_referral_record(self, guild_id: int, invited_user_id: int, inviter_user_id: int) -> bool:
        cur = await self.conn.execute(
            """
            INSERT OR IGNORE INTO guessyear_referrals (guild_id, invited_user_id, inviter_user_id, joined_at, rewarded)
            VALUES (?, ?, ?, ?, 0)
            """,
            (str(guild_id), str(invited_user_id), str(inviter_user_id), int(time.time())),
        )
        await self.conn.commit()
        return (cur.rowcount or 0) > 0

    async def guessyear_referral_get_unrewarded(self, guild_id: int, invited_user_id: int) -> Optional[int]:
        cur = await self.conn.execute(
            "SELECT inviter_user_id FROM guessyear_referrals WHERE guild_id=? AND invited_user_id=? AND rewarded=0",
            (str(guild_id), str(invited_user_id)),
        )
        row = await cur.fetchone()
        return int(row[0]) if row else None

    async def guessyear_referral_mark_rewarded(self, guild_id: int, invited_user_id: int) -> None:
        await self.conn.execute(
            "UPDATE guessyear_referrals SET rewarded=1 WHERE guild_id=? AND invited_user_id=?",
            (str(guild_id), str(invited_user_id)),
        )
        await self.conn.commit()

    # --- bot-wide DM opt-out (applies to any cog's proactive DMs) ---

    async def dm_opted_out(self, user_id: int) -> bool:
        cur = await self.conn.execute(
            "SELECT opted_out FROM bot_dm_optout WHERE user_id=?",
            (str(user_id),),
        )
        row = await cur.fetchone()
        return bool(row and int(row[0]) == 1)

    async def set_dm_optout(self, user_id: int, opted_out: bool) -> None:
        await self.conn.execute(
            """
            INSERT INTO bot_dm_optout (user_id, opted_out, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET opted_out=excluded.opted_out, updated_at=excluded.updated_at
            """,
            (str(user_id), 1 if opted_out else 0, int(time.time())),
        )
        await self.conn.commit()

    async def guessyear_record_duel_matchup(self, guild_id: int, winner_id: int, loser_id: int) -> None:
        a, b = sorted([str(winner_id), str(loser_id)])
        win_col = "wins_a" if a == str(winner_id) else "wins_b"
        await self.conn.execute(
            f"""
            INSERT INTO guessyear_duel_matchups (guild_id, user_a, user_b, wins_a, wins_b)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, user_a, user_b) DO UPDATE SET
              {win_col} = {win_col} + 1
            """,
            (str(guild_id), a, b, 1 if win_col == "wins_a" else 0, 1 if win_col == "wins_b" else 0),
        )
        await self.conn.commit()

    async def guessyear_get_duel_matchup(self, guild_id: int, user1: int, user2: int) -> tuple[int, int]:
        a, b = sorted([str(user1), str(user2)])
        cur = await self.conn.execute(
            "SELECT wins_a, wins_b FROM guessyear_duel_matchups WHERE guild_id=? AND user_a=? AND user_b=?",
            (str(guild_id), a, b),
        )
        row = await cur.fetchone()
        if not row:
            return (0, 0)
        wa, wb = int(row[0]), int(row[1])
        if a == str(user1):
            return (wa, wb)
        return (wb, wa)

    async def guessyear_get_achievements(self, guild_id: int, user_id: int) -> set:
        cur = await self.conn.execute(
            "SELECT achievement_key FROM guessyear_achievements WHERE guild_id=? AND user_id=?",
            (str(guild_id), str(user_id)),
        )
        rows = await cur.fetchall()
        return {str(r[0]) for r in rows}

    async def guessyear_grant_achievement(self, guild_id: int, user_id: int, key: str) -> bool:
        now = int(time.time())
        try:
            await self.conn.execute(
                "INSERT INTO guessyear_achievements (guild_id, user_id, achievement_key, earned_at) VALUES (?, ?, ?, ?)",
                (str(guild_id), str(user_id), key, now),
            )
            await self.conn.commit()
            return True
        except Exception:
            return False

    async def guessyear_daily_get(self, guild_id: int, date_key: str) -> Optional[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT event_id, correct_year, message_id FROM guessyear_daily WHERE guild_id=? AND date_key=?",
            (str(guild_id), date_key),
        )
        row = await cur.fetchone()
        if not row:
            return None
        return {"event_id": str(row[0]), "correct_year": int(row[1]), "message_id": row[2]}

    async def guessyear_daily_create(self, guild_id: int, date_key: str, event_id: str, correct_year: int, message_id: Optional[str] = None) -> None:
        await self.conn.execute(
            "INSERT OR IGNORE INTO guessyear_daily (guild_id, date_key, event_id, correct_year, message_id) VALUES (?, ?, ?, ?, ?)",
            (str(guild_id), date_key, event_id, correct_year, message_id),
        )
        await self.conn.commit()

    async def guessyear_daily_set_message(self, guild_id: int, date_key: str, message_id: str) -> None:
        await self.conn.execute(
            "UPDATE guessyear_daily SET message_id=? WHERE guild_id=? AND date_key=?",
            (message_id, str(guild_id), date_key),
        )
        await self.conn.commit()

    async def guessyear_daily_guess(self, guild_id: int, date_key: str, user_id: int, guess_year: int) -> bool:
        now = int(time.time())
        try:
            await self.conn.execute(
                "INSERT INTO guessyear_daily_guesses (guild_id, date_key, user_id, guess_year, guessed_at) VALUES (?, ?, ?, ?, ?)",
                (str(guild_id), date_key, str(user_id), guess_year, now),
            )
            await self.conn.commit()
            return True
        except Exception:
            return False

    async def guessyear_daily_leaderboard(self, guild_id: int, date_key: str) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            """
            SELECT user_id, guess_year, guessed_at
            FROM guessyear_daily_guesses
            WHERE guild_id=? AND date_key=?
            ORDER BY guessed_at ASC
            """,
            (str(guild_id), date_key),
        )
        rows = await cur.fetchall()
        return [{"user_id": str(r[0]), "guess_year": int(r[1]), "guessed_at": int(r[2])} for r in rows]

    async def guessyear_weekly_server_stats(self, guild_id: int, since: int) -> dict[str, Any]:
        cur = await self.conn.execute(
            "SELECT COUNT(*) FROM guessyear_rounds WHERE guild_id=? AND started_at>=? AND status='ended'",
            (str(guild_id), since),
        )
        total_rounds = int((await cur.fetchone())[0])

        cur = await self.conn.execute(
            """
            SELECT g.user_id, COUNT(*) as cnt
            FROM guessyear_guesses g
            JOIN guessyear_rounds r ON g.round_id = r.round_id
            WHERE r.guild_id=? AND r.started_at>=?
            GROUP BY g.user_id
            ORDER BY cnt DESC
            """,
            (str(guild_id), since),
        )
        participation = [{"user_id": str(r[0]), "guesses": int(r[1])} for r in await cur.fetchall()]

        cur = await self.conn.execute(
            """
            SELECT user_id, wins, plays, exact_hits, best_streak, xp
            FROM guessyear_stats
            WHERE guild_id=? AND last_played_at>=?
            ORDER BY wins DESC, plays DESC
            """,
            (str(guild_id), since),
        )
        cols = [c[0] for c in cur.description]
        active_players = [dict(zip(cols, r)) for r in await cur.fetchall()]

        cur = await self.conn.execute(
            """
            SELECT g.user_id, g.guess_year, r.correct_year,
                   ABS(g.guess_year - r.correct_year) AS distance,
                   r.event_id
            FROM guessyear_guesses g
            JOIN guessyear_rounds r ON g.round_id = r.round_id
            WHERE r.guild_id=? AND r.started_at>=? AND r.status='ended'
            ORDER BY distance ASC, g.guessed_at ASC
            LIMIT 1
            """,
            (str(guild_id), since),
        )
        closest_row = await cur.fetchone()
        closest_guess = None
        if closest_row:
            closest_guess = {
                "user_id": str(closest_row[0]),
                "guess_year": int(closest_row[1]),
                "correct_year": int(closest_row[2]),
                "distance": int(closest_row[3]),
                "event_id": str(closest_row[4]),
            }

        return {
            "total_rounds": total_rounds,
            "active_players": active_players,
            "participation": participation,
            "closest_guess": closest_guess,
        }

    async def guessyear_personal_bests(self, guild_id: int, user_id: int) -> dict[str, Any]:
        cur = await self.conn.execute(
            """
            SELECT wins, plays, exact_hits, best_streak, total_distance, xp
            FROM guessyear_stats
            WHERE guild_id=? AND user_id=?
            """,
            (str(guild_id), str(user_id)),
        )
        row = await cur.fetchone()
        if not row:
            return {}

        cur2 = await self.conn.execute(
            """
            SELECT MIN(ABS(g.guess_year - r.correct_year)) AS best_distance,
                   COUNT(CASE WHEN g.guess_year = r.correct_year THEN 1 END) AS lifetime_exact
            FROM guessyear_guesses g
            JOIN guessyear_rounds r ON g.round_id = r.round_id
            WHERE r.guild_id=? AND g.user_id=? AND r.status='ended'
            """,
            (str(guild_id), str(user_id)),
        )
        agg = await cur2.fetchone()

        return {
            "wins": int(row[0]),
            "plays": int(row[1]),
            "exact_hits": int(row[2]),
            "best_streak": int(row[3]),
            "total_distance": int(row[4]),
            "xp": int(row[5]),
            "best_distance": int(agg[0]) if agg and agg[0] is not None else None,
            "lifetime_exact": int(agg[1]) if agg else 0,
        }

    async def guessyear_wall_of_fame(self, guild_id: int) -> dict[str, Any]:
        results: dict[str, Any] = {}
        cur = await self.conn.execute(
            "SELECT user_id, best_streak FROM guessyear_stats WHERE guild_id=? ORDER BY best_streak DESC LIMIT 1",
            (str(guild_id),),
        )
        row = await cur.fetchone()
        results["best_streak"] = {"user_id": str(row[0]), "value": int(row[1])} if row and row[1] else None

        cur = await self.conn.execute(
            "SELECT user_id, exact_hits FROM guessyear_stats WHERE guild_id=? ORDER BY exact_hits DESC LIMIT 1",
            (str(guild_id),),
        )
        row = await cur.fetchone()
        results["most_exact"] = {"user_id": str(row[0]), "value": int(row[1])} if row and row[1] else None

        cur = await self.conn.execute(
            "SELECT user_id, CAST(total_distance AS REAL) / MAX(plays, 1) AS avg_dist FROM guessyear_stats WHERE guild_id=? AND plays >= 10 ORDER BY avg_dist ASC LIMIT 1",
            (str(guild_id),),
        )
        row = await cur.fetchone()
        results["best_avg_distance"] = {"user_id": str(row[0]), "value": round(float(row[1]), 1)} if row else None

        cur = await self.conn.execute(
            "SELECT user_id, xp FROM guessyear_stats WHERE guild_id=? ORDER BY xp DESC LIMIT 1",
            (str(guild_id),),
        )
        row = await cur.fetchone()
        results["highest_xp"] = {"user_id": str(row[0]), "value": int(row[1])} if row and row[1] else None

        cur = await self.conn.execute(
            "SELECT user_id, duel_wins FROM guessyear_stats WHERE guild_id=? ORDER BY duel_wins DESC LIMIT 1",
            (str(guild_id),),
        )
        row = await cur.fetchone()
        results["most_duel_wins"] = {"user_id": str(row[0]), "value": int(row[1])} if row and row[1] else None

        return results

    async def guessyear_add_gg(self, guild_id: int, from_user_id: int, to_user_id: int) -> bool:
        try:
            await self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS guessyear_gg (
                  guild_id TEXT NOT NULL,
                  from_user_id TEXT NOT NULL,
                  to_user_id TEXT NOT NULL,
                  given_at INTEGER NOT NULL,
                  PRIMARY KEY (guild_id, from_user_id, to_user_id, given_at)
                )
                """,
            )
            await self.conn.execute(
                "INSERT INTO guessyear_gg (guild_id, from_user_id, to_user_id, given_at) VALUES (?, ?, ?, ?)",
                (str(guild_id), str(from_user_id), str(to_user_id), int(__import__("time").time())),
            )
            await self.conn.commit()
            return True
        except Exception:
            return False

    async def guessyear_gg_count(self, guild_id: int, user_id: int) -> int:
        try:
            await self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS guessyear_gg (
                  guild_id TEXT NOT NULL,
                  from_user_id TEXT NOT NULL,
                  to_user_id TEXT NOT NULL,
                  given_at INTEGER NOT NULL,
                  PRIMARY KEY (guild_id, from_user_id, to_user_id, given_at)
                )
                """,
            )
            cur = await self.conn.execute(
                "SELECT COUNT(*) FROM guessyear_gg WHERE guild_id=? AND to_user_id=?",
                (str(guild_id), str(user_id)),
            )
            row = await cur.fetchone()
            return int(row[0]) if row else 0
        except Exception:
            return 0

    async def guessyear_compare_users(self, guild_id: int, user1_id: int, user2_id: int) -> dict[str, Any]:
        stats: dict[str, Any] = {}
        for label, uid in [("user1", user1_id), ("user2", user2_id)]:
            cur = await self.conn.execute(
                "SELECT wins, plays, exact_hits, best_streak, total_distance, xp, duel_wins, duel_losses FROM guessyear_stats WHERE guild_id=? AND user_id=?",
                (str(guild_id), str(uid)),
            )
            row = await cur.fetchone()
            if row:
                stats[label] = {
                    "wins": int(row[0]), "plays": int(row[1]), "exact_hits": int(row[2]),
                    "best_streak": int(row[3]), "total_distance": int(row[4]), "xp": int(row[5]),
                    "duel_wins": int(row[6]), "duel_losses": int(row[7]),
                    "avg_distance": round(float(row[4]) / max(int(row[1]), 1), 1),
                }
            else:
                stats[label] = None
        return stats

    async def guessyear_user_avg_distance(self, guild_id: int, user_id: int) -> float | None:
        cur = await self.conn.execute(
            "SELECT total_distance, plays FROM guessyear_stats WHERE guild_id=? AND user_id=?",
            (str(guild_id), str(user_id)),
        )
        row = await cur.fetchone()
        if row and int(row[1]) >= 5:
            return float(int(row[0])) / max(int(row[1]), 1)
        return None

    # --------------------------
    # Book source submissions (/submit)
    # --------------------------

    async def source_submission_create(
        self,
        *,
        guild_id: int,
        user_id: int,
        title: str,
        authors: str,
        publisher: str,
        year: int,
        original_year: Optional[int],
        era: str,
        topic: str,
        secondary_topic: Optional[str],
        covers: str,
        type: str,
        link: Optional[str],
        filename_author: str,
        filename_short_title: str,
        file_ext: Optional[str],
    ) -> int:
        ts = now_ts()
        async with self._lock:
            cur = await self._conn.execute(
                """
                INSERT INTO source_submissions(
                  guild_id, user_id, title, authors, publisher, year, original_year,
                  era, topic, secondary_topic, covers, type, link,
                  filename_author, filename_short_title, file_ext,
                  status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    str(guild_id), str(user_id), title, authors, publisher, int(year),
                    int(original_year) if original_year is not None else None,
                    era, topic, secondary_topic, covers, type, link,
                    filename_author, filename_short_title, file_ext,
                    ts,
                ),
            )
            await self._conn.commit()
            return int(cur.lastrowid)

    async def source_submission_get(self, guild_id: int, sub_id: int) -> Optional[SourceSubmissionRow]:
        row = await self.fetchone(
            "SELECT * FROM source_submissions WHERE guild_id=? AND id=?",
            (str(guild_id), sub_id),
        )
        return SourceSubmissionRow(**dict(row)) if row else None

    async def source_submission_set_review_message(self, guild_id: int, sub_id: int, review_message_id: int) -> None:
        await self.execute(
            "UPDATE source_submissions SET review_message_id=? WHERE guild_id=? AND id=?",
            (str(review_message_id), str(guild_id), sub_id),
        )
        await self.commit()

    async def source_submission_count_pending(self, guild_id: int, user_id: int) -> int:
        row = await self.fetchone(
            "SELECT COUNT(*) FROM source_submissions WHERE guild_id=? AND user_id=? AND status IN ('pending','approving')",
            (str(guild_id), str(user_id)),
        )
        return int(row[0]) if row else 0

    async def source_submission_list_active(self, guild_id: int) -> list[aiosqlite.Row]:
        """Rows that count toward the duplicate-title check (not yet rejected)."""
        return await self.fetchall(
            "SELECT id, authors, title FROM source_submissions WHERE guild_id=? AND status IN ('pending','approving','approved')",
            (str(guild_id),),
        )

    async def source_submission_try_start_approval(self, guild_id: int, sub_id: int, reviewer_id: int) -> bool:
        """Atomically claim a pending submission for approval (pending -> approving)."""
        assert self._conn
        async with self._lock:
            await self._conn.execute("BEGIN IMMEDIATE;")
            row = await self.fetchone(
                "SELECT status FROM source_submissions WHERE guild_id=? AND id=?",
                (str(guild_id), sub_id),
            )
            if not row or row["status"] != "pending":
                await self._conn.execute("ROLLBACK;")
                return False
            await self._conn.execute(
                "UPDATE source_submissions SET status='approving', reviewer_id=? WHERE guild_id=? AND id=?",
                (str(reviewer_id), str(guild_id), sub_id),
            )
            await self._conn.commit()
            return True

    async def source_submission_revert_to_pending(self, guild_id: int, sub_id: int) -> None:
        """Undo a failed approval attempt (approving -> pending) so it can be retried."""
        await self.execute(
            "UPDATE source_submissions SET status='pending', reviewer_id=NULL WHERE guild_id=? AND id=? AND status='approving'",
            (str(guild_id), sub_id),
        )
        await self.commit()

    async def source_submission_mark_approved(
        self, guild_id: int, sub_id: int, *, reviewer_id: int, forum_thread_id: int, forum_message_id: int
    ) -> None:
        ts = now_ts()
        await self.execute(
            """
            UPDATE source_submissions
            SET status='approved', reviewer_id=?, forum_thread_id=?, forum_message_id=?, decided_at=?
            WHERE guild_id=? AND id=? AND status='approving'
            """,
            (str(reviewer_id), str(forum_thread_id), str(forum_message_id), ts, str(guild_id), sub_id),
        )
        await self.commit()

    async def source_submission_try_reject(self, guild_id: int, sub_id: int, reviewer_id: int, reason: str) -> bool:
        """Atomically reject a pending submission (pending -> rejected)."""
        assert self._conn
        async with self._lock:
            await self._conn.execute("BEGIN IMMEDIATE;")
            row = await self.fetchone(
                "SELECT status FROM source_submissions WHERE guild_id=? AND id=?",
                (str(guild_id), sub_id),
            )
            if not row or row["status"] != "pending":
                await self._conn.execute("ROLLBACK;")
                return False
            ts = now_ts()
            await self._conn.execute(
                """
                UPDATE source_submissions
                SET status='rejected', reviewer_id=?, reject_reason=?, decided_at=?
                WHERE guild_id=? AND id=?
                """,
                (str(reviewer_id), reason, ts, str(guild_id), sub_id),
            )
            await self._conn.commit()
            return True

    async def source_submission_update_filename(
        self, guild_id: int, sub_id: int, *, filename_author: str, filename_short_title: str
    ) -> None:
        await self.execute(
            "UPDATE source_submissions SET filename_author=?, filename_short_title=? WHERE guild_id=? AND id=?",
            (filename_author, filename_short_title, str(guild_id), sub_id),
        )
        await self.commit()

    async def source_submission_list_restorable(self, guild_id: int) -> list[SourceSubmissionRow]:
        """Pending submissions with a review message, for reattaching views after restart."""
        rows = await self.fetchall(
            "SELECT * FROM source_submissions WHERE guild_id=? AND status='pending' AND review_message_id IS NOT NULL",
            (str(guild_id),),
        )
        return [SourceSubmissionRow(**dict(r)) for r in rows]

    async def source_submission_cleanup_stuck_approving(self, guild_id: int) -> int:
        """Revert any submission left in 'approving' by a crash/restart mid-approval back to 'pending'."""
        assert self._conn
        cur = await self._conn.execute(
            "UPDATE source_submissions SET status='pending', reviewer_id=NULL WHERE guild_id=? AND status='approving'",
            (str(guild_id),),
        )
        await self._conn.commit()
        return cur.rowcount or 0

    # --------------------------
    # Time capsule (/timecapsule)
    # --------------------------

    async def time_capsule_create(self, *, guild_id: int, user_id: int, message: str, unlock_at: int) -> int:
        ts = now_ts()
        async with self._lock:
            cur = await self._conn.execute(
                """
                INSERT INTO time_capsule_entries(guild_id, user_id, message, created_at, unlock_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (str(guild_id), str(user_id), message, ts, int(unlock_at)),
            )
            await self._conn.commit()
            return int(cur.lastrowid)

    async def time_capsule_due(self, guild_id: int, now: int) -> list[aiosqlite.Row]:
        """Unrevealed entries whose unlock_at has passed."""
        return await self.fetchall(
            "SELECT * FROM time_capsule_entries WHERE guild_id=? AND revealed=0 AND unlock_at<=? ORDER BY created_at ASC",
            (str(guild_id), int(now)),
        )

    async def time_capsule_mark_revealed(self, entry_ids: list[int]) -> None:
        if not entry_ids:
            return
        ts = now_ts()
        placeholders = ",".join("?" for _ in entry_ids)
        await self.execute(
            f"UPDATE time_capsule_entries SET revealed=1, revealed_at=? WHERE id IN ({placeholders})",
            (ts, *entry_ids),
        )
        await self.commit()

    async def time_capsule_count_pending(self, guild_id: int, user_id: int) -> int:
        row = await self.fetchone(
            "SELECT COUNT(*) FROM time_capsule_entries WHERE guild_id=? AND user_id=? AND revealed=0",
            (str(guild_id), str(user_id)),
        )
        return int(row[0]) if row else 0

    # --------------------------
    # Candy event (/candy ...)
    #
    # Every balance change is a single conditional UPDATE (or one locked transaction),
    # so concurrent commands can never overspend or push a balance negative.
    # --------------------------

    async def candy_ensure(self, guild_id: int, user_id: int) -> None:
        async with self._lock:
            await self._conn.execute(
                "INSERT OR IGNORE INTO candy_users(guild_id, user_id, candy) VALUES (?, ?, ?)",
                (str(guild_id), str(user_id), CANDY_STARTING_BALANCE),
            )
            await self._conn.commit()

    async def candy_get(self, guild_id: int, user_id: int, *, create: bool = True) -> Optional[aiosqlite.Row]:
        """The user's account row. With create=False, None means "no account yet"."""
        if create:
            await self.candy_ensure(guild_id, user_id)
        return await self.fetchone(
            "SELECT * FROM candy_users WHERE guild_id=? AND user_id=?",
            (str(guild_id), str(user_id)),
        )

    async def candy_update(
        self,
        guild_id: int,
        user_id: int,
        *,
        candy: int = 0,
        gifts: int = 0,
        work_count: int = 0,
        gambling_count: int = 0,
        stolen_from: int = 0,
        stealing_attempts: int = 0,
        steals_won: int = 0,
        require_candy: int = 0,
    ) -> bool:
        """Add the given deltas to an account. False (and no change) if the balance is below require_candy."""
        await self.candy_ensure(guild_id, user_id)
        async with self._lock:
            cur = await self._conn.execute(
                """
                UPDATE candy_users
                SET candy = candy + ?, gifts_claimed = gifts_claimed + ?, work_count = work_count + ?,
                    gambling_count = gambling_count + ?, stolen_from = stolen_from + ?,
                    stealing_attempts = stealing_attempts + ?, steals_won = steals_won + ?
                WHERE guild_id=? AND user_id=? AND candy >= ?
                """,
                (candy, gifts, work_count, gambling_count, stolen_from, stealing_attempts, steals_won,
                 str(guild_id), str(user_id), int(require_candy)),
            )
            await self._conn.commit()
            return cur.rowcount > 0

    async def candy_grant_many(self, guild_id: int, user_ids: list[int], amount: int) -> None:
        """Add `amount` to each account (opening any that don't exist yet) in one commit: all of them or none."""
        async with self._lock:
            try:
                for uid in user_ids:
                    await self._conn.execute(
                        "INSERT OR IGNORE INTO candy_users(guild_id, user_id, candy) VALUES (?, ?, ?)",
                        (str(guild_id), str(uid), CANDY_STARTING_BALANCE),
                    )
                    await self._conn.execute(
                        "UPDATE candy_users SET candy = candy + ? WHERE guild_id=? AND user_id=?",
                        (int(amount), str(guild_id), str(uid)),
                    )
                await self._conn.commit()
            except BaseException:
                await self._conn.rollback()
                raise

    async def candy_flip_settle(
        self,
        guild_id: int,
        user_id: int,
        *,
        amount: int,
        won: bool,
        win_multiple: int,
        day: int,
        pool_per_mult: int,
        bonus_pct: int,
    ) -> Optional[tuple[int, int]]:
        """Settle one coinflip, including the daily "lucky bonus". Returns (bonus, lucky_wagered), or None if
        the player can't cover the bet.

        Each UTC `day`, the first `pool_per_mult * multiplier` candy a player wagers is "lucky": a win on that part
        pays an extra `bonus_pct`% of it. The pool is consumed by wagers whether they win or lose, and checked and
        spent in the same transaction as the bet, so concurrent flips can never draw more than one pool a day.
        A win pays amount * win_multiple (1 normally, more on a jackpot) plus the bonus; a loss costs the bet.
        """
        await self.candy_ensure(guild_id, user_id)
        g, u = str(guild_id), str(user_id)
        async with self._lock:
            async with self._conn.execute(
                "SELECT candy, multiplier, flip_bonus_day, flip_bonus_used FROM candy_users WHERE guild_id=? AND user_id=?",
                (g, u),
            ) as cur:
                row = await cur.fetchone()
            if row["candy"] < amount:
                return None
            used = row["flip_bonus_used"] if row["flip_bonus_day"] == day else 0
            lucky = max(0, min(amount, pool_per_mult * row["multiplier"] - used))
            bonus = lucky * bonus_pct // 100 if won else 0
            net = amount * win_multiple + bonus if won else -amount
            await self._conn.execute(
                "UPDATE candy_users SET candy = candy + ?, gambling_count = gambling_count + 1, "
                "flip_bonus_day = ?, flip_bonus_used = ?, coinflip_net = coinflip_net + ?, "
                "coinflip_wins = coinflip_wins + ?, coinflip_jackpots = coinflip_jackpots + ? "
                "WHERE guild_id=? AND user_id=?",
                (net, day, used + lucky, net, int(won), int(won and win_multiple > 1), g, u),
            )
            await self._conn.commit()
            return bonus, lucky

    async def candy_play(self, guild_id: int, user_id: int, *, stake: int, payout: int) -> Optional[int]:
        """Settle one instant game (/wheel) in a single step: take `stake`, give back `payout`. Returns the new
        balance, or None (and changes nothing) if the player can't cover the stake. Because the check and the change are
        one conditional UPDATE, two games started at once can never spend the same candy twice."""
        await self.candy_ensure(guild_id, user_id)
        g, u = str(guild_id), str(user_id)
        async with self._lock:
            cur = await self._conn.execute(
                "UPDATE candy_users SET candy = candy - ? + ?, gambling_count = gambling_count + 1, "
                "minigame_net = minigame_net + ? WHERE guild_id=? AND user_id=? AND candy >= ?",
                (stake, payout, payout - stake, g, u, stake),
            )
            if cur.rowcount != 1:
                await self._conn.rollback()
                return None
            async with self._conn.execute("SELECT candy FROM candy_users WHERE guild_id=? AND user_id=?", (g, u)) as c2:
                row = await c2.fetchone()
            await self._conn.commit()
            return int(row["candy"])

    # ---- the daily card ("Secret Hitler"): drop once a day, hold, spend to take half of another player's workers ----

    async def candy_secret_mark_drop(self, guild_id: int, day: int) -> bool:
        """Record that today's card has dropped. True only for the first caller of the day (so it can't drop twice)."""
        async with self._lock:
            cur = await self._conn.execute(
                "INSERT OR IGNORE INTO candy_secret_drops(guild_id, day) VALUES (?, ?)", (str(guild_id), int(day))
            )
            await self._conn.commit()
            return cur.rowcount == 1

    async def candy_secret_dropped(self, guild_id: int, day: int) -> bool:
        row = await self.fetchone("SELECT 1 FROM candy_secret_drops WHERE guild_id=? AND day=?", (str(guild_id), int(day)))
        return row is not None

    async def candy_secret_add(self, guild_id: int, user_id: int, n: int = 1, *, max_held: int = 1) -> bool:
        """Give a card unless the player already holds `max_held`. Returns whether it was given."""
        await self.candy_ensure(guild_id, user_id)
        async with self._lock:
            cur = await self._conn.execute(
                "UPDATE candy_users SET secret_cards = secret_cards + ? "
                "WHERE guild_id=? AND user_id=? AND secret_cards + ? <= ?",
                (n, str(guild_id), str(user_id), n, max_held),
            )
            await self._conn.commit()
            return cur.rowcount > 0

    async def candy_secret_use(
        self, guild_id: int, user_id: int, target_id: int, *, max_workers: int, now: int
    ) -> tuple[str, int, int]:
        """Spend one card to move HALF of the target's workers (rounded down, at least one) to the user, in one transaction.
        Returns (status, moved, target_left).

        Statuses: "ok", "no_card", "no_target" (no account), "shielded", "no_workers" (nothing to take), "repeat" (the user's
        last card also went to this target: it can't hit the same person twice in a row) or "full" (the user is at the
        `max_workers` ceiling). Anything but "ok" changes nothing and keeps the card."""
        await self.candy_ensure(guild_id, user_id)
        g, u, t = str(guild_id), str(user_id), str(target_id)
        async with self._lock:
            async def row(uid):
                async with self._conn.execute(
                    "SELECT worker_count, secret_cards, shield_until, secret_last_target FROM candy_users "
                    "WHERE guild_id=? AND user_id=?", (g, uid)
                ) as cur:
                    return await cur.fetchone()

            me, them = await row(u), await row(t)
            if me is None or me["secret_cards"] < 1:
                return "no_card", 0, 0
            if them is None:
                return "no_target", 0, 0
            if me["secret_last_target"] == t:
                return "repeat", 0, int(them["worker_count"])
            if them["shield_until"] > now:
                return "shielded", 0, int(them["worker_count"])
            if them["worker_count"] < 1:
                return "no_workers", 0, 0
            room = max_workers - int(me["worker_count"])
            if room < 1:
                return "full", 0, int(them["worker_count"])
            moved = min(room, max(1, int(them["worker_count"]) // 2))
            await self._conn.execute(
                "UPDATE candy_users SET worker_count = worker_count + ?, secret_cards = secret_cards - 1, "
                "secret_last_target = ? WHERE guild_id=? AND user_id=?", (moved, t, g, u),
            )
            await self._conn.execute(
                "UPDATE candy_users SET worker_count = worker_count - ?, stolen_from = stolen_from + 1 "
                "WHERE guild_id=? AND user_id=?", (moved, g, t),
            )
            await self._conn.commit()
            return "ok", moved, int(them["worker_count"]) - moved

    async def candy_transfer(self, guild_id: int, from_user: int, to_user: int, amount: int) -> bool:
        """Move candy between accounts atomically. False if the sender can't cover it."""
        await self.candy_ensure(guild_id, from_user)
        await self.candy_ensure(guild_id, to_user)
        async with self._lock:
            cur = await self._conn.execute(
                "UPDATE candy_users SET candy = candy - ? WHERE guild_id=? AND user_id=? AND candy >= ?",
                (amount, str(guild_id), str(from_user), amount),
            )
            if cur.rowcount == 0:
                await self._conn.rollback()
                return False
            await self._conn.execute(
                "UPDATE candy_users SET candy = candy + ? WHERE guild_id=? AND user_id=?",
                (amount, str(guild_id), str(to_user)),
            )
            await self._conn.commit()
            return True

    async def candy_claim_cooldown(self, guild_id: int, user_id: int, column: str, now: int, cooldown: int) -> bool:
        """Start a cooldown if it has elapsed. False if the user is still on cooldown."""
        if column not in ("last_work_ts", "last_daily_ts", "last_steal_ts"):
            raise ValueError(column)
        await self.candy_ensure(guild_id, user_id)
        async with self._lock:
            cur = await self._conn.execute(
                f"UPDATE candy_users SET {column}=? WHERE guild_id=? AND user_id=? AND ({column} IS NULL OR {column} <= ?)",
                (now, str(guild_id), str(user_id), now - cooldown),
            )
            await self._conn.commit()
            return cur.rowcount > 0

    async def candy_claim_daily(self, guild_id: int, user_id: int, now: int, *, cooldown: int, streak_window: int) -> Optional[int]:
        """Claim the daily reward. Returns the new streak length, or None if still on cooldown.

        Claiming again within `streak_window` seconds of the last claim extends the streak; waiting longer resets it to 1.
        """
        await self.candy_ensure(guild_id, user_id)
        async with self._lock:
            async with self._conn.execute(
                "SELECT last_daily_ts, daily_streak FROM candy_users WHERE guild_id=? AND user_id=?",
                (str(guild_id), str(user_id)),
            ) as cur:
                row = await cur.fetchone()
            last = row["last_daily_ts"]
            if last is not None and now - last < cooldown:
                return None
            streak = row["daily_streak"] + 1 if last is not None and now - last < streak_window else 1
            await self._conn.execute(
                "UPDATE candy_users SET last_daily_ts=?, daily_streak=?, best_streak=MAX(best_streak, ?) "
                "WHERE guild_id=? AND user_id=?",
                (now, streak, streak, str(guild_id), str(user_id)),
            )
            await self._conn.commit()
            return streak

    # ---- goals ----

    async def candy_goals_done(self, guild_id: int, user_id: int) -> set[str]:
        rows = await self.fetchall(
            "SELECT goal_id FROM candy_goals WHERE guild_id=? AND user_id=?", (str(guild_id), str(user_id))
        )
        return {r["goal_id"] for r in rows}

    async def candy_goal_award(self, guild_id: int, user_id: int, goal_id: str, reward: int) -> bool:
        """Mark a goal complete and pay its reward. True only for the call that completed it (never pays twice)."""
        await self.candy_ensure(guild_id, user_id)
        async with self._lock:
            cur = await self._conn.execute(
                "INSERT OR IGNORE INTO candy_goals(guild_id, user_id, goal_id, achieved_at) VALUES (?, ?, ?, ?)",
                (str(guild_id), str(user_id), goal_id, now_ts()),
            )
            if cur.rowcount == 0:
                return False
            await self._conn.execute(
                "UPDATE candy_users SET candy = candy + ? WHERE guild_id=? AND user_id=?",
                (reward, str(guild_id), str(user_id)),
            )
            await self._conn.commit()
            return True

    async def candy_upgrade(self, guild_id: int, user_id: int, *, base_cost: int, step_cost: int, max_multiplier: int) -> bool:
        """+1 multiplier for base_cost + step_cost * current multiplier."""
        await self.candy_ensure(guild_id, user_id)
        async with self._lock:
            cur = await self._conn.execute(
                """
                UPDATE candy_users
                SET candy = candy - (? + ? * multiplier), multiplier = multiplier + 1
                WHERE guild_id=? AND user_id=? AND multiplier < ? AND candy >= (? + ? * multiplier)
                """,
                (base_cost, step_cost, str(guild_id), str(user_id), max_multiplier, base_cost, step_cost),
            )
            await self._conn.commit()
            return cur.rowcount > 0

    async def candy_buy_workers(
        self, guild_id: int, user_id: int, *, number: int, base_cost: int, step_cost: int, max_workers: int, quad_div: int = 0
    ) -> bool:
        """Buy `number` workers at the escalating price (see candy_worker_cost).

        The price is computed in SQL from the worker count *at the moment of the UPDATE*, so two simultaneous
        purchases can't both be charged as if the other hadn't happened.
        """
        await self.candy_ensure(guild_id, user_id)
        cost_sql = "(? * ? + ? * (? * worker_count + ?) + (CASE WHEN ? > 0 THEN (" + _SQ_SQL + ") / ? ELSE 0 END))"
        cost_params = (number, base_cost, step_cost, number, number * (number - 1) // 2, quad_div, number, number, number, quad_div or 1)
        async with self._lock:
            cur = await self._conn.execute(
                f"""
                UPDATE candy_users SET candy = candy - {cost_sql}, worker_count = worker_count + ?
                WHERE guild_id=? AND user_id=? AND candy >= {cost_sql} AND worker_count + ? <= ?
                """,
                (*cost_params, number, str(guild_id), str(user_id), *cost_params, number, max_workers),
            )
            await self._conn.commit()
            return cur.rowcount > 0

    async def candy_buy_shield(
        self, guild_id: int, user_id: int, *, hours: int, now: int, base_per_hour: int, income_pct: int, worker_yield: int,
        cooldown_s: int,
    ) -> tuple[str, int]:
        """Buy a shield for `hours`. Returns (status, number):
          ("ok", cost)        bought: shield runs from now, and no new one can be bought until `cooldown_s` after it ends
          ("cooldown", until) a shield is active or still cooling down, until that time
          ("funds", cost)     can't afford it
        Price per hour is `base_per_hour` plus `income_pct`% of the hourly income from your workers (workers x multiplier x
        `worker_yield`), so it stays a real expense however rich you get. Checked and charged in one step under the lock."""
        await self.candy_ensure(guild_id, user_id)
        g, u = str(guild_id), str(user_id)
        async with self._lock:
            async with self._conn.execute(
                "SELECT candy, worker_count, multiplier, shield_until, shield_cooldown_until FROM candy_users "
                "WHERE guild_id=? AND user_id=?", (g, u),
            ) as cur:
                row = await cur.fetchone()
            until = max(int(row["shield_until"]), int(row["shield_cooldown_until"]))
            if until > now:
                return "cooldown", until
            per_hour = base_per_hour + int(row["worker_count"]) * int(row["multiplier"]) * worker_yield * income_pct // 100
            cost = hours * per_hour
            if int(row["candy"]) < cost:
                return "funds", cost
            ends = now + hours * 3600
            await self._conn.execute(
                "UPDATE candy_users SET candy = candy - ?, shield_until = ?, shield_cooldown_until = ? "
                "WHERE guild_id=? AND user_id=?", (cost, ends, ends + cooldown_s, g, u),
            )
            await self._conn.commit()
            return "ok", cost

    async def candy_clear_stealing_attempts(self, guild_id: int, user_id: int, *, cost: int) -> bool:
        await self.candy_ensure(guild_id, user_id)
        async with self._lock:
            cur = await self._conn.execute(
                "UPDATE candy_users SET candy = candy - ?, stealing_attempts = 0 WHERE guild_id=? AND user_id=? AND candy >= ?",
                (cost, str(guild_id), str(user_id), cost),
            )
            await self._conn.commit()
            return cur.rowcount > 0

    async def candy_pay_workers(self, yield_per_worker: int = 1, now: Optional[int] = None) -> int:
        """Hourly payout: each worker earns `yield_per_worker` x the owner's multiplier (x2 while a Golden Ticket is active).
        Returns accounts paid."""
        now = now_ts() if now is None else now
        async with self._lock:
            cur = await self._conn.execute(
                "UPDATE candy_users SET candy = candy + worker_count * multiplier * ? * (CASE WHEN golden_until > ? THEN 2 ELSE 1 END) "
                "WHERE worker_count > 0",
                (yield_per_worker, now),
            )
            await self._conn.commit()
            return cur.rowcount or 0

    # ---- golden ticket and mystery crates ----

    async def candy_golden_grant(self, guild_id: int, user_id: int, until: int) -> bool:
        """Start a Golden Ticket. False if the player already has one running (one at a time)."""
        await self.candy_ensure(guild_id, user_id)
        async with self._lock:
            cur = await self._conn.execute(
                "UPDATE candy_users SET golden_until=? WHERE guild_id=? AND user_id=? AND golden_until <= ?",
                (until, str(guild_id), str(user_id), now_ts()),
            )
            await self._conn.commit()
            return cur.rowcount > 0

    async def candy_crate_buy(self, guild_id: int, user_id: int, *, price: int, day: int, max_per_day: int) -> str:
        """Pay for one crate. "ok", "funds" (can't afford it) or "limit" (already opened max_per_day today)."""
        await self.candy_ensure(guild_id, user_id)
        async with self._lock:
            cur = await self._conn.execute(
                "UPDATE candy_users SET candy = candy - ?, "
                "crate_count = CASE WHEN crate_day = ? THEN crate_count + 1 ELSE 1 END, crate_day = ? "
                "WHERE guild_id=? AND user_id=? AND candy >= ? AND (crate_day != ? OR crate_count < ?)",
                (price, day, day, str(guild_id), str(user_id), price, day, max_per_day),
            )
            await self._conn.commit()
            if cur.rowcount > 0:
                return "ok"
            row = await (await self._conn.execute(
                "SELECT candy, crate_day, crate_count FROM candy_users WHERE guild_id=? AND user_id=?",
                (str(guild_id), str(user_id)),
            )).fetchone()
            return "limit" if row["crate_day"] == day and row["crate_count"] >= max_per_day else "funds"

    async def candy_grant_workers(self, guild_id: int, user_id: int, n: int, *, max_workers: int) -> None:
        await self.candy_ensure(guild_id, user_id)
        async with self._lock:
            await self._conn.execute(
                "UPDATE candy_users SET worker_count = MIN(?, worker_count + ?) WHERE guild_id=? AND user_id=?",
                (max_workers, n, str(guild_id), str(user_id)),
            )
            await self._conn.commit()

    # ---- pinata and candy jar ----

    async def candy_pinata_pay(self, guild_id: int, awards: dict[int, tuple[int, int]]) -> None:
        """Pay everyone who hit a pinata, in one commit. awards = {user_id: (candy, hits landed)}."""
        for user_id in awards:
            await self.candy_ensure(guild_id, user_id)
        async with self._lock:
            await self._conn.executemany(
                "UPDATE candy_users SET candy = candy + ?, pinata_hits = pinata_hits + ? WHERE guild_id=? AND user_id=?",
                [(candy, hits, str(guild_id), str(user_id)) for user_id, (candy, hits) in awards.items()],
            )
            await self._conn.commit()

    async def candy_jar_get(self, guild_id: int) -> tuple[int, int, int]:
        """(candy in the jar, Sugar Rush end time, times filled)."""
        row = await self.fetchone("SELECT amount, rush_until, fills FROM candy_jar WHERE guild_id=?", (str(guild_id),))
        return (int(row["amount"]), int(row["rush_until"]), int(row["fills"])) if row else (0, 0, 0)

    async def candy_jar_donate(
        self, guild_id: int, user_id: int, amount: int, *, goal: int, rush_seconds: int, now: int
    ) -> tuple[str, int, int, int]:
        """Move candy into the guild's jar. Returns (status, candy taken, candy now in the jar, Sugar Rush end).

        status is "funds" (nothing taken), "added", or "filled" (the jar emptied and a Sugar Rush started, or a running one
        got longer). Only what the jar still needs is taken, so overfilling costs nothing extra."""
        await self.candy_ensure(guild_id, user_id)
        async with self._lock:
            row = await (await self._conn.execute(
                "SELECT amount, rush_until, fills FROM candy_jar WHERE guild_id=?", (str(guild_id),)
            )).fetchone()
            held, rush_until, fills = (row["amount"], row["rush_until"], row["fills"]) if row else (0, 0, 0)
            given = min(amount, max(1, goal - held))
            cur = await self._conn.execute(
                "UPDATE candy_users SET candy = candy - ?, jar_given = jar_given + ? "
                "WHERE guild_id=? AND user_id=? AND candy >= ?",
                (given, given, str(guild_id), str(user_id), given),
            )
            if cur.rowcount == 0:
                await self._conn.commit()
                return "funds", 0, held, rush_until
            held += given
            status = "added"
            if held >= goal:
                status, held, fills = "filled", 0, fills + 1
                rush_until = max(now, rush_until) + rush_seconds
            await self._conn.execute(
                "INSERT INTO candy_jar(guild_id, amount, rush_until, fills) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(guild_id) DO UPDATE SET amount=excluded.amount, rush_until=excluded.rush_until, fills=excluded.fills",
                (str(guild_id), held, rush_until, fills),
            )
            await self._conn.commit()
            return status, given, held, rush_until

    async def candy_wrapped_rows(self, guild_id: int) -> list[aiosqlite.Row]:
        """Every account's year-end figures, for /wrapped."""
        return await self.fetchall(
            "SELECT user_id, candy, steals_won, stolen_from, coinflip_net, work_count FROM candy_users "
            "WHERE guild_id=? ORDER BY rowid",
            (str(guild_id),),
        )

    async def candy_reset_all(self, guild_id: int) -> int:
        """Reset every balance to STARTING_BALANCE * multiplier."""
        async with self._lock:
            cur = await self._conn.execute(
                "UPDATE candy_users SET candy = ? * multiplier WHERE guild_id=?",
                (CANDY_STARTING_BALANCE, str(guild_id)),
            )
            await self._conn.commit()
            return cur.rowcount or 0

    # ---- shop ----

    async def candy_shop_add(
        self,
        guild_id: int,
        *,
        name: str,
        description: str,
        price: int,
        role_id: Optional[int],
        stock: Optional[int],
        available_until: Optional[int] = None,
    ) -> str | int:
        """Returns the new item id, or "full" / "duplicate".

        Items whose sale window has ended are retired first, so seasonal items never clog the
        25-item cap or block next year's item with the same name.
        """
        async with self._lock:
            await self._conn.execute(
                "UPDATE candy_shop_items SET active=0 WHERE guild_id=? AND active=1 "
                "AND available_until IS NOT NULL AND available_until <= ?",
                (str(guild_id), now_ts()),
            )
            async with self._conn.execute(
                "SELECT COUNT(*) FROM candy_shop_items WHERE guild_id=? AND active=1", (str(guild_id),)
            ) as cur:
                if (await cur.fetchone())[0] >= CANDY_SHOP_MAX_ITEMS:
                    return "full"
            try:
                cur = await self._conn.execute(
                    """
                    INSERT INTO candy_shop_items(guild_id, name, description, price, role_id, stock, available_until, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (str(guild_id), name, description, price, str(role_id) if role_id else None, stock,
                     available_until, now_ts()),
                )
            except aiosqlite.IntegrityError:
                await self._conn.rollback()
                return "duplicate"
            await self._conn.commit()
            return int(cur.lastrowid)

    async def candy_shop_list(self, guild_id: int) -> list[aiosqlite.Row]:
        return await self.fetchall(
            "SELECT * FROM candy_shop_items WHERE guild_id=? AND active=1 "
            "AND (available_until IS NULL OR available_until > ?) ORDER BY price ASC, id ASC",
            (str(guild_id), now_ts()),
        )

    async def candy_shop_find(self, guild_id: int, query: str) -> Optional[aiosqlite.Row]:
        """Look an active item up by exact name (any case), or by id if `query` is a number."""
        query = query.strip().lstrip("#")
        row = await self.fetchone(
            "SELECT * FROM candy_shop_items WHERE guild_id=? AND active=1 AND name = ? COLLATE NOCASE",
            (str(guild_id), query),
        )
        if row is None and query.isdigit():
            row = await self.fetchone(
                "SELECT * FROM candy_shop_items WHERE guild_id=? AND active=1 AND id=?", (str(guild_id), int(query))
            )
        return row

    async def candy_shop_remove(self, guild_id: int, item_id: int) -> bool:
        async with self._lock:
            cur = await self._conn.execute(
                "UPDATE candy_shop_items SET active=0 WHERE guild_id=? AND id=? AND active=1", (str(guild_id), item_id)
            )
            await self._conn.commit()
            return cur.rowcount > 0

    async def candy_shop_buy(self, guild_id: int, user_id: int, item_id: int) -> tuple[str, Optional[aiosqlite.Row]]:
        """Buy one of an item. One transaction: charge, take stock, add to inventory.

        Returns ("ok" | "missing" | "expired" | "sold_out" | "owned" | "funds", item row).
        Role items can only be bought once per person.
        """
        await self.candy_ensure(guild_id, user_id)
        g, u = str(guild_id), str(user_id)
        async with self._lock:
            async with self._conn.execute(
                "SELECT * FROM candy_shop_items WHERE guild_id=? AND id=? AND active=1", (g, item_id)
            ) as cur:
                item = await cur.fetchone()
            if item is None:
                return "missing", None
            if item["available_until"] is not None and item["available_until"] <= now_ts():
                return "expired", item
            if item["stock"] is not None and item["stock"] <= 0:
                return "sold_out", item
            if item["role_id"]:
                async with self._conn.execute(
                    "SELECT quantity FROM candy_inventory WHERE guild_id=? AND user_id=? AND item_id=? AND quantity > 0",
                    (g, u, item_id),
                ) as cur:
                    if await cur.fetchone():
                        return "owned", item
            cur = await self._conn.execute(
                "UPDATE candy_users SET candy = candy - ? WHERE guild_id=? AND user_id=? AND candy >= ?",
                (item["price"], g, u, item["price"]),
            )
            if cur.rowcount == 0:
                return "funds", item
            if item["stock"] is not None:
                await self._conn.execute("UPDATE candy_shop_items SET stock = stock - 1 WHERE id=?", (item_id,))
            await self._conn.execute(
                """
                INSERT INTO candy_inventory(guild_id, user_id, item_id, quantity) VALUES (?, ?, ?, 1)
                ON CONFLICT(guild_id, user_id, item_id) DO UPDATE SET quantity = quantity + 1
                """,
                (g, u, item_id),
            )
            await self._conn.commit()
            return "ok", item

    async def candy_shop_refund(self, guild_id: int, user_id: int, item_id: int) -> None:
        """Undo one purchase (used when granting the role fails after the charge)."""
        g, u = str(guild_id), str(user_id)
        async with self._lock:
            async with self._conn.execute("SELECT price, stock FROM candy_shop_items WHERE id=?", (item_id,)) as cur:
                item = await cur.fetchone()
            if item is None:
                return
            await self._conn.execute(
                "UPDATE candy_users SET candy = candy + ? WHERE guild_id=? AND user_id=?", (item["price"], g, u)
            )
            await self._conn.execute(
                "UPDATE candy_inventory SET quantity = quantity - 1 WHERE guild_id=? AND user_id=? AND item_id=?",
                (g, u, item_id),
            )
            await self._conn.execute(
                "DELETE FROM candy_inventory WHERE guild_id=? AND user_id=? AND item_id=? AND quantity <= 0", (g, u, item_id)
            )
            if item["stock"] is not None:
                await self._conn.execute("UPDATE candy_shop_items SET stock = stock + 1 WHERE id=?", (item_id,))
            await self._conn.commit()

    async def candy_inventory(self, guild_id: int, user_id: int) -> list[aiosqlite.Row]:
        return await self.fetchall(
            """
            SELECT i.quantity, s.name, s.description, s.role_id, s.active
            FROM candy_inventory i JOIN candy_shop_items s ON s.id = i.item_id
            WHERE i.guild_id=? AND i.user_id=? AND i.quantity > 0 ORDER BY s.name COLLATE NOCASE
            """,
            (str(guild_id), str(user_id)),
        )

    # ---- leaderboard ----

    # Each leaderboard is (column to rank by, who is eligible). Only these fixed fragments are ever put in SQL.
    _CANDY_BOARDS = {
        "balance": ("candy", "1=1"),
        "coinflip": ("coinflip_net", "gambling_count > 0"),
        "rps": ("rps_net", "(rps_wins + rps_losses) > 0"),
        "blackjack": ("blackjack_net", "blackjack_hands > 0"),
    }

    async def candy_top(self, guild_id: int, limit: int = 10, board: str = "balance") -> list[aiosqlite.Row]:
        """Top accounts for a board (ties broken by who got there first, i.e. rowid)."""
        col, cond = self._CANDY_BOARDS[board]
        return await self.fetchall(
            "SELECT user_id, candy, multiplier, worker_count, gambling_count, coinflip_net, coinflip_wins, "
            "coinflip_jackpots, rps_wins, rps_losses, rps_net, rps_streak, "
            "blackjack_hands, blackjack_wins, blackjack_naturals, blackjack_net "
            f"FROM candy_users WHERE guild_id=? AND {cond} ORDER BY {col} DESC, rowid ASC LIMIT ?",
            (str(guild_id), int(limit)),
        )

    async def candy_stats(self, guild_id: int, since: int) -> aiosqlite.Row:
        """One-row summary of a guild's candy economy for the mod stats command. `since` = start of the "recent" window."""
        return await self.fetchone(
            "SELECT COUNT(*) AS players, COALESCE(SUM(candy), 0) AS total, COALESCE(MAX(candy), 0) AS richest, "
            "COALESCE(SUM(worker_count), 0) AS workers, "
            "COALESCE(SUM(CASE WHEN last_work_ts >= ?1 OR last_daily_ts >= ?1 THEN 1 ELSE 0 END), 0) AS active, "
            "COALESCE(SUM(gambling_count), 0) AS flips, COALESCE(SUM(coinflip_net), 0) AS coinflip_net, "
            "COALESCE(SUM(blackjack_hands), 0) AS bj_hands, COALESCE(SUM(blackjack_net), 0) AS blackjack_net, "
            "COALESCE(SUM(rps_wins), 0) AS rps_games, COALESCE(SUM(rps_net), 0) AS rps_net, "
            "COALESCE(SUM(minigame_net), 0) AS minigame_net "
            "FROM candy_users WHERE guild_id=?2",
            (int(since), str(guild_id)),
        )

    async def candy_rank(self, guild_id: int, user_id: int, board: str = "balance") -> Optional[tuple[int, int]]:
        """(1-based rank, number of ranked accounts) on a board, or None if the user isn't on it."""
        col, cond = self._CANDY_BOARDS[board]
        row = await self.fetchone(
            f"SELECT {col} AS v, rowid AS rid FROM candy_users WHERE guild_id=? AND user_id=? AND {cond}",
            (str(guild_id), str(user_id)),
        )
        if row is None:
            return None
        ahead = await self.fetchone(
            f"SELECT COUNT(*) FROM candy_users WHERE guild_id=? AND {cond} AND ({col} > ? OR ({col} = ? AND rowid < ?))",
            (str(guild_id), row["v"], row["v"], row["rid"]),
        )
        total = await self.fetchone(f"SELECT COUNT(*) FROM candy_users WHERE guild_id=? AND {cond}", (str(guild_id),))
        return int(ahead[0]) + 1, int(total[0])

    # ---- rock-paper-scissors escrow ----

    async def candy_rps_escrow(
        self,
        guild_id: int,
        match_id: str,
        user_id: int,
        amount: int,
        *,
        kind: str,
        backing: Optional[int] = None,
        max_total: Optional[int] = None,
    ) -> str:
        """Move candy from a balance into a match's escrow. Returns "ok" or why not:
        "funds" (can't afford it), "other_side" (a spectator already backs the other player), "over_cap"
        (a spectator's total would exceed `max_total`).
        """
        await self.candy_ensure(guild_id, user_id)
        g, u = str(guild_id), str(user_id)
        async with self._lock:
            async with self._conn.execute(
                "SELECT amount, backing FROM candy_rps_escrow WHERE match_id=? AND user_id=? AND kind=?",
                (match_id, u, kind),
            ) as cur:
                existing = await cur.fetchone()
            if existing is not None and kind == "spec":
                if existing["backing"] != str(backing):
                    return "other_side"
            if kind == "spec" and max_total is not None and (existing["amount"] if existing else 0) + amount > max_total:
                return "over_cap"
            cur = await self._conn.execute(
                "UPDATE candy_users SET candy = candy - ? WHERE guild_id=? AND user_id=? AND candy >= ?",
                (amount, g, u, amount),
            )
            if cur.rowcount == 0:
                return "funds"
            await self._conn.execute(
                """
                INSERT INTO candy_rps_escrow(match_id, guild_id, user_id, kind, backing, amount, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(match_id, user_id, kind) DO UPDATE SET amount = amount + excluded.amount
                """,
                (match_id, g, u, kind, str(backing) if backing is not None else None, amount, now_ts()),
            )
            await self._conn.commit()
            return "ok"

    async def candy_rps_escrow_rows(self, match_id: str) -> list[aiosqlite.Row]:
        return await self.fetchall("SELECT * FROM candy_rps_escrow WHERE match_id=?", (match_id,))

    async def _rps_refund_where(self, where: str, params: tuple) -> int:
        async with self._lock:
            async with self._conn.execute(f"SELECT guild_id, user_id, amount FROM candy_rps_escrow WHERE {where}", params) as cur:
                rows = await cur.fetchall()
            for r in rows:
                await self._conn.execute(
                    "UPDATE candy_users SET candy = candy + ? WHERE guild_id=? AND user_id=?",
                    (r["amount"], r["guild_id"], r["user_id"]),
                )
            await self._conn.execute(f"DELETE FROM candy_rps_escrow WHERE {where}", params)
            await self._conn.commit()
            return len(rows)

    async def candy_rps_unbet(self, match_id: str, user_id: int, amount: int) -> None:
        """Take back part of a spectator's escrowed bet (used when a bet lands just as betting closes)."""
        async with self._lock:
            async with self._conn.execute(
                "SELECT guild_id, amount FROM candy_rps_escrow WHERE match_id=? AND user_id=? AND kind='spec'",
                (match_id, str(user_id)),
            ) as cur:
                row = await cur.fetchone()
            if row is None:
                return
            give_back = min(amount, row["amount"])
            await self._conn.execute(
                "UPDATE candy_users SET candy = candy + ? WHERE guild_id=? AND user_id=?",
                (give_back, row["guild_id"], str(user_id)),
            )
            if give_back >= row["amount"]:
                await self._conn.execute(
                    "DELETE FROM candy_rps_escrow WHERE match_id=? AND user_id=? AND kind='spec'", (match_id, str(user_id))
                )
            else:
                await self._conn.execute(
                    "UPDATE candy_rps_escrow SET amount = amount - ? WHERE match_id=? AND user_id=? AND kind='spec'",
                    (give_back, match_id, str(user_id)),
                )
            await self._conn.commit()

    async def candy_rps_refund(self, match_id: str) -> int:
        """Give every stake and bet in a match back (no stats, no fee). Returns how many were refunded."""
        return await self._rps_refund_where("match_id=?", (match_id,))

    async def candy_rps_refund_all(self) -> int:
        """Refund every escrow row. Run at startup: any row left over belongs to a match killed by a restart."""
        return await self._rps_refund_where("1=1", ())

    async def candy_rps_settle(
        self, match_id: str, winner_id: int, loser_id: int, *, fee_pct: int, performance_pct: int, outcome: str = "win"
    ):
        """Pay out a finished duel from escrow in one transaction and record both players' results.

        Returns the `Payouts` (see utils/rps.py), or None if the match has no valid escrow (already settled/refunded).
        """
        w, l = str(winner_id), str(loser_id)
        async with self._lock:
            async with self._conn.execute(
                "SELECT guild_id, user_id, kind, backing, amount FROM candy_rps_escrow WHERE match_id=?", (match_id,)
            ) as cur:
                rows = await cur.fetchall()
            players = {r["user_id"]: r for r in rows if r["kind"] == "player"}
            if set(players) != {w, l}:
                return None
            stake = players[w]["amount"]
            guild = players[w]["guild_id"]
            bets = [Bet(r["user_id"], r["backing"], r["amount"]) for r in rows if r["kind"] == "spec"]
            result = rps_payouts(stake, w, l, bets, fee_pct=fee_pct, performance_pct=performance_pct)
            for user, amount in result.payouts.items():
                await self._conn.execute(
                    "UPDATE candy_users SET candy = candy + ? WHERE guild_id=? AND user_id=?", (amount, guild, user)
                )
            await self._conn.execute(
                "UPDATE candy_users SET rps_wins = rps_wins + 1, rps_streak = rps_streak + 1, rps_net = rps_net + ? "
                "WHERE guild_id=? AND user_id=?",
                (result.payouts[w] - stake, guild, w),
            )
            await self._conn.execute(
                "UPDATE candy_users SET rps_losses = rps_losses + 1, rps_streak = 0, rps_net = rps_net - ? "
                "WHERE guild_id=? AND user_id=?",
                (stake, guild, l),
            )
            await self._conn.execute("DELETE FROM candy_rps_escrow WHERE match_id=?", (match_id,))
            await self._conn.execute(
                "INSERT INTO candy_rps_matches(match_id, guild_id, winner_id, loser_id, stake, spectator_total, fee, outcome, finished_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (match_id, guild, w, l, stake, sum(b.amount for b in bets), result.fee, outcome, now_ts()),
            )
            await self._conn.commit()
            return result

    async def candy_rps_pair_count(self, guild_id: int, user_a: int, user_b: int, since: int) -> int:
        """Matches between these two players (either way round) finished at or after `since`."""
        a, b = str(user_a), str(user_b)
        row = await self.fetchone(
            "SELECT COUNT(*) FROM candy_rps_matches WHERE guild_id=? AND finished_at >= ? "
            "AND ((winner_id=? AND loser_id=?) OR (winner_id=? AND loser_id=?))",
            (str(guild_id), int(since), a, b, b, a),
        )
        return int(row[0]) if row else 0

    async def candy_rps_history(self, guild_id: int, user_id: int, limit: int = 10, *, other_id: Optional[int] = None):
        """A player's most recent finished matches (newest first), optionally only those against `other_id`."""
        u, g = str(user_id), str(guild_id)
        if other_id is None:
            return await self.fetchall(
                "SELECT * FROM candy_rps_matches WHERE guild_id=? AND (winner_id=? OR loser_id=?) "
                "ORDER BY finished_at DESC, rowid DESC LIMIT ?",
                (g, u, u, int(limit)),
            )
        o = str(other_id)
        return await self.fetchall(
            "SELECT * FROM candy_rps_matches WHERE guild_id=? AND ((winner_id=? AND loser_id=?) OR (winner_id=? AND loser_id=?)) "
            "ORDER BY finished_at DESC, rowid DESC LIMIT ?",
            (g, u, o, o, u, int(limit)),
        )

    async def candy_rps_top_opponents(self, guild_id: int, user_id: int, since: int, limit: int = 5):
        """Who this player has met most since `since`: rows of (opponent, matches, wins)."""
        u = str(user_id)
        return await self.fetchall(
            "SELECT CASE WHEN winner_id=? THEN loser_id ELSE winner_id END AS opponent, COUNT(*) AS matches, "
            "SUM(CASE WHEN winner_id=? THEN 1 ELSE 0 END) AS wins "
            "FROM candy_rps_matches WHERE guild_id=? AND finished_at >= ? AND (winner_id=? OR loser_id=?) "
            "GROUP BY opponent ORDER BY matches DESC, opponent LIMIT ?",
            (u, u, str(guild_id), int(since), u, u, int(limit)),
        )

    async def candy_mark_welcomed(self, guild_id: int, user_id: int) -> bool:
        """True exactly once per player: the first time this is called for them (so the welcome is shown once)."""
        await self.candy_ensure(guild_id, user_id)
        async with self._lock:
            cur = await self._conn.execute(
                "UPDATE candy_users SET welcomed = 1 WHERE guild_id=? AND user_id=? AND welcomed = 0",
                (str(guild_id), str(user_id)),
            )
            await self._conn.commit()
            return cur.rowcount == 1

    # ---- blackjack ----

    async def candy_bj_start(self, guild_id: int, user_id: int, hand_id: str, stake: int) -> bool:
        """Take the stake and open a hand in one transaction. False if the player can't afford it."""
        await self.candy_ensure(guild_id, user_id)
        async with self._lock:
            cur = await self._conn.execute(
                "UPDATE candy_users SET candy = candy - ? WHERE guild_id=? AND user_id=? AND candy >= ?",
                (stake, str(guild_id), str(user_id), stake),
            )
            if cur.rowcount == 0:
                await self._conn.rollback()
                return False
            await self._conn.execute(
                "INSERT INTO candy_blackjack_hands(hand_id, guild_id, user_id, stake, created_at) VALUES (?, ?, ?, ?, ?)",
                (hand_id, str(guild_id), str(user_id), stake, now_ts()),
            )
            await self._conn.commit()
            return True

    async def candy_bj_add_stake(self, hand_id: str, amount: int) -> Optional[int]:
        """Put `amount` more candy into an open hand (a double down, or the second stake of a split): the player is
        charged and the hand's recorded stake grows by the same amount in one transaction. Returns the hand's new total
        stake, or None if nothing was changed (the hand is gone, or the player can't afford it)."""
        if amount <= 0:
            return None
        async with self._lock:
            async with self._conn.execute(
                "SELECT guild_id, user_id, stake FROM candy_blackjack_hands WHERE hand_id=?", (hand_id,)
            ) as cur:
                hand = await cur.fetchone()
            if hand is None:
                return None
            cur = await self._conn.execute(
                "UPDATE candy_users SET candy = candy - ? WHERE guild_id=? AND user_id=? AND candy >= ?",
                (amount, hand["guild_id"], hand["user_id"], amount),
            )
            if cur.rowcount == 0:
                await self._conn.rollback()
                return None
            await self._conn.execute("UPDATE candy_blackjack_hands SET stake = stake + ? WHERE hand_id=?", (amount, hand_id))
            await self._conn.commit()
            return int(hand["stake"]) + amount

    async def candy_bj_settle(self, hand_id: str, payout: int, *, natural: bool = False) -> Optional[int]:
        """Pay a finished hand and record it, once. Returns the hand's total stake, or None if it was already settled
        or refunded (in which case nothing is paid)."""
        async with self._lock:
            async with self._conn.execute(
                "SELECT guild_id, user_id, stake FROM candy_blackjack_hands WHERE hand_id=?", (hand_id,)
            ) as cur:
                hand = await cur.fetchone()
            if hand is None:
                return None
            stake = int(hand["stake"])
            await self._conn.execute("DELETE FROM candy_blackjack_hands WHERE hand_id=?", (hand_id,))
            await self._conn.execute(
                "UPDATE candy_users SET candy = candy + ?, blackjack_hands = blackjack_hands + 1, "
                "blackjack_wins = blackjack_wins + ?, blackjack_naturals = blackjack_naturals + ?, "
                "blackjack_net = blackjack_net + ? WHERE guild_id=? AND user_id=?",
                (payout, 1 if payout > stake else 0, 1 if natural else 0, payout - stake, hand["guild_id"], hand["user_id"]),
            )
            await self._conn.commit()
            return stake

    async def candy_bj_refund(self, hand_id: str) -> bool:
        """Give a hand's stake back without counting the hand (e.g. the bot shut down mid-hand)."""
        async with self._lock:
            async with self._conn.execute(
                "SELECT guild_id, user_id, stake FROM candy_blackjack_hands WHERE hand_id=?", (hand_id,)
            ) as cur:
                hand = await cur.fetchone()
            if hand is None:
                return False
            await self._conn.execute("DELETE FROM candy_blackjack_hands WHERE hand_id=?", (hand_id,))
            await self._conn.execute(
                "UPDATE candy_users SET candy = candy + ? WHERE guild_id=? AND user_id=?",
                (hand["stake"], hand["guild_id"], hand["user_id"]),
            )
            await self._conn.commit()
            return True

    async def candy_bj_refund_all(self) -> int:
        """Refund every hand still open (nothing survives a restart, so on startup these are all stranded)."""
        rows = await self.fetchall("SELECT hand_id FROM candy_blackjack_hands")
        return sum([1 for r in rows if await self.candy_bj_refund(r["hand_id"])])

    # ---- lottery ----

    async def candy_lottery_buy(self, guild_id: int, user_id: int, tickets: int) -> bool:
        cost = tickets * CANDY_TICKET_PRICE
        await self.candy_ensure(guild_id, user_id)
        async with self._lock:
            cur = await self._conn.execute(
                "UPDATE candy_users SET candy = candy - ? WHERE guild_id=? AND user_id=? AND candy >= ?",
                (cost, str(guild_id), str(user_id), cost),
            )
            if cur.rowcount == 0:
                await self._conn.rollback()
                return False
            await self._conn.execute(
                """
                INSERT INTO candy_lottery_tickets(guild_id, user_id, tickets) VALUES (?, ?, ?)
                ON CONFLICT(guild_id, user_id) DO UPDATE SET tickets = tickets + excluded.tickets
                """,
                (str(guild_id), str(user_id), tickets),
            )
            await self._conn.commit()
            return True

    async def candy_lottery_tickets(self, guild_id: int, user_id: Optional[int] = None) -> int:
        """Total tickets in the guild's pot, or one user's tickets."""
        if user_id is None:
            row = await self.fetchone(
                "SELECT COALESCE(SUM(tickets), 0) FROM candy_lottery_tickets WHERE guild_id=?", (str(guild_id),)
            )
        else:
            row = await self.fetchone(
                "SELECT COALESCE(SUM(tickets), 0) FROM candy_lottery_tickets WHERE guild_id=? AND user_id=?",
                (str(guild_id), str(user_id)),
            )
        return int(row[0]) if row else 0

    async def candy_lottery_draw(self, guild_id: int) -> Optional[tuple[int, int]]:
        """Pick a winner weighted by tickets, pay out the pot, clear the tickets. None if nobody entered."""
        async with self._lock:
            async with self._conn.execute(
                "SELECT user_id, tickets FROM candy_lottery_tickets WHERE guild_id=? AND tickets > 0",
                (str(guild_id),),
            ) as cur:
                rows = await cur.fetchall()
            if not rows:
                return None
            pot = sum(int(r["tickets"]) for r in rows) * CANDY_TICKET_PRICE
            winner = int(random.choices([r["user_id"] for r in rows], weights=[int(r["tickets"]) for r in rows])[0])
            await self._conn.execute(
                "UPDATE candy_users SET candy = candy + ? WHERE guild_id=? AND user_id=?",
                (pot, str(guild_id), str(winner)),
            )
            await self._conn.execute("DELETE FROM candy_lottery_tickets WHERE guild_id=?", (str(guild_id),))
            await self._conn.commit()
            return winner, pot
