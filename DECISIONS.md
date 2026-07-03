# Architecture decisions — NGX Watcher v1

Decisions made during the build, with reasoning, for post-build review.
Numbered so we can discuss them by name. D7/D8/D15/D17 were re-made when
the deployment target changed from Render to GitHub Actions + Turso (D20).

## D1 — pip + venv + `pyproject.toml` (not poetry, not uv-managed)

`pyproject.toml` is the modern single source of truth for metadata and
dependencies regardless of installer. **uv is the 2026 best-practice
installer** (10-100x faster resolver, lockfiles), but it was not installed
on this machine and the stdlib path (`py -m venv` + `pip install -e .`)
needs zero new global tools and matches what the CI workflow runs.
Adopting uv later is a no-op for the repo: same `pyproject.toml`.

## D2 — Flat package layout (`ngx_watcher/` at repo root)

The alternative "src layout" prevents accidentally importing the uninstalled
package during tests. With an editable install (`pip install -e .`) that
hazard is minimal, and the flat layout keeps `python -m ngx_watcher` trivial
locally and in CI.

## D3 — httpx (async) as the HTTP client

python-telegram-bot v22 is asyncio-native and itself uses httpx. One async
runtime everywhere means market polls, news fetches and Telegram calls
interleave on a single thread with no locking. `requests` would have
blocked the loop; aiohttp is fine but a second style.

## D4 — Pydantic v2 models with `AliasChoices` at the API boundary

Mansa's public docs show inconsistent field names across endpoints (`price`
vs `close`, `change_pct` vs `change_percentage`) and we built without a live
key. Alias-tolerant models absorb that drift; `extra="ignore"` keeps unknown
fields harmless. **Verify against real payloads once the key exists** — the
client logs a loud error if a response parses to zero quotes.

## D5 — One bulk quote request per poll

Free tier = 100 requests/day. `GET /exchanges/NGX/stocks` returns the whole
exchange in one request, so a 30-minute poll cadence costs ~48/day instead
of ~1,440 (30 symbols x 48). Fundamentals are refreshed on a rotating
budget (5 per run, only when older than 7 days) and the client enforces a
persistent daily budget of 90 plus a token bucket for the 10/minute cap.
The budget counter lives in Turso, so it is shared across ephemeral CI
runners and survives restarts.

## D6 — Store price history for ALL NGX symbols, not just the watchlist

The bulk response includes every listed stock anyway; storing it costs
~3 MB/year and means `/watchlist add NEWSTOCK` has months of history for
RSI/SMA immediately, instead of a 50-day warm-up.

## D7 — Storage: Turso (libSQL) via a thin driver adapter; sqlite3 locally

Requirement: free hosting end to end, and CI runners are ephemeral — state
must live off-box. Turso is SQLite-compatible (same SQL, same mental model,
the schema is unchanged), with a generous free tier. The `libsql` package
connects as an **embedded replica**: a real SQLite file on the runner that
syncs with the remote primary — local-speed reads, writes forwarded.
Because libsql does not promise sqlite3's whole API surface (row_factory,
executescript, cursor.rowcount), a ~60-line `Db` adapter normalises both
drivers: rows as dicts built from cursor.description, "did that write do
anything?" via SQLite's `changes()` function, schema versioning via a
`schema_migrations` table instead of `PRAGMA user_version`. With no Turso
env vars the same adapter wraps stdlib sqlite3 — which is what tests, mock
mode and offline dev use. Hand-written SQL, no ORM: seven small tables and
the SQL itself is the teachable artifact.

## D8 — Scheduling: GitHub Actions cron, batch runs (replaces APScheduler)

There is no resident process, so an in-process scheduler makes no sense.
Two cron entries in one workflow: `*/30 * * * *` for polls, `10 15 * * 1-5`
for the digest (16:10 WAT; Actions cron is UTC and WAT is UTC+1 with no
DST). `github.event.schedule` tells the run which cron fired. Accepted
cron realities: 5-minute minimum, 5-30 min drift is normal (harmless here),
and schedules auto-disable after 60 days of repo inactivity (any commit
re-arms; GitHub emails a warning). A `concurrency` group queues overlapping
runs instead of letting them write concurrently — the same overlap
guarantee `max_instances=1` used to give us in APScheduler, now enforced by
the platform. Idempotent DB writes (INSERT OR REPLACE / OR IGNORE) remain
the second half of the duplicate-protection story.

## D9 — Hand-rolled indicators instead of pandas-ta

pandas-ta's maintainer announced archival unless funded by **1 July 2026**
(now passed); its forks (openbb/classic/remake) are fragmented. RSI, SMA,
EMA and a volume ratio are ~30 lines of pandas (`ewm`, `rolling`) — owning
them beats depending on an archived library, and Wilder's RSI via
`ewm(alpha=1/period, adjust=False)` is exact, not an approximation.

## D10 — Signals fire on state *transitions*, not states

"RSI crossed below 30 today" fires once; "RSI is below 30" would fire every
poll for days. Crossing detection (compare yesterday/today) plus date-bucketed
dedup keys is the two-layer defence against alert spam.

