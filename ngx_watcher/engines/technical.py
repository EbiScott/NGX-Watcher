"""Technical signals: RSI, SMA crosses, volume spikes.

The indicators are implemented directly on pandas primitives rather than via
a TA library: pandas-ta announced it would be archived unless funded by
July 2026, and three indicators is a small enough surface that owning the
~30 lines beats owning the dependency risk.

Signal hygiene rule used throughout: alert on *state transitions* (RSI
crossing INTO oversold, fast SMA crossing the slow one today), not on states
(RSI *being* oversold). A state persists for days and would re-fire every
poll; a transition happens once.
"""

from __future__ import annotations

import pandas as pd

from ngx_watcher.models import Signal


def wilder_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Relative Strength Index using Wilder's smoothing.

    Wilder's original 'smoothed average' is mathematically an exponential
    moving average with alpha = 1/period, so `ewm(alpha=1/period,
    adjust=False)` reproduces the classic RSI exactly. `min_periods=period`
    keeps the warm-up region NaN instead of producing garbage values.
    """
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rsi = 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    # If there were no losses at all in the window, RS is inf -> RSI is 100.
    return rsi.mask(avg_loss == 0.0, 100.0)


def sma(close: pd.Series, window: int) -> pd.Series:
    return close.rolling(window=window, min_periods=window).mean()


def ema(close: pd.Series, span: int) -> pd.Series:
    return close.ewm(span=span, adjust=False, min_periods=span).mean()


def evaluate(symbol: str, df: pd.DataFrame, th: dict) -> list[Signal]:
    """Run all technical rules for one symbol over its daily bars.

    `df`: columns close/volume, index = YYYY-MM-DD strings, oldest first.
    Returns [] while there is not enough history - daily bars are a paid
    NGN Market feature, so on the free plan history accumulates one bar per
    trading day and the technical engine stays quiet during the warm-up weeks.
    """
    signals: list[Signal] = []
    period = int(th["rsi_period"])
    fast_w, slow_w = int(th["sma_fast"]), int(th["sma_slow"])
    look = int(th["volume_lookback"])

    needed = max(slow_w, period, look) + 2  # +2: today plus a previous value to compare
    if len(df) < needed:
        return signals

    close = df["close"].astype(float)
    volume = df["volume"].astype(float)
    today = str(df.index[-1])
    price_now = float(close.iloc[-1])

    # --- RSI ---
    rsi = wilder_rsi(close, period)
    rsi_now, rsi_prev = float(rsi.iloc[-1]), float(rsi.iloc[-2])

    # --- volume ratio vs the average of the *prior* `look` days (excluding
    # today, otherwise a spike would inflate its own baseline) ---
    baseline = float(volume.iloc[-(look + 1):-1].mean())
    vol_ratio = float(volume.iloc[-1]) / baseline if baseline > 0 else 0.0
    spiked = vol_ratio >= float(th["volume_spike_ratio"])

    # Real-time: RSI at an extreme AND unusual volume - the combination is
    # rarer and more urgent than either alone.
    extreme_low = rsi_now <= float(th["rsi_extreme_oversold"])
    extreme_high = rsi_now >= float(th["rsi_extreme_overbought"])
    if (extreme_low or extreme_high) and spiked:
        direction = "oversold" if extreme_low else "overbought"
        signals.append(Signal(
            category="technical", tier="realtime", symbol=symbol,
            headline=f"{symbol}: extreme RSI {rsi_now:.0f} ({direction}) on {vol_ratio:.1f}x volume",
            detail=(f"RSI({period}) = {rsi_now:.1f}, volume {vol_ratio:.1f}x its "
                    f"{look}-day average, close ₦{price_now:,.2f}."),
            dedup_key=f"rsi_extreme_vol|{symbol}|{today}",
        ))

    # Digest: RSI crossing into oversold/overbought territory.
    oversold, overbought = float(th["rsi_oversold"]), float(th["rsi_overbought"])
    if rsi_now < oversold <= rsi_prev:
        signals.append(Signal(
            category="technical", tier="digest", symbol=symbol,
            headline=f"{symbol}: RSI entered oversold ({rsi_now:.1f})",
            detail=f"RSI({period}) crossed below {oversold:.0f}. Close ₦{price_now:,.2f}.",
            dedup_key=f"rsi_oversold|{symbol}|{today}",
        ))
    elif rsi_now > overbought >= rsi_prev:
        signals.append(Signal(
            category="technical", tier="digest", symbol=symbol,
            headline=f"{symbol}: RSI entered overbought ({rsi_now:.1f})",
            detail=f"RSI({period}) crossed above {overbought:.0f}. Close ₦{price_now:,.2f}.",
            dedup_key=f"rsi_overbought|{symbol}|{today}",
        ))

    # Digest: SMA crossover. The sign of (fast - slow) flipping between
    # yesterday and today IS the cross - comparing signs avoids float
    # equality traps.
    fast = sma(close, fast_w)
    slow = sma(close, slow_w)
    diff_now = float(fast.iloc[-1] - slow.iloc[-1])
    diff_prev = float(fast.iloc[-2] - slow.iloc[-2])
    if not pd.isna(diff_now) and not pd.isna(diff_prev):
        if diff_prev <= 0 < diff_now:
            signals.append(Signal(
                category="technical", tier="digest", symbol=symbol,
                headline=f"{symbol}: golden cross (SMA{fast_w} above SMA{slow_w})",
                detail=(f"The {fast_w}-day average crossed above the {slow_w}-day - "
                        f"often read as bullish momentum. Close ₦{price_now:,.2f}."),
                dedup_key=f"golden_cross|{symbol}|{today}",
            ))
        elif diff_prev >= 0 > diff_now:
            signals.append(Signal(
                category="technical", tier="digest", symbol=symbol,
                headline=f"{symbol}: death cross (SMA{fast_w} below SMA{slow_w})",
                detail=(f"The {fast_w}-day average crossed below the {slow_w}-day - "
                        f"often read as bearish momentum. Close ₦{price_now:,.2f}."),
                dedup_key=f"death_cross|{symbol}|{today}",
            ))

    # Digest: volume spike alone (without an RSI extreme it is context, not
    # urgency). Skipped when the real-time combo already fired above.
    if spiked and not (extreme_low or extreme_high):
        signals.append(Signal(
            category="technical", tier="digest", symbol=symbol,
            headline=f"{symbol}: volume spike ({vol_ratio:.1f}x average)",
            detail=(f"Traded {vol_ratio:.1f}x its {look}-day average volume. "
                    f"RSI({period}) = {rsi_now:.1f}, close ₦{price_now:,.2f}."),
            dedup_key=f"volume_spike|{symbol}|{today}",
        ))

    return signals
