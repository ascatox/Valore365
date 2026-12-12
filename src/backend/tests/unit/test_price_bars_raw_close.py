"""Daily bars keep the raw close and carry the dividend-adjusted close apart.

price_bars_1d.close is the valuation price (split-adjusted, not
dividend-adjusted, as Yahoo's chart close and TwelveData's close): dividends
are recorded as cash transactions, so a dividend-adjusted close would count
them twice. The provider's adjusted close travels in ``adj_close`` from
ProviderDailyBar through _validate_bars to batch_upsert_price_bars_1d.
"""

import logging
from datetime import date, timedelta
from types import SimpleNamespace

from app.finance_client import ProviderDailyBar
from app.repository._search_pricing import SearchPricingMixin
from app.services.historical_service import HistoricalIngestionService


class _Conn:
    def __init__(self) -> None:
        self.statement = None
        self.params = None

    def execute(self, statement, params):
        self.statement = statement
        self.params = params
        return None


class _BeginContext:
    def __init__(self, conn) -> None:
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        return False


class _Engine:
    def __init__(self, conn) -> None:
        self.conn = conn

    def begin(self):
        return _BeginContext(self.conn)


class _Repo(SearchPricingMixin):
    def __init__(self) -> None:
        self.conn = _Conn()
        self.engine = _Engine(self.conn)


class _Settings:
    finance_provider = "yfinance"
    price_validation_max_daily_change_pct = 50.0
    price_validation_max_ohlc_spread_pct = 100.0
    price_validation_ohlc_range_tolerance_pct = 2.0


def _service() -> HistoricalIngestionService:
    return HistoricalIngestionService(_Settings(), repository=None)


def _row(day: date, close: float, **extra) -> dict:
    row = {"price_date": day, "open": close, "high": close, "low": close, "close": close, "volume": 10.0}
    row.update(extra)
    return row


# --- ProviderDailyBar -----------------------------------------------------------


def test_provider_daily_bar_adj_close_defaults_to_none():
    # TwelveData and every other constructor that does not pass it.
    bar = ProviderDailyBar(day=date(2026, 12, 1), open=1.0, high=1.0, low=1.0, close=1.0, volume=None)

    assert bar.adj_close is None


# --- _validate_bars -------------------------------------------------------------


def test_validate_bars_keeps_the_raw_close_and_passes_adj_close_through():
    day = date(2026, 12, 1)
    bars = [ProviderDailyBar(day=day, open=50.1, high=50.6, low=49.9, close=50.4, volume=1000.0, adj_close=49.9)]

    rows = _service()._validate_bars(bars, 1, "IUSA.DE", day, day)

    assert rows == [{
        "price_date": day, "open": 50.1, "high": 50.6, "low": 49.9,
        "close": 50.4, "volume": 1000.0, "adj_close": 49.9,
    }]


def test_validate_bars_writes_null_adj_close_when_missing_or_unusable():
    start = date(2026, 12, 1)
    bars = [
        # TwelveData bar: no adjusted close.
        ProviderDailyBar(day=start, open=10.0, high=10.0, low=10.0, close=10.0, volume=None),
        # Object without the attribute (other providers, older doubles).
        SimpleNamespace(day=start + timedelta(days=1), open=10.0, high=10.0, low=10.0, close=10.0, volume=None),
        ProviderDailyBar(day=start + timedelta(days=2), open=10.0, high=10.0, low=10.0, close=10.0, volume=None,
                         adj_close=0.0),
        ProviderDailyBar(day=start + timedelta(days=3), open=10.0, high=10.0, low=10.0, close=10.0, volume=None,
                         adj_close=float("nan")),
    ]

    rows = _service()._validate_bars(bars, 1, "X", start, start + timedelta(days=3))

    assert len(rows) == 4
    assert [r["adj_close"] for r in rows] == [None, None, None, None]


