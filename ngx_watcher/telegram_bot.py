"""Telegram command handling for a batch-mode bot.

There is no resident process to long-poll Telegram anymore - each GitHub
Actions run *drains* whatever commands accumulated since the last run:

    getUpdates(offset = last_seen_update_id + 1)  ->  handle each  ->
    persist the new offset in app_settings (in Turso, so the next ephemeral
    runner continues exactly where this one stopped).

Telegram keeps undelivered updates for 24h, so nothing is lost between
runs; the trade-off is latency - replies arrive on the *next* scheduled
run, up to ~30 minutes later. The /help text says so explicitly.

Single-user security is unchanged: the first /start claims the bot by
storing that chat's id (or TELEGRAM_CHAT_ID pins it); everyone else is
silently ignored.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import TYPE_CHECKING, Awaitable, Callable

from telegram import Bot, Update
from telegram.constants import ParseMode

from ngx_watcher.alerts.format import esc
from ngx_watcher.models import DividendEvent
from ngx_watcher.seed import DEFAULT_THRESHOLDS

if TYPE_CHECKING:
    from ngx_watcher.app import App

log = logging.getLogger(__name__)

HELP = (
    "<b>NGX Watcher</b> — rule-based market watching for the Nigerian "
    "Exchange. It surfaces information; you decide. It never trades.\n\n"
    "/watchlist — show the watchlist\n"
    "/watchlist add SYMBOL | remove SYMBOL\n"
    "/thresholds — show rule thresholds\n"
    "/thresholds set KEY VALUE\n"
    "/div — upcoming dividends (30 days)\n"
    "/div add SYMBOL YYYY-MM-DD AMOUNT — record a dividend manually\n"
    "/news — latest stored headlines\n"
    "/digest — queue the daily digest to send now\n"
    "/status — health, data counts, API budget\n\n"
    "⏱ This bot wakes on a schedule (GitHub Actions), reads pending "
    "commands, then sleeps — replies can take up to ~30 minutes.\n\n"
    "<i>All signals are rule matches on ~30-min delayed data — context, "
    "not predictions or financial advice.</i>"
)


class CommandProcessor:
    def __init__(self, app: "App", bot: Bot) -> None:
        self.app = app
        self.bot = bot
        self._commands: dict[str, Callable[[str, list[str]], Awaitable[None]]] = {
            "start": self._cmd_start, "help": self._cmd_help,
            "watchlist": self._cmd_watchlist, "thresholds": self._cmd_thresholds,
            "div": self._cmd_div, "news": self._cmd_news,
            "digest": self._cmd_digest, "status": self._cmd_status,
        }

    # --- draining -----------------------------------------------------------
    async def drain(self) -> int:
        last = self.app.settings_repo.get("tg_update_offset")
        offset = int(last) + 1 if last else None
        try:
            updates = await self.bot.get_updates(
                offset=offset, timeout=0, allowed_updates=["message"])
        except Exception:
            log.exception("getUpdates failed - commands skipped this run")
            return 0
        for update in updates:
            try:
                await self._handle(update)
            except Exception:
                log.exception("Command handling failed for update %s",
                              update.update_id)
            # Persist per update: if a later one crashes the run, the next
            # run resumes after the last *handled* command, not before it.
            self.app.settings_repo.set("tg_update_offset", str(update.update_id))
        if updates:
            log.info("Processed %d Telegram update(s)", len(updates))
        return len(updates)

    # --- routing ------------------------------------------------------------
    def _owner_id(self) -> str | None:
        return (self.app.settings.telegram_chat_id
                or self.app.settings_repo.get("owner_chat_id"))

    async def _handle(self, update: Update) -> None:
        msg = update.effective_message
        if not msg or not msg.text or not msg.text.startswith("/"):
            return
        chat_id = str(update.effective_chat.id)
        parts = msg.text.split()
        # "/watchlist@MyBot add X" -> "watchlist"
        cmd = parts[0][1:].split("@")[0].lower()
        args = parts[1:]

        owner = self._owner_id()
        if cmd == "start" and not owner:
            self.app.settings_repo.set("owner_chat_id", chat_id)
            await self._reply(chat_id, "✅ This chat now receives all alerts.\n\n" + HELP)
            return
        if not owner or chat_id != str(owner):
            return  # not the owner: stay silent
        handler = self._commands.get(cmd)
        if handler:
            await handler(chat_id, args)

    async def _reply(self, chat_id: str, text: str) -> None:
        await self.bot.send_message(chat_id=chat_id, text=text,
                                    parse_mode=ParseMode.HTML,
                                    disable_web_page_preview=True)

    # --- commands -------------------------------------------------------------
    async def _cmd_start(self, chat_id: str, _: list[str]) -> None:
        await self._reply(chat_id, HELP)

    async def _cmd_help(self, chat_id: str, _: list[str]) -> None:
        await self._reply(chat_id, HELP)

    async def _cmd_watchlist(self, chat_id: str, args: list[str]) -> None:
        repo = self.app.watchlist
        if len(args) >= 2 and args[0].lower() in {"add", "remove"}:
            symbol = args[1].upper()
            if args[0].lower() == "add":
                repo.add(symbol)
                await self._reply(chat_id, f"➕ {esc(symbol)} added to the watchlist.")
            else:
                ok = repo.remove(symbol)
                await self._reply(chat_id, f"➖ {esc(symbol)} removed."
                                  if ok else f"{esc(symbol)} was not on the watchlist.")
            return
        symbols = repo.symbols()
        if not symbols:
            await self._reply(chat_id, "Watchlist is empty. /watchlist add SYMBOL")
            return
        lines = []
        for sym in symbols:
            close = self.app.prices.latest_close(sym)
            lines.append(f"• {esc(sym)}" + (f" — ₦{close:,.2f}" if close else ""))
        await self._reply(chat_id, "<b>Watchlist</b>\n" + "\n".join(lines))

    async def _cmd_thresholds(self, chat_id: str, args: list[str]) -> None:
        repo = self.app.settings_repo
        if len(args) == 3 and args[0].lower() == "set":
            key, value = args[1], args[2]
            try:
                coerced = repo.set_threshold(key, value)
            except KeyError:
                await self._reply(chat_id, f"Unknown threshold <code>{esc(key)}</code>. "
                                           "Send /thresholds to see valid keys.")
                return
            except ValueError:
                await self._reply(chat_id, f"<code>{esc(value)}</code> is not a valid number.")
                return
            await self._reply(chat_id, f"✅ {esc(key)} = {coerced}")
            return
        th = repo.thresholds()
        lines = [f"<code>{esc(k)}</code> = {th[k]}"
                 + ("  (default)" if th[k] == DEFAULT_THRESHOLDS[k] else "  (custom)")
                 for k in sorted(th)]
        await self._reply(chat_id, "<b>Thresholds</b>  (/thresholds set KEY VALUE)\n"
                          + "\n".join(lines))

    async def _cmd_div(self, chat_id: str, args: list[str]) -> None:
        if len(args) == 4 and args[0].lower() == "add":
            try:
                event = DividendEvent(symbol=args[1],
                                      ex_date=date.fromisoformat(args[2]),
                                      amount=float(args[3]), source="manual")
            except ValueError:
                await self._reply(chat_id, "Usage: /div add SYMBOL YYYY-MM-DD AMOUNT")
                return
            if self.app.dividends.add(event):
                await self._reply(chat_id, f"💰 Recorded: {esc(event.symbol)} "
                                           f"₦{event.amount:.2f}/share, ex {event.ex_date}.")
            else:
                await self._reply(chat_id, "Already recorded.")
            return
        rows = self.app.dividends.upcoming(self.app.today(), 30)
        if not rows:
            await self._reply(chat_id, "No upcoming dividends recorded.\n"
                                       "Add one: /div add SYMBOL YYYY-MM-DD AMOUNT")
            return
        lines = [f"• {esc(r['symbol'])} — ₦{r['amount']:.2f}/share, ex {esc(r['ex_date'])}"
                 f" ({esc(r['source'])})" for r in rows]
        await self._reply(chat_id, "<b>Upcoming dividends (30 days)</b>\n" + "\n".join(lines))

    async def _cmd_news(self, chat_id: str, _: list[str]) -> None:
        rows = self.app.news.recent(5)
        if not rows:
            await self._reply(chat_id, "No stored headlines yet.")
            return
        lines = [f'• <a href="{esc(r["link"])}">{esc(r["title"])}</a>' for r in rows]
        await self._reply(chat_id, "<b>Recent headlines</b>\n" + "\n".join(lines))

    async def _cmd_digest(self, chat_id: str, _: list[str]) -> None:
        summary = await self.app.alert_engine.send_digest(self.app.today())
        await self._reply(chat_id, esc(summary))

    async def _cmd_status(self, chat_id: str, _: list[str]) -> None:
        a = self.app
        counts = a.alert_repo.counts()
        mode = "MOCK (synthetic data)" if a.settings.mock_mode else "LIVE (NGN Market)"
        quota = a.client.calls_remaining
        quota_line = (
            f"NGN Market quota left: {quota}"
            if quota is not None
            else f"API requests today: {a.client.requests_used_today}"
                 f"/{a.settings.ngn_market_daily_request_budget}"
        )
        lines = [
            f"Mode: <b>{mode}</b>",
            f"Storage: {a.db.driver}",
            f"Watchlist: {len(a.watchlist.symbols())} symbols",
            f"Price rows: {a.prices.total_rows()}",
            f"Alerts: {counts['total']} total, {counts['pending']} queued for digest",
            quota_line,
            f"Last market poll: {a.settings_repo.get('last_market_poll', 'never')}",
            f"Last news poll: {a.settings_repo.get('last_news_poll', 'never')}",
        ]
        await self._reply(chat_id, "<b>Status</b>\n" + "\n".join(lines))
