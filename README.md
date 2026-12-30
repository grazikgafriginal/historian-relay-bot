# Historians of the House Team Bot (discord.py 2.x)

A Discord bot for history servers:
- Users submit questions via `/askhist` in approved channels
- Bot posts a visible origin message + optional thread
- Bot forwards a workflow embed to `#verified-historians` or (optional) a mod queue
- Verified historians/mods can Claim / Unclaim / Needs Context / Close / Publish Answer (reply-based or modal)
- Approved answers are reposted to the original thread (preferred) or origin channel
- SQLite persistence + restart recovery (views reattached)
- Forwards a message to the Historians when the bot is @-mentioned (see below)

## Setup

### 1) Create a bot + invite
Enable:
- `applications.commands`
- `bot`
- (Recommended) `Read Message History`, `Send Messages`, `Embed Links`, `Manage Threads`

### 2) Install
```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 3) Configure environment
Create `.env`:

### 4) Run
```bash
python -m historian_relay_bot.bot
```

### Tests
`pytest` (added as a dev-only dependency) covers the `/submit` filename and post-format
pure functions:
```bash
pytest
```

## Usage
- `/askhist question:<text> tag:<optional> era:<optional>`
- `/askhist_status id:<number>`
- `/askhist_cancel id:<number>`
- Moderation:
  - `/askhist_blacklist user:<user> reason:<optional>`
  - `/askhist_unblacklist user:<user>`
  - `/askhist_config`
  - `/Put events in historian_relay_bot/data/guessyear_events.json`

Commands:

!guessyear

!guessyear status

!guessyear stop (mods)

!hint

guess by typing 1066 etc

## 8-ball
`/8ball question:<text>` or `!8ball <text>` — the classic Magic 8-Ball, 20 answers
(10 affirmative, 5 non-committal, 5 negative), echoing the question back as a quote
above the answer. Works with statements too, not just questions ending in "?".

## Notes
- Reply-based publish: post your answer as a reply to the forwarded embed in the historians channel, then press “Publish Answer”.
- Restart recovery: bot re-edits tracked queue/hist messages to reattach views.

## Ask Historians via mention
**Disabled by default** (`ASKHIST_MENTION_ENABLED=false`) — an `@mention` alone doesn't
guarantee the message is an actual historical question, so this produced false-positive
forwards in practice. Set `ASKHIST_MENTION_ENABLED=true` to turn it back on.

When enabled: @-mention the bot together with a question anywhere in the server and it's
forwarded to the Historians immediately — no waiting, no in-channel reminder,
no DM. The mention itself is the explicit signal; there's no passive
channel-watching or heuristic question-detection to get wrong.

```
@HistorianBot why did the Western Roman Empire fall when it did?
```

The bot strips its own mention from the text, creates a tracking record, and
posts a Historian Request pinging `VERIFIED_HISTORIAN_ROLE_ID` in
`HISTORIANS_CHANNEL_ID` — then replies to confirm.

You can also ask the question first, then come back later and just **reply to
your own message with a mention** instead of retyping it:

```
[earlier] why did the Western Roman Empire fall when it did?
[later, as a reply to the above] @HistorianBot
```

The *original* message is what gets forwarded (with its own jump link), not
the reply — so a bare "@HistorianBot" works fine. Adding extra text in the
reply (e.g. "@HistorianBot can you also cover the economic angle?") carries
that through as additional context alongside the original question. This
only applies to replying to your *own* message — replying to someone else's
message and mentioning the bot forwards your own reply text instead (to
forward someone else's message, a moderator can use the context-menu action
below). Mentioning the bot with nothing to forward (no text in the mention,
and no resolvable original question) just gets a short nudge; nothing is
forwarded.

When a Historian replies (to the original message or to the Historian
Request), the request is marked resolved and the response is logged for
future KPI reporting — nothing is ever shown publicly. A "✅ Mark Resolved"
button on the request itself is a manual fallback.

Moderators (`MOD_ROLE_ID`) can also forward *any* message via the
**Ask Historians** message context-menu action (right-click a message →
Apps → Ask Historians) — useful for a question that wasn't addressed to the
bot, or where the asker forgot to mention it. Moderators bypass the
cooldown/cap below.

Anti-spam, so the Historian role can't be repeatedly pinged:
- A given question can only be forwarded once (further mentions/escalation attempts on an already-escalated question are rejected).
- Per-user cooldown + daily cap on triggering a forward.

Config (env or `CONFIG_JSON`):
- `ASKHIST_MENTION_ENABLED` (default `false`) — feature on/off switch. When `false`
  (the default), nothing in this section runs: no automatic @mention forwarding, no
  moderator context-menu action, and no reply-based resolution tracking.
- `ASKHIST_MENTION_COOLDOWN_MINUTES` (default `60`) — per-user cooldown between forwards triggered by mention.
- `ASKHIST_MENTION_MAX_PER_DAY` (default `3`) — per-user daily cap on forwards triggered by mention.

## Topic of the Day
Posts an open-ended historical discussion prompt on a schedule — no correct
answer, just a reason for #history-general to talk. Topics are curated in
`historian_relay_bot/data/topics.json` (id/prompt/tag/era) and won't repeat
until the whole set has cycled through.

Config (env or `CONFIG_JSON`):
- `TOPIC_OF_DAY_ENABLED` (default `true`).
- `TOPIC_OF_DAY_CHANNEL_ID` (default unset = feature inert) — the channel to post in.
- `TOPIC_OF_DAY_HOUR_UTC` (default `14`) — the UTC hour after which the day's topic is posted.
- `TOPIC_OF_DAY_USER_COOLDOWN_MINUTES` (default `10`) — per-user cooldown on `/topic` below.

Moderators can post one immediately with `/topic_now [channel]`, regardless
of the schedule — handy for testing or for an impromptu topic.

Any user can run **`/topic [tag] [era]`** (or the prefix-command equivalent
**`!topic [tag] [era]`**, e.g. `!topic religion ancient`) at any time to get
a discussion topic posted right in the channel they're in — this doesn't
touch the daily schedule or count toward it, it's just "give the channel
something to talk about." Optional `tag`/`era` filters narrow the pick to a
theme; a per-user cooldown (shared between both command forms) keeps it from
being spammed. Unlike the scheduled post, `/topic`/`!topic` results aren't
pinned.

## Book source submissions (/submit)
Members submit book sources with **`/submit`** (a guild-scoped slash command —
see `GUILD_ID` below), picking which historical **era** the source covers.
Moderators review each one in a private channel and, once approved, it's
posted into that era's existing forum thread as a new message in the fixed
post format, with the original file re-uploaded under a standardized
filename. No native Discord forum tags are used — the thread itself is the
category.

### Eras
| Era code | Label | Filename prefix |
|---|---|---|
| `BRONZE` | Bronze Age (c. 3000 BCE – c. 1050 BCE) | `BRONZE-` |
| `IRON` | Iron Age (c. 1050 BCE – c. 500 CE) | `IRON-` |
| `ARCHAIC` | Archaic Greece (776 BCE – 476 CE) | `ARCHAIC-` |
| `CLASSICAL` | Classical Antiquity (480 BCE – 476 CE) | `CLASSICAL-` |
| `MIGRATION` | Migration Period (300 – 700) | `MIGRATION-` |
| `MEDIEVAL` | Middle Ages (476 – 1453) | `MEDIEVAL-` |
| `EARLYMODERN` | Early modern period (1453 – 1789) | `EARLYMODERN-` |
| `LONG19` | Long nineteenth century (1789 – 1914) | `LONG19-` |
| `WORLDWARS` | World Wars (1914 – 1945) | `SOURCE_TOPIC_PREFIX` (default `WW2-`) |
| `COLDWAR` | Cold War (1945 – 1991) | `COLDWAR-` |
| `POSTMOD` | Postmodernity (1991 – present) | `POSTMOD-` |

The WW2 sub-topic dropdown (`GEN`, `EAST`, `ECON`, …) is available for every
era, not just `WORLDWARS` — it's entirely optional, shown in the post's
`**Topic:**` line whenever set, and never required or rejected based on era.
Add new eras in `ERA_DEFS` at the top of `cogs/book_sources.py`.

Flow:
1. `/submit` validates the input (reporting every problem at once if there
   are several) and checks the submitter isn't over their pending-submission
   cap or re-submitting a duplicate (same normalized author surname + main
   title).
2. On success, the submission is saved as `pending` and posted to
   `REVIEW_CHANNEL_ID` with a formatted preview, the file re-uploaded under
   its generated filename (if one was attached), and **Approve** / **Reject**
   / **Edit filename** buttons — restricted to `REVIEWER_ROLE_ID`.
3. **Approve** posts the formatted content + file into that era's thread
   (`ERA_THREAD_IDS`) as a new message; **Reject** asks for a reason and DMs
   the submitter; **Edit filename** lets a reviewer tweak the
   author/short-title parts before approval.
4. Buttons keep working across restarts, and a submission can only be
   decided once (guarded with atomic status transitions).

### Config (env or `CONFIG_JSON`)
- `GUILD_ID` (required) — the guild `/submit` is registered to.
- `REVIEW_CHANNEL_ID` (required) — private text channel reviewers see submissions in.
- `ERA_THREAD_IDS` (required) — one destination thread per era code, as `CODE:threadid` pairs
  separated by commas, e.g. `WORLDWARS:1553771786796011600,COLDWAR:...,MEDIEVAL:...` — all 11
  eras need an entry. Each value is the forum **post/thread itself** (not the parent forum
  channel). Developer Mode on → right-click the thread → Copy Thread ID.
- `REVIEWER_ROLE_ID` (required) — role allowed to Approve/Reject/Edit filename.
- `MAX_PENDING_PER_USER` (default `3`) — per-user cap on simultaneous pending submissions.
- `ALLOWED_EXTENSIONS` (default `pdf,epub`) — allowed file extensions for the optional attachment.
- `SOURCE_TOPIC_PREFIX` (default `WW2-`) — filename prefix for the `WORLDWARS` era specifically
  (e.g. `WW2-ECON_Tooze_2006_...`); every other era's prefix is fixed in `ERA_DEFS`.

If an `ERA_THREAD_IDS` entry is missing or misconfigured (e.g. set to the parent forum channel
instead of a specific post), the bot logs a specific, actionable warning on startup for that era,
and Approve fails with the same message instead of posting anywhere wrong.

### Bot permissions needed
Send Messages, Send Messages in Threads, Attach Files, Embed Links.

### Railway deployment note
SQLite (`DATABASE_PATH`) needs to live on a **mounted volume** — without one, the database (and
every pending/approved submission) is lost on every redeploy.

## Anniversary features
Standalone, GuessYear-independent features:

- **`/anniversary`** (+ `!anniversary`) — a celebration card showing how long the server has
  existed (computed from Discord's own server-creation date, so it stays accurate every year,
  not just once), current member count, and a random fun fact comparing the server's age to a
  real historical span of similar length (e.g. "That's about as long as World War I lasted").
- **`/timecapsule message:<text> years:<1-10, default 1>`** (or **`!timecapsule <text>`**, always
  1 year) — seals a message that's publicly revealed in `TIME_CAPSULE_CHANNEL_ID` once the chosen
  number of years has passed. Capped at 3 pending capsules per user. Inert (replies that it isn't
  set up) until `TIME_CAPSULE_CHANNEL_ID` is configured.
- **`/tenure`** (+ `!tenure`) — shows how long the caller has been a member relative to the
  server's entire history (e.g. "that's 42% of this server's entire history"), plus a tenure
  nickname from "Fresh Meat 🐣" (under a month) up to "Old AF 💀" (4+ years). No role involved.
- **`/oldtimers`** (+ `!oldtimers`) — a leaderboard of the 10 longest-serving members still in
  the server, ranked by join date. Mentions render as text; nobody actually gets pinged.

Config (env or `CONFIG_JSON`):
- `TIME_CAPSULE_CHANNEL_ID` (optional) — channel revealed capsules get posted to.

## Candy event (`/candy`)
A seasonal candy economy, ported from the HOE-bot Christmas event. **Off unless `CANDY_ENABLED=true`**
(turn it back off when the season ends — balances stay in the database). Everything lives under one
group, usable as `!candy <command>` and, for the rarer ones, `/candy <command>` (bare `!candy` shows a
balance; `/candy help` explains it in Discord):

| Command | What it does |
| --- | --- |
| `balance [member]` | Balance card: candy, income per hour, multiplier, daily streak, lucky-flip bonus, shield (see "Guidance" below). New accounts start with 1000 candy. |
| `goals` | An eleven-step path through the economy (First Shift → Daily Grind → Hired Help → Nest Egg → Feeling Lucky → Sticky Fingers → Climbing the Ladder → Dedicated → Small Business → Candy Baron → Maxed Out). Each pays a one-time bonus (50 up to 8,000) and the ▶️ marks the next one to go for. They complete automatically as you play, and anyone who had already reached one before goals existed is paid the next time they use a candy command. |
| `leaderboard [board]` | Top 10 with an optional board: **`candy`** (richest, default; shows multiplier/workers), **`coinflip`** (biggest *net* coinflip winnings: everything won minus everything lost, with win rate and jackpots) or **`rps`** (net rock-paper-scissors winnings with W-L record) or **`blackjack`** (net blackjack winnings with hands won and naturals). If you're outside the top 10 the footer shows your rank. Mentions render as names without pinging. Coinflip, RPS and blackjack boards start counting from the update (earlier results weren't recorded). |
| `work` | Every 5 min: 60–120 × multiplier candy (1-in-101 chance of a rare gem: `(n+20) × 20`). |
| `daily` | Every 20h: 600–1800 × multiplier candy. Claim again within 48h to build a **streak**: +10% per consecutive day, up to +100%. Miss the window and it resets (your best is kept). |
| `hire [n]` (old name `buy_worker` still works as `!candy buy_worker`) | Hire workers, with **no limit**. Each earns **50 × your multiplier** candy per hour. The first costs 100, and the price **climbs faster the more you own**: the worker you buy while owning *k* costs `100 + 25·k + k²/10` (so #10 costs 330, #100 costs 3,600, #300 16,600, #700 66,600 and #1,000 about 125,000). At 1× the first pays for itself in about 2 hours, the 100th in 3 days, the 300th in about 2 weeks and the 700th in about 55 days, so growth slows on its own without a cap; a higher multiplier makes every worker pay back that many times faster. (A technical ceiling of a million exists only to keep the numbers inside what Discord and the database can hold.) Your balance card shows your hourly income. |
| `upgrade` | +1 multiplier (max 10) for 2000 + 1000 × current multiplier: 3,000 for the first, climbing gently to 11,000 for the last (63,000 in all). The multiplier boosts `work`, `daily` and worker pay. |
| `steal <member> <amount>` | One attempt every **5 minutes** per thief (refused tries, such as a shielded target, don't count). Success chance is a logistic curve centred on 1/5 of the victim's balance (a fifth = coin flip, much more ≈ hopeless), minus 1% per earlier attempt. Fail and you pay the victim a fine of twice what you tried to take (at least 10, at most 300, never more than you have). |
| `shield <hours>` | Blocks stealing and the daily card for **up to 24 hours**. It is expensive: 100 candy per hour plus **half of what your workers earn per hour** (workers × multiplier × 50). After the shield ends there is a **24 hour cooldown** before you can buy another, so nobody can stay shielded all the time. You can't buy one while shielded. Your balance card shows when the next one can be bought. |
| `pardon` | Clears your stealing-attempt penalty for 1000 candy. |
| `pay <member> <amount>` | Send candy to someone. |
| `coinflip <amount>` | Double your bet or lose it, with a **🎰 jackpot**: 1 in 50 wins pays **triple** instead. You win **50.98%** of flips and lose 49.02%, which on average gains players about **+4%** of every bet (the exactly fair chance would be 49.02%; this is its mirror image, chosen on purpose). There is no cooldown, so a patient player can grind candy here: watch `/candystats`, and if the economy inflates set `COINFLIP_WIN_CHANCE` in `cogs/candy.py` back to the fair `1 / (2 + (JACKPOT_MULT - 1) / JACKPOT_ODDS)`. On top of that is a **🍀 daily lucky bonus**: each UTC day, the first **2,000 × your multiplier** candy you wager earns **+20%** extra on *wins* (the pool is used up by wins and losses alike, and a bet that straddles the limit only gets the bonus on the part inside it). That's worth at most about 196 candy a day in expectation at 1× (roughly 16% of a `daily`, and it scales with your multiplier), and wagering more doesn't increase it, so it rewards flipping a little each day without being farmable. Your balance card shows how much of today's pool is left. |
| `ticket <n>` / `pot` | Lottery tickets at 25 candy each; the pot is the sum of all tickets. |
| `shop` · `buy <item>` · `inventory [member]` | Spend candy. `buy` autocompletes item names (or use the `#number` from `shop`). Role items grant the role instantly and can be bought once; perks are repeatable and recorded in your inventory. |
| `shop_seed` · `shop_add` · `shop_remove` | Server managers only (see "The shop" below). |
| `draw` · `grant <member> <amount>` · `reset [confirm]` | Server managers only (`Manage Server`): draw the lottery, give free candy, reset every balance to 1000 × multiplier. |
| `grantmany <amount> <members…>` | Server managers only: give the same amount to up to 50 members at once (`!givemany` also works). List them as mentions or user IDs separated by spaces. It shows the names and the total first and pays only after you press **Give candy**. |

