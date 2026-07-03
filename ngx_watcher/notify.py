"""Notification channels.

`Notifier` is the one-method seam the alert engine talks to. Telegram is the
only real channel in v1, but because everything upstream depends on this
Protocol only, adding WhatsApp/email later means writing one new class -
no engine changes. ConsoleNotifier doubles as the no-token dev mode and the
--once smoke-test output.
"""

from __future__ import annotations

import logging
from typing import Awaitable, Callable, Protocol

log = logging.getLogger(__name__)

TELEGRAM_LIMIT = 4096  # hard per-message cap imposed by the Bot API


def chunk_message(text: str, limit: int = TELEGRAM_LIMIT - 96) -> list[str]:
    """Split on line boundaries so no chunk exceeds the Telegram cap. HTML
    tags in our messages never span lines, so line-splits are tag-safe."""
    if len(text) <= limit:
        return [text]
    chunks, current = [], ""
    for line in text.split("\n"):
        if current and len(current) + len(line) + 1 > limit:
            chunks.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)
    return chunks


class Notifier(Protocol):
    async def send(self, text: str) -> None: ...


class ConsoleNotifier:
    async def send(self, text: str) -> None:
        print("\n----- ALERT " + "-" * 48)
        print(text)
        print("-" * 60)


class TelegramNotifier:
    """Sends through an existing python-telegram-bot `Bot`. The chat id is
    resolved per send (not cached) so that the first /start from Ebi takes
    effect immediately without a restart."""

    def __init__(self, bot, resolve_chat_id: Callable[[], str | None]) -> None:
        self._bot = bot
        self._resolve_chat_id = resolve_chat_id

    async def send(self, text: str) -> None:
        chat_id = self._resolve_chat_id()
        if not chat_id:
            log.warning("No Telegram chat registered yet - send /start to the "
                        "bot. Alert not delivered:\n%s", text)
            return
        for part in chunk_message(text):
            try:
                await self._bot.send_message(
                    chat_id=chat_id, text=part, parse_mode="HTML",
                    disable_web_page_preview=True,
                )
            except Exception:
                # Alerts are best-effort; a Telegram outage must never crash
                # a polling cycle. The alert stays recorded in the DB.
                log.exception("Telegram send failed")
                return