def test_raw_first_bar_differing_from_a_stored_adjusted_close_is_not_rejected(caplog):
    # History stored before this change holds dividend-adjusted closes. The
    # first raw bar of the next backfill differs from that reference by a few
    # percent (the dividend adjustment): it must be saved, without warnings.
    start = date(2026, 12, 1)
    bars = [
        ProviderDailyBar(day=start, open=100.0, high=101.0, low=99.0, close=100.0, volume=1.0, adj_close=96.5),
        ProviderDailyBar(day=start + timedelta(days=1), open=100.0, high=101.0, low=99.0, close=100.5,
                         volume=1.0, adj_close=97.0),
    ]

    with caplog.at_level(logging.WARNING, logger="app.price_validation"):
        rows = _service()._validate_bars(bars, 1, "IUSA.DE", start, start + timedelta(days=1), reference_close=96.5)

    assert [r["close"] for r in rows] == [100.0, 100.5]
    assert "price_bar_rejected" not in caplog.text
    assert "price_bar_warning" not in caplog.text


def test_jump_against_the_reference_close_only_warns_never_rejects(caplog):
    # Even a gap above price_validation_max_daily_change_pct keeps the bar.
    day = date(2026, 12, 1)
    bars = [ProviderDailyBar(day=day, open=100.0, high=101.0, low=99.0, close=100.0, volume=1.0, adj_close=60.0)]

    with caplog.at_level(logging.WARNING, logger="app.price_validation"):
        rows = _service()._validate_bars(bars, 1, "X", day, day, reference_close=60.0)

    assert [r["close"] for r in rows] == [100.0]
    assert "price_bar_warning" in caplog.text
    assert "price_bar_rejected" not in caplog.text


# --- batch_upsert_price_bars_1d -------------------------------------------------


def test_batch_upsert_writes_adj_close_on_insert_and_on_conflict():
    repo = _Repo()
    day = date(2026, 12, 1)

    repo.batch_upsert_price_bars_1d(asset_id=7, provider=" YFinance ", rows=[_row(day, 50.4, adj_close=49.9)])

    sql = " ".join(str(repo.conn.statement).split())
    assert "close, adj_close, volume)" in sql
    assert ":close, :adj_close, :volume)" in sql
    assert "adj_close = excluded.adj_close" in sql
    assert "close = excluded.close" in sql
    assert repo.conn.params == [{
        "asset_id": 7, "provider": "yfinance", "price_date": day,
        "open": 50.4, "high": 50.4, "low": 50.4, "close": 50.4, "adj_close": 49.9, "volume": 10.0,
    }]


def test_batch_upsert_writes_null_adj_close_for_rows_without_it():
    repo = _Repo()
    day = date(2026, 12, 1)

    repo.batch_upsert_price_bars_1d(asset_id=7, provider="twelvedata", rows=[_row(day, 10.0)])

    assert repo.conn.params[0]["adj_close"] is None
    assert repo.conn.params[0]["close"] == 10.0


def test_batch_upsert_without_rows_takes_no_connection():
    repo = _Repo()

    repo.batch_upsert_price_bars_1d(asset_id=7, provider="yfinance", rows=[])

    assert repo.conn.statement is None


# --- startup migration ----------------------------------------------------------


def test_startup_migrations_ensure_the_adj_close_column(monkeypatch):
    # batch_upsert_price_bars_1d always writes adj_close: the column must exist
    # even on a database that never got database/migrations applied.
    import app.db as db
    import app.main as api_main

    executed = []

    class _Conn:
        def execute(self, statement, *args):
            executed.append(" ".join(str(statement).split()))

    class _Begin:
        def __enter__(self):
            return _Conn()

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(db, "engine", SimpleNamespace(begin=lambda: _Begin()))
    api_main._apply_pending_migrations()

    statement = "alter table price_bars_1d add column if not exists adj_close numeric(28,10);"
    assert any(statement in sql for sql in executed)


def test_startup_and_database_migrations_add_the_same_column():
    from pathlib import Path

    from app.sql import load_sql

    repo_root = Path(__file__).resolve().parents[4]
    database_copy = (repo_root / "database/migrations/20261211_01_price_bars_adj_close.sql").read_text(encoding="utf-8")
    statement = "alter table price_bars_1d add column if not exists adj_close numeric(28,10);"
    assert statement in load_sql("migrations/add_price_bars_adj_close")
    assert statement in database_copy