### Coin toss animation (`/flip`)
A flip first posts "Flipping the coin…" with a short animated GIF of a coin tossed into the air (about 2 seconds). It lands on **H**
(you won), **T** (you lost) or a **star** (the 3x jackpot). It is the same gold coin every time, so the colour never gives the result away; only the letter does. Then the same message is edited into the normal result card and the
picture is removed, so the channel isn't left with a big image. The flip is settled and paid before the animation starts, so
it is only presentation. The three GIFs are built on first use in a background thread (about 0.05s each) and cached; if one can't be
built, the result card simply appears at once.

### The daily card (`/secret`)
Once a day a card called **Secret Hitler** (the name is `SECRET_CARD_NAME` in `cogs/candy.py`) drops in one of the
`CANDY_DROP_CHANNEL_IDS` channels, at a time that changes every day (between 10:00 and 22:00 UTC). The first member to press
**Take it** gets it; an unclaimed card vanishes after two hours. There is exactly one drop per day: it is recorded in the database,
so a restart can neither skip it nor repeat it. No drop channels configured means no drops.

- **Using it:** `/secret @member` (or `!secret`, `!sh`) spends one card to move **half of that member's workers to you** (rounded down, always at least one), announced in
  the channel. The other half stays with them, so no worker is destroyed.
