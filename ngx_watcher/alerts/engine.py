"""The alert engine - the funnel every engine's signals pass through.

Pipeline per signal:
  fingerprint -> INSERT OR IGNORE into alerts (the dedup gate)
             -> if new and realtime: send now, mark sent
             -> if new and digest:   stays pending until the 4pm digest job

The fingerprint is sha256(category | dedup_key). Hashing gives fixed-length
keys and makes the uniqueness constraint independent of whatever characters
engines put in their dedup keys.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import date

from ngx_watcher.alerts.format import format_digest, format_realtime
from ngx_watcher.models import Signal
from ngx_watcher.notify import Notifier
from ngx_watcher.storage.repos import (AlertRepo, DividendRepo, PriceRepo,
                                       SettingsRepo)

log = logging.getLogger(__name__)


def fingerprint(s: Signal) -> str:
    return hashlib.sha256(f"{s.category}|{s.dedup_key}".encode()).hexdigest()


class AlertEngine:
    def __init__(self, alerts: AlertRepo, dividends: DividendRepo,
                 prices: PriceRepo, settings: SettingsRepo,
                 notifier: Notifier) -> None:
        self.alerts = alerts
        self.dividends = dividends
        self.prices = prices
        self.settings = settings
        self.notifier = notifier  # swapped to Telegram once the bot is up

    async def process(self, signals: list[Signal]) -> tuple[int, int]:
        """Returns (new, sent_realtime) - useful for logs and /status."""
        new = sent = 0
        for s in signals:
            fp = fingerprint(s)
            if not self.alerts.try_insert(fp, s):
                continue  # seen before - this is the "don't re-notify" rule
            new += 1
            if s.tier == "realtime":
                await self.notifier.send(format_realtime(s))
                self.alerts.mark_sent(fp)
                sent += 1
        if signals:
            log.info("Signals: %d evaluated, %d new, %d sent real-time",
                     len(signals), new, sent)
        return new, sent

    async def send_digest(self, today: date) -> str:
        th = self.settings.thresholds()
        lookahead = int(th["div_lookahead_days"])
        pending = self.alerts.pending_digest()
        calendar = self.dividends.upcoming(today, lookahead)
        closes = {r["symbol"]: self.prices.latest_close(r["symbol"])
                  for r in calendar}
        text = format_digest(today, pending, calendar, closes, lookahead)
        await self.notifier.send(text)
        self.alerts.mark_ids_sent([r["id"] for r in pending])
        summary = f"Digest sent: {len(pending)} queued item(s), {len(calendar)} calendar entr(ies)."
        log.info(summary)
        return summary
