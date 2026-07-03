# NGX Watcher

A single-user market-watching bot for the Nigerian Exchange (NGX). On a
schedule it polls market data, evaluates rules across four areas — the
dividend calendar, technical signals, fundamentals screening, and
market/regulatory news — and sends alerts to Telegram in two tiers:
**real-time** for the genuinely time-sensitive, and a **daily digest** at
market close for everything else.

> **What this is not.** It does not trade, does not connect to any broker,
> and its output is rule matches on ~30-minute-delayed data — context for
> your own decisions, **not predictions and not financial advice**.

## Architecture (all free-tier)

- **Compute**: GitHub Actions scheduled workflows (free on public repos).
  Every run is a short batch job: read pending Telegram commands → poll →
  evaluate rules → alert → exit. No resident process anywhere.
- **Storage**: [Turso](https://turso.tech) (SQLite-compatible libSQL cloud
  DB, free tier) so state — price history, sent-alert dedup ledger,
  watchlist, thresholds — survives between ephemeral CI runners. Locally,
  with no Turso env vars set, the exact same code uses a plain SQLite file.
- **Data**: Mansa Markets free tier (100 req/day — one bulk request fetches
  the whole exchange), Google News RSS, Telegram Bot API.

## Quick start (local, Windows)

```powershell
# 1. Create a venv and install
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .[dev]

# 2. Configure secrets
copy .env.example .env     # then edit .env

# 3. Smoke test - one full cycle on synthetic data, printed to the console
python -m ngx_watcher once --mock

# 4. Individual jobs (what CI runs)
python -m ngx_watcher poll     # commands + market + news
python -m ngx_watcher digest   # commands + daily digest
```

### Getting the keys

- **Telegram**: [@BotFather](https://t.me/BotFather) → `/newbot` → copy the
  token. Send your bot `/start` once — the first chat to do so becomes the
  owner and receives all alerts.
- **Mansa Markets**: self-serve key from
  [mansamarkets.com/developers](https://mansamarkets.com/developers)
  (free tier: 100 requests/day — the bot budgets itself to 90, and the
  counter lives in Turso so it holds across runs). Until a key is set, the
  bot runs in **mock mode** on deterministic synthetic data.
- **Turso**: create a free database (`turso db create ngx-watcher`), then
  `turso db show --url ngx-watcher` and `turso db tokens create ngx-watcher`
  give you `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN`.

## Deploying (GitHub Actions)

1. Push this repo to GitHub as a **public** repo (free Actions minutes).
2. Repo → Settings → Secrets and variables → Actions → add:
   `MANSA_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`,
   `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`.
3. That's it — `.github/workflows/watch.yml` polls every 30 minutes and
   sends the digest 16:10 WAT on weekdays. The Actions tab's
   "Run workflow" button triggers either job manually.

Cron caveats baked into the design: Actions cron is UTC, has a 5-minute
minimum, **routinely drifts 5–30 minutes**, and is **disabled after 60 days
without repo activity** (GitHub emails you; any commit re-arms it). The bot
tolerates all of this because every run is stateless against Turso.

## Telegram commands

Commands are read at the start of each scheduled run, so replies can take
up to ~30 minutes — the price of not keeping a server running.

| Command | Does |
| --- | --- |
| `/watchlist` · `add SYM` · `remove SYM` | View or edit the watchlist (seeded with NGX 30 names) |
| `/thresholds` · `set KEY VALUE` | View or tune every rule threshold (RSI bands, yield bars, …) |
| `/div` · `add SYM YYYY-MM-DD AMOUNT` | Upcoming dividends; record one manually |
| `/news` | Latest stored headlines |
| `/digest` | Send the daily digest now |
| `/status` | Mode, storage driver, data counts, API budget |

## How it hangs together

```text
ngx_watcher/
├── config.py          .env / CI secrets -> typed Settings
├── models.py          Pydantic domain models (Quote, Signal, ...)
├── seed.py            NGX 30 seed list, news aliases, default thresholds
├── ingestion/         Mansa API client (rate-limited, budgeted) + mock twin
├── storage/           Db adapter (Turso libSQL / local sqlite3) + one
│                      repository class per table
├── engines/           the four rule engines (technical, dividends,
│                      fundamentals, news) - pure logic
├── alerts/            dedup gate, real-time vs digest split, formatting
├── notify.py          Telegram / console notifier seam
├── telegram_bot.py    batch command drain (getUpdates + stored offset)
└── app.py             composition root + the three run modes
```

Data-source realities baked into the design (July 2026): quotes come from
**one bulk request** per poll (all NGX stocks) to respect the 100/day free
tier; historical OHLCV is a paid Mansa feature, so on the free tier price
history **accumulates from daily polls** and technical signals stay quiet
during the warm-up weeks; Mansa's dividends endpoint is announced but not
yet live, so dividends arrive via `/div add`, the news watcher, and (once
it ships) the API client that is already pointed at it.

## Tests

```powershell
pytest
```