- **What stops it:** a shield (the card is kept), a target with no workers, or no card. **You can't use it on the same person twice
  in a row**: use it on someone else first (the rule is per card holder, and only a successful use counts). It can't be used on
  yourself or a bot. The card is only spent when the theft actually happens, and the whole move is one database step.
- **Seeing it:** `/bal` shows "Holding N card(s)" when you have one. Managers can use `/secretdrop [channel]` to drop a card in the current (or a chosen)
  channel immediately (it doesn't count as the day's drop), which is handy for testing.

### Golden Ticket and Mystery Crate (`cogs/candy_golden.py`)
- **Golden Ticket:** a rare drop in the `CANDY_DROP_CHANNEL_IDS` channels (about one every 3 days on average, checked every 10 minutes, so it can
  be a lot sooner or later). The first member to press **Grab it** gets **x2 on `/work`, `/daily` and worker pay for 24 hours**; `/bal` shows
  it while it runs. Only one unclaimed ticket is up at a time, and a member whose ticket is still running can't take another (the button
  tells them and leaves it for others). Unclaimed tickets vanish after an hour. Managers can use `/goldendrop [channel]` to drop one.
- **Mystery Crate:** `/crate` (`!crate`) costs **1,000 candy** for a random prize, up to 10 a day (UTC). Prizes: 300 (44%), 700 (30%),
  1,500 (15%), 3,500 (5%), **10,000 jackpot (1%)**, a free worker (2.5%) or a Secret Hitler card (2.5%; paid as 1,500 candy if you already hold
  one). The average prize is a little under the price, so it also drains candy from the economy. Tune `CRATE_PRIZES` / `CRATE_PRICE` in the cog.