## D11 — Dividend data strategy (endpoint not live)

Mansa lists `/api/v1/markets/dividends` as planned. v1 therefore: (a) the
client already calls it and degrades to `[]`, so it lights up the day it
ships; (b) `/div add SYMBOL DATE AMOUNT` records declarations manually;
(c) the news watcher catches "dividend" headlines. Yield is per-payout, not
annualised — Nigerian interim/final splits make annualising misleading.

## D12 — News relevance via keyword sets, dedup via Jaccard on token sets

Proportionate-for-v1 choice over an LLM/NLP classifier: headlines are short,
Nigerian financial headlines name their subjects, and the cost of a miss is
low. Near-duplicate detection = Jaccard similarity ≥ 0.6 on normalised
title token sets (order-insensitive, so reworded syndications match), after
stripping Google's " - Publisher" suffix. Google News RSS is undocumented
behaviour: every fetch is fault-isolated so a broken feed skips, never
crashes.

## D13 — Alert dedup: sha256 fingerprint + UNIQUE constraint

`sha256(category | dedup_key)` into `alerts.fingerprint UNIQUE`;
`INSERT OR IGNORE` + `changes()` is an atomic "have I told you this
before?" gate. The sent-alerts table doubles as the digest queue
(`tier='digest' AND sent_at IS NULL`). Because the ledger is in Turso, a
signal alerted from one CI runner can never re-alert from another.

## D14 — Real-time vs digest split (first cut, tune in practice)

Real-time: RSI extreme (≤20 / ≥80) **and** volume spike ≥2x; ex-dividend
within 3 days **and** payout yield ≥4%; news naming a watchlist stock or a
monetary-policy action (MPC/MPR/rate phrases). Digest: RSI band crossings,
SMA crosses, lone volume spikes, screener matches, new dividend recorded,
general market news, plus a 7-day ex-date calendar. All numbers are
`/thresholds`-tunable. Real-time *news* is additionally capped at 5 per run
(overflow demotes to digest) — the mock smoke test showed a cold start
would otherwise send ~50 Telegram messages at once.

## D15 — Telegram commands: drain-per-run (replaces long polling)

A batch job cannot long-poll. Each run calls `getUpdates` once with a
persisted offset (`app_settings.tg_update_offset`, +1 semantics), handles
every queued command, and stores the offset per-update so a crash never
replays handled commands. Telegram retains undelivered updates for 24h, so
nothing is lost between runs. Trade-off accepted: replies arrive on the
next run (≤ ~30 min) — stated plainly in /help. PTB is kept for its typed
`Bot` and update parsing; its `Application`/handler machinery (built for
resident processes) is gone.

## D16 — Mock mode is a first-class twin, not a test hack

No MANSA_API_KEY (or `--mock`) swaps in `MockClient`: deterministic
seeded random walks per symbol, with two series shaped to trigger alerts
and synthetic dividends/fundamentals. The entire pipeline — DB, engines,
dedup, digest — runs identically. `once --mock` does one console cycle.

## D17 — Continuous polling (not market-hours-aware), as agreed

The workflow polls around the clock; simpler than teaching cron the NGX
holiday calendar, and never stale at the open. ~48 nominal runs/day fits
the API budget with headroom (and cron drift only ever *reduces* the count).

## D18 — Secrets hygiene incident (during build)

A real bot token + chat id were pasted into `.env.example` (tracked file).
They were moved to `.env` (gitignored) **before the first commit**, so they
never entered git history. The token was still exposed in this chat session;
rotating it with @BotFather (`/revoke`) is cheap insurance — recommended.
In production, secrets are GitHub Actions repo secrets (masked in logs).

## D19 — Windows console UTF-8

Alerts contain "₦"; legacy Windows code pages would crash `print`. The entry
point reconfigures stdout/stderr to UTF-8 with `errors="replace"`.

## D20 — Free-hosting pivot: Render → GitHub Actions + Turso

Render's background workers and persistent disks require a paid plan. The
replacement keeps everything free: public-repo Actions minutes for compute,
Turso for durable state. Cost of the pivot: command latency (D15), cron
drift (D8), and a cold `pip install` per run (~1 min with the pip cache).
Removed: render.yaml, APScheduler, the resident-process code paths.

## Known simplifications to revisit

- NGX 30 seed list is hand-maintained (no constituents endpoint) — reconcile
  against the live feed once a key exists.
- Free tier has no intraday granularity; "close" stored per poll is the
  latest 30-min snapshot, which converges to the true close by end of day.
- Digest sends even when empty ("Quiet day") — deliberate liveness signal.
- Telegram replies latch to the polling cadence (≤ ~30 min). If that grates,
  the escape hatch is a tiny always-on webhook host later — the
  CommandProcessor logic would move unchanged.
- libsql embedded-replica connect signature was taken from current docs but
  the package is young; db.py falls back to a remote-only connection if the
  signature drifts. Watch the first CI run's logs.
