PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,

  guild_id TEXT NOT NULL,
  created_by_user_id TEXT NOT NULL,

  question_text TEXT NOT NULL,
  tag TEXT,
  era TEXT,

  status TEXT NOT NULL, -- pending, queued, claimed, needs_context, answered, closed, denied, cancelled

  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,

  origin_channel_id TEXT NOT NULL,
  origin_message_id TEXT NOT NULL,
  origin_thread_id TEXT,

  queue_message_id TEXT,
  hist_message_id TEXT,

  claimed_by_user_id TEXT,
  claimed_at INTEGER,

  answer_text TEXT,
  answered_by_user_id TEXT,
  answered_at INTEGER
);

CREATE INDEX IF NOT EXISTS idx_questions_guild_status ON questions(guild_id, status);
CREATE INDEX IF NOT EXISTS idx_questions_origin ON questions(guild_id, origin_channel_id, origin_message_id);
CREATE INDEX IF NOT EXISTS idx_questions_hist_msg ON questions(guild_id, hist_message_id);
CREATE INDEX IF NOT EXISTS idx_questions_queue_msg ON questions(guild_id, queue_message_id);

CREATE TABLE IF NOT EXISTS cooldowns (
  guild_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  last_asked_at INTEGER NOT NULL DEFAULT 0,
  daily_count INTEGER NOT NULL DEFAULT 0,
  daily_reset_at INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS blacklist (
  guild_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  reason TEXT,
  added_by_user_id TEXT NOT NULL,
  added_at INTEGER NOT NULL,
  PRIMARY KEY (guild_id, user_id)
);

-- -------------------------
-- Guess the Year (mini-game)
-- -------------------------

CREATE TABLE IF NOT EXISTS guessyear_rounds (
  round_id INTEGER PRIMARY KEY AUTOINCREMENT,
  guild_id TEXT NOT NULL,
  channel_id TEXT NOT NULL,
  started_by_user_id TEXT NOT NULL,
  event_id TEXT NOT NULL,
  correct_year INTEGER NOT NULL,
  started_at INTEGER NOT NULL,
  ends_at INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'active', -- active, ended, cancelled
  hints_used INTEGER NOT NULL DEFAULT 0
);

-- Enforce at most one ACTIVE round per channel, but allow historical rounds.
CREATE UNIQUE INDEX IF NOT EXISTS idx_guessyear_active_round
  ON guessyear_rounds(guild_id, channel_id)
  WHERE status='active';

CREATE INDEX IF NOT EXISTS idx_guessyear_rounds_active
  ON guessyear_rounds(guild_id, channel_id, status, ends_at);

CREATE TABLE IF NOT EXISTS guessyear_guesses (
  round_id INTEGER NOT NULL,
  user_id TEXT NOT NULL,
  guess_year INTEGER NOT NULL,
  guessed_at INTEGER NOT NULL,
  PRIMARY KEY (round_id, user_id),
  FOREIGN KEY (round_id) REFERENCES guessyear_rounds(round_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS guessyear_stats (
  guild_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  wins INTEGER NOT NULL DEFAULT 0,
  plays INTEGER NOT NULL DEFAULT 0,
  exact_hits INTEGER NOT NULL DEFAULT 0,
  current_streak INTEGER NOT NULL DEFAULT 0,
  best_streak INTEGER NOT NULL DEFAULT 0,
  flip_bonus_day INTEGER NOT NULL DEFAULT 0,   -- UTC day number (unix seconds // 86400) the lucky-flip pool was last used
  flip_bonus_used INTEGER NOT NULL DEFAULT 0,  -- candy of today's lucky-flip pool already wagered
  coinflip_net INTEGER NOT NULL DEFAULT 0,        -- lifetime coinflip profit (wins minus losses), the coinflip leaderboard
  coinflip_wins INTEGER NOT NULL DEFAULT 0,
  coinflip_jackpots INTEGER NOT NULL DEFAULT 0,
  rps_wins INTEGER NOT NULL DEFAULT 0,
  rps_losses INTEGER NOT NULL DEFAULT 0,
  rps_net INTEGER NOT NULL DEFAULT 0,             -- lifetime rock-paper-scissors profit as a player
  rps_streak INTEGER NOT NULL DEFAULT 0,          -- current rock-paper-scissors win streak
  blackjack_hands INTEGER NOT NULL DEFAULT 0,
  blackjack_wins INTEGER NOT NULL DEFAULT 0,      -- hands that returned more than the stake (naturals included)
  blackjack_naturals INTEGER NOT NULL DEFAULT 0,
  blackjack_net INTEGER NOT NULL DEFAULT 0,       -- lifetime blackjack profit, the blackjack leaderboard
  minigame_net INTEGER NOT NULL DEFAULT 0,        -- lifetime profit from /dice and /wheel
  secret_cards INTEGER NOT NULL DEFAULT 0,        -- unused daily-drop cards (steal half of someone's workers)
  secret_last_target TEXT,                        -- who this player last used a card on (never the same person twice in a row)
  shield_cooldown_until INTEGER NOT NULL DEFAULT 0, -- no new shield can be bought before this time
  golden_until INTEGER NOT NULL DEFAULT 0,        -- Golden Ticket: x2 work/daily/worker income until this time
  crate_day INTEGER NOT NULL DEFAULT 0,           -- UTC day of the player's last mystery crate
  crate_count INTEGER NOT NULL DEFAULT 0,         -- crates opened on crate_day (daily cap)
  welcomed INTEGER NOT NULL DEFAULT 0,            -- 1 once the player has been shown the one-time welcome guide
  total_distance INTEGER NOT NULL DEFAULT 0,
  duel_wins INTEGER NOT NULL DEFAULT 0,
  duel_losses INTEGER NOT NULL DEFAULT 0,
  xp INTEGER NOT NULL DEFAULT 0,
  last_played_at INTEGER NOT NULL DEFAULT 0,
  daily_streak INTEGER NOT NULL DEFAULT 0,
  daily_streak_date TEXT NOT NULL DEFAULT '',
  weekly_xp INTEGER NOT NULL DEFAULT 0,
  weekly_wins INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS guessyear_channel_categories (
  guild_id TEXT NOT NULL,
  channel_id TEXT NOT NULL,
  categories_json TEXT NOT NULL DEFAULT '[]',
  PRIMARY KEY (guild_id, channel_id)
);

CREATE TABLE IF NOT EXISTS guessyear_duel_matchups (
  guild_id TEXT NOT NULL,
  user_a TEXT NOT NULL,
  user_b TEXT NOT NULL,
  wins_a INTEGER NOT NULL DEFAULT 0,
  wins_b INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (guild_id, user_a, user_b)
);

CREATE TABLE IF NOT EXISTS guessyear_achievements (
  guild_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  achievement_key TEXT NOT NULL,
  earned_at INTEGER NOT NULL,
  PRIMARY KEY (guild_id, user_id, achievement_key)
);

CREATE TABLE IF NOT EXISTS guessyear_daily (
  guild_id TEXT NOT NULL,
  date_key TEXT NOT NULL,
  event_id TEXT NOT NULL,
  correct_year INTEGER NOT NULL,
  message_id TEXT,
  PRIMARY KEY (guild_id, date_key)
);

CREATE TABLE IF NOT EXISTS guessyear_daily_guesses (
  guild_id TEXT NOT NULL,
  date_key TEXT NOT NULL,
  user_id TEXT NOT NULL,
  guess_year INTEGER NOT NULL,
  guessed_at INTEGER NOT NULL,
  PRIMARY KEY (guild_id, date_key, user_id)
);

CREATE TABLE IF NOT EXISTS guessyear_referrals (
  guild_id TEXT NOT NULL,
  invited_user_id TEXT NOT NULL,
  inviter_user_id TEXT NOT NULL,
  joined_at INTEGER NOT NULL,
  rewarded INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (guild_id, invited_user_id)
);

CREATE TABLE IF NOT EXISTS bot_dm_optout (
  user_id TEXT PRIMARY KEY,
  opted_out INTEGER NOT NULL DEFAULT 0,
  updated_at INTEGER NOT NULL
);

-- -------------------------
-- Ask Historians forwarding (triggered by @mentioning the bot, or by a
-- moderator's "Ask Historians" context-menu action — no more passive
-- channel-watching/timer/reminder flow).
-- -------------------------

-- Replaces the old askhist_watch table (dropped below): that table's
-- watching/reminded states and reminder_* columns no longer apply now that
-- forwarding happens immediately on an explicit trigger instead of after an
-- unanswered-question timer.
DROP TABLE IF EXISTS askhist_watch;

CREATE TABLE IF NOT EXISTS askhist_forward (
  id INTEGER PRIMARY KEY AUTOINCREMENT,

  guild_id TEXT NOT NULL,
  channel_id TEXT NOT NULL,
  message_id TEXT NOT NULL,
  author_id TEXT NOT NULL,
  question_text TEXT NOT NULL,

  created_at INTEGER NOT NULL,

  -- new, escalated, resolved
  status TEXT NOT NULL DEFAULT 'new',

  escalated INTEGER NOT NULL DEFAULT 0,
  escalated_by_user_id TEXT,
  escalated_at INTEGER,
  historian_request_message_id TEXT,

  resolved INTEGER NOT NULL DEFAULT 0,
  resolved_by_user_id TEXT,
  resolved_at INTEGER,

  updated_at INTEGER NOT NULL,

  UNIQUE (guild_id, message_id)
);

CREATE INDEX IF NOT EXISTS idx_askhist_forward_guild_status ON askhist_forward(guild_id, status);
CREATE INDEX IF NOT EXISTS idx_askhist_forward_request_msg ON askhist_forward(guild_id, historian_request_message_id);

-- Anti-spam cooldown for triggering an "Ask Historians" forward (by mention
-- or by pressing a button); shared across trigger types.
CREATE TABLE IF NOT EXISTS historian_ping_cooldowns (
  guild_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  last_ping_at INTEGER NOT NULL DEFAULT 0,
  daily_count INTEGER NOT NULL DEFAULT 0,
  daily_reset_at INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (guild_id, user_id)
);

-- Internal KPI tracking: one row per Historian response to a forwarded/escalated question.
CREATE TABLE IF NOT EXISTS historian_responses (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  guild_id TEXT NOT NULL,
  watch_id INTEGER,
  question_message_id TEXT NOT NULL,
  historian_user_id TEXT NOT NULL,
  response_message_id TEXT NOT NULL,
  responded_at INTEGER NOT NULL,
  after_official_request INTEGER NOT NULL DEFAULT 0,
  UNIQUE (guild_id, watch_id, historian_user_id, response_message_id)
);

CREATE INDEX IF NOT EXISTS idx_historian_responses_guild_user ON historian_responses(guild_id, historian_user_id);
CREATE INDEX IF NOT EXISTS idx_historian_responses_watch ON historian_responses(guild_id, watch_id);

-- -------------------------
-- Topic of the Day
-- -------------------------

-- Append-only log: doubles as the "already posted automatically today" guard
-- (auto=1 rows) and the no-repeat-until-the-pool-cycles history for topic selection.
CREATE TABLE IF NOT EXISTS topic_of_day_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  guild_id TEXT NOT NULL,
  channel_id TEXT NOT NULL,
  topic_id TEXT NOT NULL,
  message_id TEXT,
  posted_at INTEGER NOT NULL,
  date_key TEXT NOT NULL,
  auto INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_topic_of_day_log_guild_date ON topic_of_day_log(guild_id, date_key);
CREATE INDEX IF NOT EXISTS idx_topic_of_day_log_guild_posted ON topic_of_day_log(guild_id, posted_at);

-- -------------------------
-- Book source submissions (/submit)
-- -------------------------

CREATE TABLE IF NOT EXISTS source_submissions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,

  guild_id TEXT NOT NULL,
  user_id TEXT NOT NULL,

  title TEXT NOT NULL,
  authors TEXT NOT NULL, -- ";"-joined full names, as submitted
  publisher TEXT NOT NULL,
  year INTEGER NOT NULL,
  original_year INTEGER,
  era TEXT NOT NULL DEFAULT 'WORLDWARS', -- era code (see book_sources.py's ERA_DEFS); picks the destination thread
  topic TEXT NOT NULL, -- WW2 sub-topic code; '' (not used) outside the WORLDWARS era
  secondary_topic TEXT,
  covers TEXT NOT NULL,
  type TEXT NOT NULL,
  link TEXT,

  filename_author TEXT,
  filename_short_title TEXT,
  file_ext TEXT,

  status TEXT NOT NULL DEFAULT 'pending', -- pending, approving, approved, rejected

  review_message_id TEXT,
  forum_thread_id TEXT, -- the shared era/topic thread the approved post went into
  forum_message_id TEXT, -- the specific message posted for this submission within that thread
  reviewer_id TEXT,
  reject_reason TEXT,

  created_at INTEGER NOT NULL,
  decided_at INTEGER
);

CREATE INDEX IF NOT EXISTS idx_source_submissions_guild_status ON source_submissions(guild_id, status);
CREATE INDEX IF NOT EXISTS idx_source_submissions_user_status ON source_submissions(guild_id, user_id, status);
CREATE INDEX IF NOT EXISTS idx_source_submissions_review_msg ON source_submissions(guild_id, review_message_id);

-- -------------------------
-- Time capsule (/timecapsule)
-- -------------------------

CREATE TABLE IF NOT EXISTS time_capsule_entries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,

  guild_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  message TEXT NOT NULL,

  created_at INTEGER NOT NULL,
  unlock_at INTEGER NOT NULL,

  revealed INTEGER NOT NULL DEFAULT 0,
  revealed_at INTEGER
);

CREATE INDEX IF NOT EXISTS idx_time_capsule_due ON time_capsule_entries(guild_id, revealed, unlock_at);

-- -------------------------
-- Candy event (/candy ...)
-- -------------------------

CREATE TABLE IF NOT EXISTS candy_users (
  guild_id TEXT NOT NULL,
  user_id TEXT NOT NULL,

  candy INTEGER NOT NULL DEFAULT 1000,
  multiplier INTEGER NOT NULL DEFAULT 1,
  worker_count INTEGER NOT NULL DEFAULT 0,

  stealing_attempts INTEGER NOT NULL DEFAULT 0,
  stolen_from INTEGER NOT NULL DEFAULT 0,
  gifts_claimed INTEGER NOT NULL DEFAULT 0,
  work_count INTEGER NOT NULL DEFAULT 0,
  gambling_count INTEGER NOT NULL DEFAULT 0,
  steals_won INTEGER NOT NULL DEFAULT 0,
  daily_streak INTEGER NOT NULL DEFAULT 0,
  best_streak INTEGER NOT NULL DEFAULT 0,

  shield_until INTEGER NOT NULL DEFAULT 0,
  last_work_ts INTEGER,
  last_daily_ts INTEGER,

  PRIMARY KEY (guild_id, user_id)
);

-- One row per guild per UTC day on which the daily card has dropped, so it drops exactly once a day, restarts included.
CREATE TABLE IF NOT EXISTS candy_secret_drops (
  guild_id TEXT NOT NULL,
  day INTEGER NOT NULL,
  PRIMARY KEY (guild_id, day)
);

-- The server-wide Candy Jar (cogs/candy_party.py): candy poured in so far, and the Sugar Rush that filling it starts.
CREATE TABLE IF NOT EXISTS candy_jar (
  guild_id TEXT PRIMARY KEY,
  amount INTEGER NOT NULL DEFAULT 0,
  rush_until INTEGER NOT NULL DEFAULT 0,  -- /work and /daily pay double until this time
  fills INTEGER NOT NULL DEFAULT 0
);

-- The lottery pot is derived from tickets (TICKET_PRICE candy each), so there is no separate pot row.
CREATE TABLE IF NOT EXISTS candy_lottery_tickets (
  guild_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  tickets INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (guild_id, user_id)
);

-- Candy shop: items are added by server managers at runtime. role_id set = buying grants that role;
-- otherwise it's a "perk" recorded in the buyer's inventory. stock NULL = unlimited.
-- Removing an item is a soft delete (active=0) so existing inventories keep their names.
CREATE TABLE IF NOT EXISTS candy_shop_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  guild_id TEXT NOT NULL,
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  price INTEGER NOT NULL,
  role_id TEXT,
  stock INTEGER,
  available_until INTEGER,  -- NULL = always available; otherwise a unix time after which it can't be bought
  active INTEGER NOT NULL DEFAULT 1,
  created_at INTEGER NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_candy_shop_name ON candy_shop_items(guild_id, name COLLATE NOCASE) WHERE active=1;

CREATE TABLE IF NOT EXISTS candy_inventory (
  guild_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  item_id INTEGER NOT NULL,
  quantity INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (guild_id, user_id, item_id)
);

-- One row per goal a player has completed (see GOALS in cogs/candy.py). The unique key makes
-- the reward payable exactly once, even if two commands complete the goal at the same moment.
CREATE TABLE IF NOT EXISTS candy_goals (
  guild_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  goal_id TEXT NOT NULL,
  achieved_at INTEGER NOT NULL,
  PRIMARY KEY (guild_id, user_id, goal_id)
);

-- Rock-paper-scissors: candy held in escrow while a match is live (player stakes and spectator bets). Rows exist only
-- during a match; they are deleted when it settles or is refunded, and any left over after a restart are refunded.
CREATE TABLE IF NOT EXISTS candy_rps_escrow (
  match_id TEXT NOT NULL,
  guild_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  kind TEXT NOT NULL,        -- 'player' or 'spec'
  backing TEXT,              -- spectators: the player they bet on
  amount INTEGER NOT NULL,
  created_at INTEGER NOT NULL,
  PRIMARY KEY (match_id, user_id, kind)
);

-- Audit trail of rock-paper-scissors matches that were played to a result. It feeds the moderator log's
-- "same two players again" flag, and gives moderators something to look back at.
CREATE TABLE IF NOT EXISTS candy_rps_matches (
  match_id TEXT PRIMARY KEY,
  guild_id TEXT NOT NULL,
  winner_id TEXT NOT NULL,
  loser_id TEXT NOT NULL,
  stake INTEGER NOT NULL,
  spectator_total INTEGER NOT NULL DEFAULT 0,  -- all spectator bets placed on the match
  fee INTEGER NOT NULL DEFAULT 0,
  outcome TEXT NOT NULL,                        -- 'win' or 'forfeit'
  finished_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_candy_rps_matches_pair ON candy_rps_matches(guild_id, finished_at);

-- A blackjack hand in progress. The stake is taken from the player's balance when the hand starts and sits here until the
-- hand is settled or refunded; settling deletes the row in the same transaction that pays out, so a hand can only ever
-- be paid once, and anything left over after a restart is simply given back.
CREATE TABLE IF NOT EXISTS candy_blackjack_hands (
  hand_id TEXT PRIMARY KEY,
  guild_id TEXT NOT NULL,
  user_id TEXT NOT NULL,
  stake INTEGER NOT NULL,
  created_at INTEGER NOT NULL
);