### Candy Piñata and Candy Jar (`cogs/candy_party.py`)
- **Candy Piñata:** drops in the `CANDY_DROP_CHANNEL_IDS` channels (about one every 8 hours on average). Anyone can press **Swing!** once
  every 5 seconds, and it bursts after 15 hits. The pot is **2,000 + 300 per player**, split evenly between everyone who hit it, and the
  final hit gets **+500**. If nobody swings for 10 minutes, those who did split the pot (no final bonus). Only one piñata is up at a time.
  Managers can use `/pinatadrop [channel]` to drop one. A piñata that is up when the bot restarts is lost (nothing was paid or taken).
- **Candy Jar:** `/jar` shows the server's jar and `/jar <amount>` pours candy in. When it holds `CANDY_JAR_GOAL` (default 100,000) it
  empties and a **Sugar Rush** starts: `/work` and `/daily` pay double for everyone for an hour (on top of a Golden Ticket; worker pay is
  not affected). Only what the jar still needs is taken, and filling it again during a rush adds another hour.

### Year-end results: `/wrapped` (`cogs/candy_wrapped.py`)
Server managers only. Prints the richest players, most successful steals, most robbed, coinflip losers and winner (net results), most
`/work` shifts and the candy in circulation, without bots. The counters carry no dates, so run it on 31 December.

