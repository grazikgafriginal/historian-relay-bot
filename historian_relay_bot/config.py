from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional
import datetime


from dotenv import load_dotenv

load_dotenv()

def _get_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "y", "on")

def _get_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default

def _get_csv_ints(name: str, default: List[int]) -> List[int]:
    raw = os.getenv(name)
    if not raw:
        return default
    out: List[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(int(part))
        except ValueError:
            pass
    return out or default

def _get_csv_strs(name: str, default: List[str]) -> List[str]:
    raw = os.getenv(name)
    if not raw:
        return default
    out = [p.strip().lower() for p in raw.split(",") if p.strip()]
    return out or default

def _get_era_thread_ids(data: dict) -> Dict[str, int]:
    """Parses "CODE:threadid,CODE:threadid,..." from env, or a {"CODE": threadid} dict
    from CONFIG_JSON — one destination forum thread per era code (see book_sources.py's
    ERA_DEFS). Required: /submit can't resolve a destination without it."""
    out: Dict[str, int] = {}
    raw = os.getenv("ERA_THREAD_IDS")
    if raw:
        for part in raw.split(","):
            part = part.strip()
            if not part or ":" not in part:
                continue
            code, _, id_str = part.partition(":")
            try:
                out[code.strip().upper()] = int(id_str.strip())
            except ValueError:
                continue
        return out

    raw_json = data.get("ERA_THREAD_IDS")
    if isinstance(raw_json, dict):
        for code, v in raw_json.items():
            try:
                out[str(code).strip().upper()] = int(v)
            except (TypeError, ValueError):
                continue
    return out

def _get_optional_int(name: str) -> Optional[int]:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return None
    try:
        return int(raw)
    except ValueError:
        return None
    
def _get_int_list(key: str, default=None):
    """Read a CSV/space-separated list of ints from env or config.json."""
    if default is None:
        default = []

    raw = os.getenv(key)
    if raw is None and "data" in globals() and isinstance(data, dict):
        raw = data.get(key)

    if raw is None:
        return default

    # allow list already
    if isinstance(raw, list):
        out = []
        for v in raw:
            try:
                out.append(int(v))
            except Exception:
                pass
        return out

    # string: "123,456 789"
    s = str(raw).strip()
    if not s:
        return default

    parts = [p.strip() for p in s.replace(" ", ",").split(",") if p.strip()]
    out = []
    for p in parts:
        try:
            out.append(int(p))
        except Exception:
            pass
    return out

@dataclass(slots=True)
class BotConfig:
    DISCORD_TOKEN: str

    # Channels / roles
    SUBMISSION_CHANNEL_IDS: List[int]
    HISTORIANS_CHANNEL_ID: int
    QUEUE_CHANNEL_ID: Optional[int]
    VERIFIED_HISTORIAN_ROLE_ID: int
    MOD_ROLE_ID: int

    # Book source submissions (/submit)
    GUILD_ID: int
    REVIEW_CHANNEL_ID: int
    REVIEWER_ROLE_ID: int

    LOG_CHANNEL_ID: Optional[int] = None

    # Feature flags
    APPROVAL_MODE: bool = False
    THREADS_ENABLED: bool = True

    # Validation
    MIN_QUESTION_LENGTH: int = 40

    # Anti-spam
    COOLDOWN_MINUTES: int = 30
    MAX_PER_DAY: int = 5
    REQUIRE_ACCOUNT_AGE_DAYS: int = 0  # 0 = off
    PING_USER_ON_PUBLISH: bool = True  # ping in thread/origin message

    # Behavior
    ALLOW_PUBLISH_WITHOUT_CLAIM: bool = False

    # Keywords
    REGION_KEYWORDS: List[str] = field(default_factory=lambda: [
        "rome", "roman", "china", "europe", "ottoman", "byzantine", "persia", "egypt",
        "india", "mughal", "mongol", "america", "mesopotamia", "greece", "britain",
        "france", "germany", "spain", "austria", "russia", "japan", "korea"
    ])

    DATABASE_PATH: str = "historian_relay.sqlite3"

    # --------------------
    # Guess the Year
    # --------------------
    GUESSYEAR_ENABLED: bool = True
    GUESSYEAR_ALLOWED_CHANNEL_IDS: List[int] = field(default_factory=list)  # empty = allow all
    GUESSYEAR_ROUND_SECONDS: int = 15
    GUESSYEAR_COOLDOWN_SECONDS: int = 5
    GUESSYEAR_MIN_YEAR: int = 1
    GUESSYEAR_MAX_YEAR: int = 0  # 0 = current year at runtime
    GUESSYEAR_HINTS_ENABLED: bool = True
    GUESSYEAR_MAX_HINTS: int = 3
    GUESSYEAR_GUESS_POLICY: str = "first"  # "first" or "latest"
    GUESSYEAR_DAILY_CHANNEL_ID: Optional[int] = None
    GUESSYEAR_DAILY_HOUR_UTC: int = 12
    GUESSYEAR_RECAP_CHANNEL_ID: Optional[int] = None
    GUESSYEAR_RECAP_DAY_UTC: int = 0  # 0=Monday
    GUESSYEAR_RECAP_HOUR_UTC: int = 18
    GUESSYEAR_STREAK_REMINDER_HOUR_UTC: int = 21
    GUESSYEAR_STREAK_REMINDER_DAY_UTC: int = 3  # 0=Monday ... 3=Thursday

    # --------------------
    # Ask Historians forwarding (triggered by @mentioning the bot, or by a
    # moderator's "Ask Historians" context-menu action)
    # --------------------
    ASKHIST_MENTION_ENABLED: bool = False
    ASKHIST_MENTION_COOLDOWN_MINUTES: int = 60  # per-user cooldown for triggering "Ask Historians"
    ASKHIST_MENTION_MAX_PER_DAY: int = 3  # per-user daily cap for triggering "Ask Historians"

    # --------------------
    # Topic of the Day
    # --------------------
    TOPIC_OF_DAY_ENABLED: bool = True
    TOPIC_OF_DAY_CHANNEL_ID: Optional[int] = None  # unset = feature inert
    TOPIC_OF_DAY_HOUR_UTC: int = 14
    TOPIC_OF_DAY_USER_COOLDOWN_MINUTES: int = 10  # per-user cooldown for the /topic command

    # --------------------
    # Book source submissions (/submit)
    # --------------------
    MAX_PENDING_PER_USER: int = 3
    ALLOWED_EXTENSIONS: List[str] = field(default_factory=lambda: ["pdf", "epub"])
    SOURCE_TOPIC_PREFIX: str = "WW2-"  # filename prefix for the WORLDWARS era's sub-topic codes

    # Required: era code -> destination forum thread id (see book_sources.py's ERA_DEFS
    # for the full list of era codes). "CODE:threadid,CODE:threadid,...".
    ERA_THREAD_IDS: Dict[str, int] = field(default_factory=dict)

    # --------------------
    # Anniversary features: /anniversary, /cake, /timecapsule, /tenure, /oldtimers
    # --------------------
    TIME_CAPSULE_CHANNEL_ID: Optional[int] = None  # unset = feature inert

    # --------------------
    # Candy event (/candy ...): a seasonal candy economy. Off unless CANDY_ENABLED=true.
    # Channel lists are comma-separated ids; an empty list means "no restriction".
    # --------------------
    CANDY_ENABLED: bool = False
    # Short forms of the everyday candy commands (/work, !balance, ...). On by default; set false to avoid clashing with another bot.
    CANDY_SHORTCUTS_ENABLED: bool = True
    CANDY_COMMAND_CHANNEL_IDS: List[int] = field(default_factory=list)  # where /candy commands work (empty = anywhere)
    CANDY_WORK_CHANNEL_IDS: List[int] = field(default_factory=list)  # where /candy work works (empty = same as commands)
    CANDY_DROP_CHANNEL_IDS: List[int] = field(default_factory=list)  # where gift drops appear (empty = no drops)
    CANDY_DROP_INTERVAL_MINUTES: int = 60
    CANDY_JAR_GOAL: int = 100_000  # candy that fills the server's Candy Jar and starts a Sugar Rush
    CANDY_STEAL_COOLDOWN_SECONDS: int = 300  # wait between one member's steal attempts (0 = no wait)
    CANDY_SHOP_LOG_CHANNEL_ID: Optional[int] = None  # optional: shop purchases are logged here so mods can hand out perks
    CANDY_RPS_LOG_CHANNEL_ID: Optional[int] = None  # optional: moderator log of rock-paper-scissors matches (with fixing flags)
    CANDY_RPS_MAX_PAIR_MATCHES: int = 5  # most /rps matches the same two players may play within 24h (0 = no limit)


def load_config() -> BotConfig:
    """
    Loads from env first. If CONFIG_JSON is set, it can override/define values.
    """
    data: dict = {}
    cfg_path = os.getenv("CONFIG_JSON")
    if cfg_path:
        p = Path(cfg_path)
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))

    def env_or_json(key: str, default=None):
        if os.getenv(key) is not None:
            return os.getenv(key)
        return data.get(key, default)

    token = env_or_json("DISCORD_TOKEN")
    if not token:
        raise RuntimeError("DISCORD_TOKEN missing.")

    submission_ids = _get_csv_ints("SUBMISSION_CHANNEL_IDS", data.get("SUBMISSION_CHANNEL_IDS", []))
    if not submission_ids:
        raise RuntimeError("SUBMISSION_CHANNEL_IDS missing/empty.")

    historians_ch = env_or_json("HISTORIANS_CHANNEL_ID")
    if not historians_ch:
        raise RuntimeError("HISTORIANS_CHANNEL_ID missing.")

    verified_role = env_or_json("VERIFIED_HISTORIAN_ROLE_ID")
    mod_role = env_or_json("MOD_ROLE_ID")
    if not verified_role or not mod_role:
        raise RuntimeError("VERIFIED_HISTORIAN_ROLE_ID and MOD_ROLE_ID required.")

    guild_id = env_or_json("GUILD_ID")
    review_channel_id = env_or_json("REVIEW_CHANNEL_ID")
    reviewer_role_id = env_or_json("REVIEWER_ROLE_ID")
    if not guild_id or not review_channel_id or not reviewer_role_id:
        raise RuntimeError(
            "GUILD_ID, REVIEW_CHANNEL_ID and REVIEWER_ROLE_ID required (for /submit)."
        )

    era_thread_ids = _get_era_thread_ids(data)
    if not era_thread_ids:
        raise RuntimeError("ERA_THREAD_IDS required (for /submit) — at least one era -> thread id mapping.")

    return BotConfig(
        DISCORD_TOKEN=str(token),
        SUBMISSION_CHANNEL_IDS=submission_ids,
        HISTORIANS_CHANNEL_ID=int(historians_ch),
        QUEUE_CHANNEL_ID=_get_optional_int("QUEUE_CHANNEL_ID") or (int(data["QUEUE_CHANNEL_ID"]) if data.get("QUEUE_CHANNEL_ID") else None),
        VERIFIED_HISTORIAN_ROLE_ID=int(verified_role),
        MOD_ROLE_ID=int(mod_role),
        GUILD_ID=int(guild_id),
        REVIEW_CHANNEL_ID=int(review_channel_id),
        REVIEWER_ROLE_ID=int(reviewer_role_id),
        LOG_CHANNEL_ID=_get_optional_int("LOG_CHANNEL_ID") or (int(data["LOG_CHANNEL_ID"]) if data.get("LOG_CHANNEL_ID") else None),
        APPROVAL_MODE=_get_bool("APPROVAL_MODE", bool(data.get("APPROVAL_MODE", False))),
        THREADS_ENABLED=_get_bool("THREADS_ENABLED", bool(data.get("THREADS_ENABLED", True))),
        MIN_QUESTION_LENGTH=_get_int("MIN_QUESTION_LENGTH", int(data.get("MIN_QUESTION_LENGTH", 40))),
        COOLDOWN_MINUTES=_get_int("COOLDOWN_MINUTES", int(data.get("COOLDOWN_MINUTES", 30))),
        MAX_PER_DAY=_get_int("MAX_PER_DAY", int(data.get("MAX_PER_DAY", 5))),
        REQUIRE_ACCOUNT_AGE_DAYS=_get_int("REQUIRE_ACCOUNT_AGE_DAYS", int(data.get("REQUIRE_ACCOUNT_AGE_DAYS", 0))),
        PING_USER_ON_PUBLISH=_get_bool("PING_USER_ON_PUBLISH", bool(data.get("PING_USER_ON_PUBLISH", True))),
        ALLOW_PUBLISH_WITHOUT_CLAIM=_get_bool("ALLOW_PUBLISH_WITHOUT_CLAIM", bool(data.get("ALLOW_PUBLISH_WITHOUT_CLAIM", False))),
        REGION_KEYWORDS=list(data.get("REGION_KEYWORDS", BotConfig.__dataclass_fields__["REGION_KEYWORDS"].default_factory())),
        DATABASE_PATH=str(env_or_json("DATABASE_PATH", data.get("DATABASE_PATH", "historian_relay.sqlite3"))),

        GUESSYEAR_ENABLED=_get_bool("GUESSYEAR_ENABLED", bool(data.get("GUESSYEAR_ENABLED", True))),
        GUESSYEAR_ALLOWED_CHANNEL_IDS=_get_int_list("GUESSYEAR_ALLOWED_CHANNEL_IDS") or list(map(int, data.get("GUESSYEAR_ALLOWED_CHANNEL_IDS", []) or [])),
        GUESSYEAR_ROUND_SECONDS=int(env_or_json("GUESSYEAR_ROUND_SECONDS") or data.get("GUESSYEAR_ROUND_SECONDS", 30)),
        GUESSYEAR_COOLDOWN_SECONDS=int(env_or_json("GUESSYEAR_COOLDOWN_SECONDS") or data.get("GUESSYEAR_COOLDOWN_SECONDS", 5)),
        GUESSYEAR_MIN_YEAR=int(env_or_json("GUESSYEAR_MIN_YEAR") or data.get("GUESSYEAR_MIN_YEAR", 1)),
        GUESSYEAR_MAX_YEAR=int(env_or_json("GUESSYEAR_MAX_YEAR") or data.get("GUESSYEAR_MAX_YEAR", 0)),
        GUESSYEAR_HINTS_ENABLED=_get_bool("GUESSYEAR_HINTS_ENABLED", bool(data.get("GUESSYEAR_HINTS_ENABLED", True))),
        GUESSYEAR_MAX_HINTS=int(env_or_json("GUESSYEAR_MAX_HINTS") or data.get("GUESSYEAR_MAX_HINTS", 3)),
        GUESSYEAR_GUESS_POLICY=str(env_or_json("GUESSYEAR_GUESS_POLICY") or data.get("GUESSYEAR_GUESS_POLICY", "first")),
        GUESSYEAR_DAILY_CHANNEL_ID=_get_optional_int("GUESSYEAR_DAILY_CHANNEL_ID") or (int(data["GUESSYEAR_DAILY_CHANNEL_ID"]) if data.get("GUESSYEAR_DAILY_CHANNEL_ID") else None),
        GUESSYEAR_DAILY_HOUR_UTC=_get_int("GUESSYEAR_DAILY_HOUR_UTC", int(data.get("GUESSYEAR_DAILY_HOUR_UTC", 12))),
        GUESSYEAR_RECAP_CHANNEL_ID=_get_optional_int("GUESSYEAR_RECAP_CHANNEL_ID") or (int(data["GUESSYEAR_RECAP_CHANNEL_ID"]) if data.get("GUESSYEAR_RECAP_CHANNEL_ID") else None),
        GUESSYEAR_RECAP_DAY_UTC=_get_int("GUESSYEAR_RECAP_DAY_UTC", int(data.get("GUESSYEAR_RECAP_DAY_UTC", 0))),
        GUESSYEAR_RECAP_HOUR_UTC=_get_int("GUESSYEAR_RECAP_HOUR_UTC", int(data.get("GUESSYEAR_RECAP_HOUR_UTC", 18))),
        GUESSYEAR_STREAK_REMINDER_HOUR_UTC=_get_int("GUESSYEAR_STREAK_REMINDER_HOUR_UTC", int(data.get("GUESSYEAR_STREAK_REMINDER_HOUR_UTC", 21))),
        GUESSYEAR_STREAK_REMINDER_DAY_UTC=_get_int("GUESSYEAR_STREAK_REMINDER_DAY_UTC", int(data.get("GUESSYEAR_STREAK_REMINDER_DAY_UTC", 3))),

        ASKHIST_MENTION_ENABLED=_get_bool("ASKHIST_MENTION_ENABLED", bool(data.get("ASKHIST_MENTION_ENABLED", False))),
        ASKHIST_MENTION_COOLDOWN_MINUTES=_get_int("ASKHIST_MENTION_COOLDOWN_MINUTES", int(data.get("ASKHIST_MENTION_COOLDOWN_MINUTES", 60))),
        ASKHIST_MENTION_MAX_PER_DAY=_get_int("ASKHIST_MENTION_MAX_PER_DAY", int(data.get("ASKHIST_MENTION_MAX_PER_DAY", 3))),

        TOPIC_OF_DAY_ENABLED=_get_bool("TOPIC_OF_DAY_ENABLED", bool(data.get("TOPIC_OF_DAY_ENABLED", True))),
        TOPIC_OF_DAY_CHANNEL_ID=_get_optional_int("TOPIC_OF_DAY_CHANNEL_ID") or (int(data["TOPIC_OF_DAY_CHANNEL_ID"]) if data.get("TOPIC_OF_DAY_CHANNEL_ID") else None),
        TOPIC_OF_DAY_HOUR_UTC=_get_int("TOPIC_OF_DAY_HOUR_UTC", int(data.get("TOPIC_OF_DAY_HOUR_UTC", 14))),
        TOPIC_OF_DAY_USER_COOLDOWN_MINUTES=_get_int("TOPIC_OF_DAY_USER_COOLDOWN_MINUTES", int(data.get("TOPIC_OF_DAY_USER_COOLDOWN_MINUTES", 10))),

        MAX_PENDING_PER_USER=_get_int("MAX_PENDING_PER_USER", int(data.get("MAX_PENDING_PER_USER", 3))),
        ALLOWED_EXTENSIONS=_get_csv_strs("ALLOWED_EXTENSIONS", list(data.get("ALLOWED_EXTENSIONS", ["pdf", "epub"]) or ["pdf", "epub"])),
        SOURCE_TOPIC_PREFIX=str(env_or_json("SOURCE_TOPIC_PREFIX", data.get("SOURCE_TOPIC_PREFIX", "WW2-"))),
        ERA_THREAD_IDS=era_thread_ids,

        TIME_CAPSULE_CHANNEL_ID=_get_optional_int("TIME_CAPSULE_CHANNEL_ID") or (int(data["TIME_CAPSULE_CHANNEL_ID"]) if data.get("TIME_CAPSULE_CHANNEL_ID") else None),

        CANDY_ENABLED=_get_bool("CANDY_ENABLED", bool(data.get("CANDY_ENABLED", False))),
        CANDY_SHORTCUTS_ENABLED=_get_bool("CANDY_SHORTCUTS_ENABLED", bool(data.get("CANDY_SHORTCUTS_ENABLED", True))),
        CANDY_COMMAND_CHANNEL_IDS=_get_csv_ints("CANDY_COMMAND_CHANNEL_IDS", [int(x) for x in data.get("CANDY_COMMAND_CHANNEL_IDS", [])]),
        CANDY_WORK_CHANNEL_IDS=_get_csv_ints("CANDY_WORK_CHANNEL_IDS", [int(x) for x in data.get("CANDY_WORK_CHANNEL_IDS", [])]),
        CANDY_DROP_CHANNEL_IDS=_get_csv_ints("CANDY_DROP_CHANNEL_IDS", [int(x) for x in data.get("CANDY_DROP_CHANNEL_IDS", [])]),
        CANDY_SHOP_LOG_CHANNEL_ID=_get_optional_int("CANDY_SHOP_LOG_CHANNEL_ID") or (int(data["CANDY_SHOP_LOG_CHANNEL_ID"]) if data.get("CANDY_SHOP_LOG_CHANNEL_ID") else None),
        CANDY_RPS_LOG_CHANNEL_ID=_get_optional_int("CANDY_RPS_LOG_CHANNEL_ID") or (int(data["CANDY_RPS_LOG_CHANNEL_ID"]) if data.get("CANDY_RPS_LOG_CHANNEL_ID") else None),
        CANDY_RPS_MAX_PAIR_MATCHES=max(0, _get_int("CANDY_RPS_MAX_PAIR_MATCHES", int(data.get("CANDY_RPS_MAX_PAIR_MATCHES", 5)))),
        CANDY_JAR_GOAL=max(1, _get_int("CANDY_JAR_GOAL", int(data.get("CANDY_JAR_GOAL", 100_000)))),
        CANDY_STEAL_COOLDOWN_SECONDS=max(0, _get_int("CANDY_STEAL_COOLDOWN_SECONDS", int(data.get("CANDY_STEAL_COOLDOWN_SECONDS", 300)))),
        CANDY_DROP_INTERVAL_MINUTES=max(1, _get_int("CANDY_DROP_INTERVAL_MINUTES", int(data.get("CANDY_DROP_INTERVAL_MINUTES", 60)))),
    )
