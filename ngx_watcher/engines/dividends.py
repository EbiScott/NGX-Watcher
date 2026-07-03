"""Dividend calendar rules.

Data reality (July 2026): Mansa's dividends endpoint is announced but not
live, so rows in the dividends table arrive from three places - the API
client (which starts returning data the day the endpoint ships), manual
entry via the Telegram command /div add, and the mock client. The rules
below do not care where a row came from.

Yield note: the number computed here is amount / latest close for a single
declared payout - deliberately NOT annualised, because Nigerian companies
pay irregular interim/final splits and pretending otherwise would overstate
certainty. The digest copy says "this payout" for that reason.
"""

from __future__ import annotations

from datetime import date

from ngx_watcher.models import Signal


def evaluate(today: date, upcoming: list[dict],
             latest_close: dict[str, float | None], th: dict) -> list[Signal]:
    """Real-time alerts for imminent, well-yielding ex-dates.

    The weekly calendar shown in the digest is built directly from the
    dividends table at digest time (it is a look-ahead listing, not an
    event), so this engine only decides what is urgent enough to interrupt.
    """
    signals: list[Signal] = []
    realtime_days = int(th["div_realtime_days"])
    min_yield = float(th["div_min_yield_pct"])

    for row in upcoming:
        symbol = row["symbol"]
        ex = date.fromisoformat(row["ex_date"])
        days_left = (ex - today).days
        close = latest_close.get(symbol)
        yield_pct = (row["amount"] / close * 100.0) if close else None

        if 0 <= days_left <= realtime_days and yield_pct is not None and yield_pct >= min_yield:
            when = "today" if days_left == 0 else (
                "tomorrow" if days_left == 1 else f"in {days_left} days")
            signals.append(Signal(
                category="dividend", tier="realtime", symbol=symbol,
                headline=f"{symbol}: ex-dividend {when} — ₦{row['amount']:.2f}/share ({yield_pct:.1f}%)",
                detail=(f"Ex-date {ex.isoformat()}. Buy before the ex-date to "
                        f"qualify. Yield of this payout vs last close "
                        f"(₦{close:,.2f}): {yield_pct:.1f}%."),
                # Keyed by symbol + ex-date: one interruption per declaration,
                # no matter how many polls happen inside the window.
                dedup_key=f"div_imminent|{symbol}|{row['ex_date']}",
            ))
    return signals


def new_declaration_signal(symbol: str, amount: float, ex_date: str,
                           source: str) -> Signal:
    """Raised by the poll job when a dividend row is inserted for the first
    time - 'a dividend you did not know about now exists' is digest-worthy
    even when the ex-date is far away."""
    return Signal(
        category="dividend", tier="digest", symbol=symbol,
        headline=f"{symbol}: dividend recorded — ₦{amount:.2f}/share, ex {ex_date}",
        detail=f"Source: {source}. It will appear in the weekly ex-date calendar.",
        dedup_key=f"div_new|{symbol}|{ex_date}|{amount}",
    )