Workers earn 50 candy an hour each, so losing half a big set hurts: a shield is the defence (up to a day, then a cooldown), and `/candystats` will show if this
is shifting the economy too much.

### Quick game: `/wheel` (also `!wheel`)
An instant game with a bet of at least 10 candy and **no maximum** (just your balance). It is settled in one atomic step before
anything is shown (the same one-step guarantee as blackjack), and they obey the same channel limits as the rest of the event.

- **`/wheel <bet>`**, a prize wheel with 24 equal slices: 8 of 0x, 8 of 0.5x, 3 of 1x, 4 of 1.5x and one 10x. It returns **95.8%** on
  average (23/24), so it is a small candy sink and the 10x is a real event. Half a candy rounds down.
  The picture is an **animated GIF**: the wheel spins fast, slows down and stops with the winning slice under the pointer (about
  2.5 seconds). The message first goes out without the result, so the text doesn't spoil the spin, and is edited with the result
  once the wheel has stopped. The game itself is paid the moment you spin. Each GIF takes about a quarter of a second of CPU to
  build (in a background thread, so the bot never stalls) and is cached per slice, so it costs next to nothing on a small host;
  if it can't be built, the still picture and result appear at once.

Both count toward the "Feeling Lucky" goal, and `/candystats` shows how much it has taken or paid out.

### Economy stats (`/candystats`)
Server managers only, private reply: players and how many were active in the last 24h, candy in circulation (total, average,
richest), workers hired, the lottery pot, what the bot has won or lost at coinflip, blackjack and RPS (+ means players lost
overall), and the richest five. Use it to see whether the economy is inflating before it gets out of hand.

### Short commands
The everyday commands are top-level, as slash or `!` commands: `work`, `daily` (`!claim` works too), `bal`, `flip`, `pay`,
`steal`, `shop`, `buy`, `top`, `inv`, `hire`, `upgrade` and, for server managers, `grant` (`!give`). In the slash menu each is listed **once**, under its short name: the
long `/candy work`-style duplicates are removed. The rarer ones stay under `/candy` (`goals`, `help`, `ticket`, `pot`, `shield`,
`pardon` and the other manager commands). The `!` side is unchanged and accepts the long names as aliases (`!candy work`, `!balance`,
`!coinflip`/`!cf`, `!leaderboard`/`!lb`, `!inventory`, `!buy_worker`, `!blackjack`). GuessYear's daily challenge is
`!dailyguess` / `!dg`. Set `CANDY_SHORTCUTS_ENABLED=false` to turn the short forms off (the long `/candy ...` entries then
come back), for example if another bot in the server answers the same `!` words; the hints in cards will still name the short
commands, so only do that if you have to.

### Guidance for players
The economy is meant to explain itself:

