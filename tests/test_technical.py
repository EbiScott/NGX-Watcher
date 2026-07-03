import pandas as pd
import pytest

from ngx_watcher.engines.technical import evaluate, sma, wilder_rsi
from ngx_watcher.seed import DEFAULT_THRESHOLDS


def make_df(closes, volumes):
    idx = [f"2026-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}" for i in range(len(closes))]
    return pd.DataFrame({"close": closes, "volume": volumes}, index=idx)


def test_rsi_all_gains_is_100():
    closes = pd.Series([100 + i for i in range(30)], dtype=float)
    rsi = wilder_rsi(closes, 14)
    assert rsi.iloc[-1] == pytest.approx(100.0)


def test_rsi_bounded_and_direction():
    up = pd.Series([100 * 1.01 ** i for i in range(40)])
    down = pd.Series([100 * 0.99 ** i for i in range(40)])
    assert 50 < wilder_rsi(up, 14).iloc[-1] <= 100
    assert 0 <= wilder_rsi(down, 14).iloc[-1] < 50


def test_sma_simple():
    s = pd.Series([1.0, 2.0, 3.0, 4.0])
    assert sma(s, 2).iloc[-1] == pytest.approx(3.5)
    assert pd.isna(sma(s, 4).iloc[2])  # warm-up region stays NaN


def test_evaluate_needs_history():
    df = make_df([100.0] * 10, [1000] * 10)
    assert evaluate("TEST", df, DEFAULT_THRESHOLDS) == []


def test_crash_with_volume_spike_fires_realtime():
    # 50 quiet days, then 12 straight -4% days; final day trades 6x volume.
    closes, vols = [], []
    price = 100.0
    for i in range(50):
        price *= 1.001 if i % 2 == 0 else 0.999
        closes.append(price)
        vols.append(1000)
    for _ in range(12):
        price *= 0.96
        closes.append(price)
        vols.append(1000)
    vols[-1] = 6000
    signals = evaluate("TEST", make_df(closes, vols), DEFAULT_THRESHOLDS)
    assert any(s.tier == "realtime" and "RSI" in s.headline for s in signals)


def test_no_duplicate_keys_within_run():
    closes = [100.0 + (i % 3) for i in range(60)]
    vols = [1000] * 60
    signals = evaluate("TEST", make_df(closes, vols), DEFAULT_THRESHOLDS)
    keys = [s.dedup_key for s in signals]
    assert len(keys) == len(set(keys))
