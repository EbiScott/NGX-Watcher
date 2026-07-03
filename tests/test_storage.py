from datetime import date
from pathlib import Path

import pytest

from ngx_watcher.models import DividendEvent, Signal
from ngx_watcher.storage.db import connect_local, init_db
from ngx_watcher.storage.repos import (AlertRepo, DividendRepo, SettingsRepo,
                                       WatchlistRepo)


@pytest.fixture()
def db(tmp_path: Path):
    d = connect_local(tmp_path / "test.db")
    init_db(d)
    yield d
    d.close()


def make_signal(key: str) -> Signal:
    return Signal(category="technical", tier="digest", symbol="TEST",
                  headline="h", detail="d", dedup_key=key)


def test_alert_fingerprint_dedup(db):
    repo = AlertRepo(db)
    assert repo.try_insert("fp1", make_signal("k")) is True
    assert repo.try_insert("fp1", make_signal("k")) is False  # the dedup gate
    assert repo.counts()["total"] == 1


def test_dividend_unique_constraint(db):
    repo = DividendRepo(db)
    ev = DividendEvent(symbol="GTCO", amount=1.2, ex_date=date(2026, 7, 10))
    assert repo.add(ev) is True
    assert repo.add(ev) is False  # same declaration twice = one row


def test_threshold_override_and_coercion(db):
    repo = SettingsRepo(db)
    assert repo.thresholds()["rsi_oversold"] == 30.0
    coerced = repo.set_threshold("rsi_oversold", "25")
    assert coerced == 25.0 and isinstance(coerced, float)
    assert repo.thresholds()["rsi_oversold"] == 25.0
    coerced = repo.set_threshold("sma_fast", "10")
    assert coerced == 10 and isinstance(coerced, int)  # int default -> int
    with pytest.raises(KeyError):
        repo.set_threshold("nope", "1")
    with pytest.raises(ValueError):
        repo.set_threshold("rsi_oversold", "abc")


def test_watchlist_add_remove_preserves_history_row(db):
    repo = WatchlistRepo(db)
    repo.add("GTCO", "Guaranty Trust Holding", "Banking")
    assert repo.symbols() == ["GTCO"]
    assert repo.remove("GTCO") is True
    assert repo.symbols() == []
    # Row still exists (flag flip, not delete)
    row = db.query_one("SELECT * FROM stocks WHERE symbol='GTCO'")
    assert row is not None and row["in_watchlist"] == 0


def test_init_db_idempotent(db):
    init_db(db)  # second call must be a no-op, not an error
    row = db.query_one("SELECT COUNT(*) AS n FROM schema_migrations")
    assert row["n"] == 1