- **Your balance card (`/bal`) has "What next?"** (everyday replies like `/work` stay short and don't repeat it): what is **ready now**
  (`work`, `daily`), what is on cooldown with a live "ready in…" timer, and the **next unfinished goal** from `/candy goals`
  with its progress and bonus. When every goal is done it points at the leaderboard, `/bj` and `/rps` instead.
  Someone else's card (`/candy balance @member`) stays a plain stat card.
- **Streak warning.** If daily is ready and a streak of 2+ days will lapse within 12 hours, "What next?" says so with a live
  countdown ("⚠️ Claim `/candy daily` or lose your 5-day streak").
- **Blackjack replay hint.** A finished hand's footer shows your balance and the command to repeat the same bet
  (`again: /bj 100`), when you can still afford it.
- **"What to buy"** on your own card: the next worker's price, its income per hour and how long it takes to pay for itself,
  and the next upgrade's price with what it adds (per `work`, and per hour from your workers). A ✅ marks what you can afford right now. Also only on `/bal`. It disappears once workers and multiplier are both maxed.
- **A tidier card.** Everyday replies (`work`, `pay`, ...) are the title plus three short lines (balance, income and multiplier,
  streak and shield) with your avatar as a thumbnail; a newcomer's first reply adds the one-time welcome, and finishing a goal adds
  "Goal complete!". `/bal` is the full card: it adds the lucky-flip line, a small trivia footer (gifts, steal attempts, times
  robbed), "What next?" and "What to buy". A coinflip result also gets the lucky-flip line and footer.
- **Bigger section headings.** Sections on cards, help, stats and the shop panel are `###` headings inside the embed text (field names
  can't be resized and look tiny), so "What next?", "What to buy" and the help sections stand out.
- **Few emojis.** Cards and embeds use plain text. What is left is deliberate: the medals on leaderboards, ✅ for finished goals and
  affordable items, the rock/paper/scissors throws, and the claim button. The moderator log keeps its icons.
- **Easier-to-scan layouts everywhere.** Leaderboards put the name and the number on one line with the small print under it;
  `goals` spells out only the next goal and keeps the rest to one short line each; shop items are a headline (name, price) with the
  description and stock/role/deadline beneath; `/candy help` is split into Earn / Spend / Gamble / Mischief; the blackjack embed no
  longer repeats the cards as text under the table picture (they are in the image's alt text, and come back as text only if the
  picture can't be drawn); the rock-paper-scissors lobby and betting screens are shorter.
- **A one-time welcome** appears on a new player's first *successful* reply (an error doesn't use it up): the starting 1,000 candy
  and the three things to do first. Reading `/candy help` counts as the welcome. Accounts that existed before this update are
  never welcomed. `/candy help` itself opens with a three-step quick start.
- **"You need N more candy".** Anywhere a player can't afford something (workers, upgrade, shop, shield, tickets, coinflip,
  pay, pardon, `/rps` and `/bj` stakes, doubling and splitting) the message says exactly how much more they need, what it
  costs and what they have.

### The shop
Under the items, `/candy shop` shows a **🃏 Top blackjack players** panel: the top 3 by net blackjack winnings (with their record), your own
rank if you're further down, and a pointer to the full board. If nobody has played yet it invites people to try `/bj`.
The panel is cosmetic: if it ever can't be built, the shop is shown without it.

The shop starts empty; managers stock it from Discord, no redeploy needed. **`/candy shop_seed`** adds:

- five permanent **perks** you hand out by hand: Bragging Rights 200, Trivia Request 500, Server Shout-Out 750,
  Topic of the Day 1500, Golden Candy Trophy 5000 (only 3 exist);
- five **Christmas colour roles** that the bot *creates for you* with the right colours: Candy Cane Red,
  Evergreen, Frosty Blue, Gingerbread (1500–2000) and Gold Tinsel (4000, only 10). They go on sale only until
  the end of the season (December 31 by default if you run it in December; otherwise pass `until:YYYY-MM-DD`).
  Once the date passes they vanish from the shop automatically, but people who bought one **keep** their colour.

It's safe to run twice (duplicates are skipped) and every item can be removed. One manual step: new roles are
created at the *bottom* of your role list, so drag the colour roles above any other coloured roles you want
them to override, otherwise the colour won't show.

- `/candy shop_add name:<text> price:<n> [role:<@role>] [stock:<n>] [description:<text>]`
  - **With a `role`**, buying grants that role automatically (one per person). The bot needs **Manage Roles**,
    the role must sit *below the bot's highest role*, and it can't be a bot/integration role. For safety, roles
    with moderation permissions (Administrator, Manage Server/Roles/Channels/Messages/Webhooks, Kick, Ban,
    Timeout, @everyone mentions) are refused. If Discord rejects the grant, the buyer is refunded automatically.
  - **Without a `role`**, it's a *perk* (a shout-out, a custom emoji, anything you decide). Buyers get it in their
    inventory and, if `CANDY_SHOP_LOG_CHANNEL_ID` is set, a "someone needs to hand this out" notice is posted for mods.
  - `stock` limits total sales; the last unit can never be double-sold. The shop holds up to 25 items.
  - `until:YYYY-MM-DD` makes any item seasonal: it can't be bought after that day (UTC) and is retired
    automatically, so seasonal items never use up slots or block next year's item with the same name.
    With the slash command it's its own field. With `!candy shop_add`, `until` comes right after `stock`
    (`!candy shop_add "Snow Globe" 400 @role 20 2026-12-31`), and a description needs the slash form.
- `/candy shop_remove <item>` retires an item; people who already own it keep it.

Plus a **gift drop** posted hourly to a random drop channel: the first person to press the button
gets 1000–5000 candy.

Config (env or `CONFIG_JSON`; the channel lists are comma-separated ids):
- `CANDY_ENABLED` — `true` to load the feature (default off).
- `CANDY_COMMAND_CHANNEL_IDS` (optional) — only allow `/candy` commands in these channels (threads
  inherit their parent). Empty = anywhere. Server managers are never restricted.
- `CANDY_WORK_CHANNEL_IDS` (optional) — a separate allow-list for `/candy work`; empty = same as above.
- `CANDY_DROP_CHANNEL_IDS` (optional) — comma-separated channels the gift drops appear in. Every drop goes to one of them at random, never the same one twice in a row, so members have to watch several. Empty = no drops.
- `CANDY_DROP_INTERVAL_MINUTES` (optional, default 60) — time between gift drops. Each drop is also delayed by a random 0-50% of this, so the timing is unpredictable too.
- `CANDY_JAR_GOAL` (optional, default 100000) — candy needed to fill the Candy Jar and start a Sugar Rush.
- `CANDY_STEAL_COOLDOWN_SECONDS` (optional, default `300`) — how long a member waits between steal attempts. `0` turns the wait off.
- `CANDY_SHOP_LOG_CHANNEL_ID` (optional) — channel that gets a message for every shop purchase.
- `CANDY_RPS_LOG_CHANNEL_ID` (optional) — moderator log for rock-paper-scissors matches (see below).
- `CANDY_RPS_MAX_PAIR_MATCHES` (default `5`, `0` = no limit) — most `/rps` matches the same two players may play against each other within 24 hours (see below).

Deploying this adds a few columns to the existing candy tables automatically (existing balances, workers and shop
items are untouched).

Worker pay and gift drops skip the run that would fire at startup, so redeploying never hands out
free candy. Balances are per server and every spend is a single atomic database update, so
simultaneous commands can't overspend or push anyone negative.

### Rock-paper-scissors (`/rps`)
`/rps bet:<n> [opponent:@member]` (or `!rps 100 @member`) is a top-level command, separate from `/candy`
(which is close to Discord's 25-subcommand limit). It follows the candy channel restrictions.

1. **Challenge.** Post a challenge to one member, or leave `opponent` empty for an open one anyone can accept.
   Your stake is held in escrow straight away. Nobody accepts within 2 minutes (or you press Cancel) and you're refunded.
2. **Betting window (15s).** Once someone accepts, **spectators** press *Bet on <player>*, enter an amount, and their bet is
   escrowed. Betting closes **before the first throw**, so nobody can bet on a known result. Players can't bet on their own
   match, a spectator can only back one side, and total spectator bets are capped at 2× the stake each.
3. **Best of 3.** First to 2 round wins. Each round both players pick with buttons and **only you see your own pick**;
   ties replay. Not picking within 45s forfeits the match, and if neither player picks, everyone is refunded.
4. **Payout.** Two separate pools (and the reason is the safety of the whole thing):
   - **The duel pot:** the winner takes both stakes minus a 5% fee.
   - **The spectator pool:** bets on the winner's side get their bet back **plus a share of what the losing side's backers
     lost** (85% of it, split by bet size; 10% goes to the winning player as a bonus for a good show, 5% is the fee). Backers
     of the loser get nothing. If nobody backed one side there's nobody to win from, so every bet is simply refunded.

   Because backers only win what other backers lost, **no candy is ever created**: payouts plus the fee always equal exactly
   what went in (there's a property test for it). It also means the odds set themselves: if everyone backs the favourite the
   losing pool is tiny and backers get barely more than their bet back, while a lone backer of the underdog gets a lot. The
   betting card shows each side's live "returns ~N× if they win" and each player's W-L record and win streak so spectators can
   judge the form. Records are *displayed*, deliberately **not** used to set payouts: pricing by win rate invites players to
   lose on purpose to look weak and then cash in, and rock-paper-scissors win rates over a few games are mostly luck anyway.

Matches live in memory. Every staked or bet candy sits in a database escrow table until the match settles or is refunded, so a
restart or crash can't lose anyone's candy: anything left in escrow is refunded when the bot starts, and a clean shutdown
refunds in-flight matches. Dead buttons on an old match message simply do nothing.

#### Moderator log for `/rps` (`CANDY_RPS_LOG_CHANNEL_ID`)
Set this to a (moderator-only) channel and every match that was actually played gets an embed there: both players (as a mention
**and** the raw user id, so you can act on it), the stake, what the winner received and the fee, the round-by-round result, a
link to the match message, and every spectator's bet with the side they backed and what they got back. Matches that were
cancelled and refunded *after* starting are logged too; challenges nobody accepted are not (nothing happened). Nothing is
posted if the variable is unset, and a failing log channel can never delay or break a match or its payout.

Because the realistic way to abuse this game is *staging* a match (two friends agree who wins while a third bets big on it), the
log flags what looks suspicious, and the embed turns orange:
- 🔁 **the same two players keep meeting**: 3 or more matches between the same pair within 24 hours (counted from a small audit
  table of finished matches, so it survives restarts);
- 💰 **a large spectator pool**: spectators wagered 5× or more the players' stake;
- ⚠️ **a forfeit**: a player who throws the match by not picking.

These are prompts to look, not verdicts; plenty of friends legitimately rematch. The thresholds are constants at the top of
`candy_rps.py`.

**Looking a player up:** `/rpslog user:@member [against:@other]` (or `!rpslog @member`) is for server managers (Manage Server)
and answers privately. It shows the player's win-loss record and net candy, who they've played most over the last 7 days (with the
raw ids), and their last 10 matches (newest first, with the stake, the spectator crowd and forfeits). Add `against:` to see only
the matches between two specific people, which is the quickest way to check a 🔁 flag. Per-match details are recorded from the
moment the audit log was added; earlier matches only count in the record.

**Hard limit against staged matches:** the same two players can play at most `CANDY_RPS_MAX_PAIR_MATCHES` (default 5) matches
against each other per rolling 24 hours. The limit is checked when someone challenges a specific member and again when an open
challenge is accepted, so nobody is charged for a match that can't happen, and anyone else can still take the challenge. Only
matches played to a result count, never refunded ones. Set it to `0` to turn the limit off. It sits above the 🔁 flag (3 matches)
on purpose: the flag shows moderators what's happening before the limit starts blocking friends who just like to rematch.

### Blackjack (`/bj`)
`/bj bet:<10 or more>` (or `!bj 100` / `!blackjack 100`) deals you a hand against the bot's dealer on a drawn table: green felt,
real-looking playing cards, running totals, and a banner for the result. Like `/rps` it is a top-level command (the `/candy`
group is close to Discord's 25-subcommand limit) and follows the candy channel restrictions. It needs no new configuration.

- **Playing.** Buttons under the table: **Hit**, **Stand**, **Double Down** (the first move of a hand: one more card, that
  hand's stake doubles, then it stands) and **Split** (see below). Reaching 21 or busting ends a hand. Only the player can press the buttons, and a hand left
  alone for 60 seconds stands automatically. When you stand, the dealer's hole card is turned over and each draw is dealt onto
  the table one card at a time.
- **Rules.** A fresh shuffled 6-deck shoe for every hand (so counting cards is pointless). A natural blackjack pays **7:4**
  (better than the casino 3:2; an odd stake rounds the fraction down). The dealer checks for a natural first and stands on every 17, soft 17 included.
  A tie returns your stake. No insurance or surrender, which keeps it quick to play in a chat channel.
- **Splitting.** When your first two cards are a pair (the same value, so a K and a Q count) a **Split (+stake)** button
  appears. It takes a second stake equal to the first and turns the pair into two hands, each dealt one more card; the table
  shows both side by side with a gold frame around the one you're playing, and you play them in order. Rules: you can split
  **once** (no re-splitting), you **can double down** on a split hand (that hand's stake only), **split aces get one card each
  and then stand**, and a 21 on a split hand is just 21, paying 1:1 rather than the natural bonus. Each hand is
  judged against the dealer on its own, and the result card lists every hand with the net total. If you can't afford the second
  stake the button just tells you so and the hand carries on.
- **The table favours the player slightly.** With full basic strategy (including when to split) a player gains about **+0.6%**
  of what they bet (+-0.27%, 150,000 simulated rounds) because a natural pays 7:4. For comparison, 3:2 left players about 0.4% behind
  and 8:5 was break-even. A player wins about 43% of hands, loses 48% and pushes 9%, so losing four in a row happens in roughly
  1 hand in 30; that is normal variance. Casual players who don't play perfect strategy still lose a little. **Because there is
  no cooldown, a strategy player can grind candy out of this table.** If the economy inflates (see `/candystats`), drop
  `NATURAL_PAYOUT_NUM/DEN` in `utils/blackjack.py` back to 8:5 for a fair game, or add a maximum bet again (`MAX_BET` in `cogs/blackjack.py`). Cheap
  seeded versions of the simulation run in the test suite (`test_blackjack_rules.py`) so a rule change that made the table
  *clearly* beatable would fail.
- **Money safety.** The stake leaves your balance in one atomic step when the hand starts and sits in an open-hand table
  (a double down or a split takes its extra stake the same way and grows the same open hand, so a split round is still one
  record). The round is then **decided and paid before the dealer's cards are animated**, in one transaction that also deletes
  the open hand, so it can pay exactly once, and a failed message edit,
  a failed picture, or a crash mid-animation can't affect anyone's candy. Hands still open at a restart are refunded. You can
  only play one hand at a time.
- **Leaderboard.** `/top board:blackjack` ranks players by net blackjack winnings. A split round counts as one
  round: it is "won" if it returned more than everything staked on both hands.
- **If the picture can't be drawn** (a Pillow problem on the host) the hand carries on with the cards shown as text.
