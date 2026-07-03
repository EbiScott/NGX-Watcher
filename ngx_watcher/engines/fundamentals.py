"""Fundamentals screener - slow-moving value/income rules over the latest
snapshot per symbol.

Everything here is digest-tier: a cheap P/E is not urgent, it is Saturday-
reading material. Dedup keys are bucketed by ISO week rather than by day, so
a stock that stays cheap resurfaces once a week instead of once per poll -
a deliberate compromise between "never remind me" and "nag me daily".
"""

from __future__ import annotations

from datetime import date

from ngx_watcher.models import Signal


def evaluate(today: date, snapshots: dict[str, dict], th: dict) -> list[Signal]:
    signals: list[Signal] = []
    iso = today.isocalendar()
    week = f"{iso.year}W{iso.week:02d}"
    max_pe = float(th["fund_max_pe"])
    min_cap = float(th["fund_min_market_cap_bn"]) * 1e9
    min_dy = float(th["fund_min_div_yield_pct"])

    for symbol, row in snapshots.items():
        pe = row["pe"]
        cap = row["market_cap"]
        dy = row["dividend_yield"]

        # Value screen: profitable (positive P/E), cheap, and big enough to
        # be liquid. A negative P/E means losses, not cheapness - excluded.
        if pe is not None and 0 < pe <= max_pe and (cap or 0) >= min_cap:
            signals.append(Signal(
                category="fundamental", tier="digest", symbol=symbol,
                headline=f"{symbol}: value screen match (P/E {pe:.1f})",
                detail=(f"P/E {pe:.1f} ≤ {max_pe:.0f} with market cap "
                        f"₦{cap / 1e9:,.0f}bn. Snapshot {row['as_of']}."),
                dedup_key=f"fund_value|{symbol}|{week}",
            ))

        # Income screen: high trailing dividend yield.
        if dy is not None and dy >= min_dy:
            signals.append(Signal(
                category="fundamental", tier="digest", symbol=symbol,
                headline=f"{symbol}: income screen match (yield {dy:.1f}%)",
                detail=(f"Trailing dividend yield {dy:.1f}% ≥ {min_dy:.0f}%. "
                        f"Snapshot {row['as_of']}."),
                dedup_key=f"fund_income|{symbol}|{week}",
            ))
    return signals
