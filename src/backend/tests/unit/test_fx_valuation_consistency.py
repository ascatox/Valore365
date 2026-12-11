"""One FX rule and one price fallback for fold, flows, cash, positions and summary.

- A held asset with no price bar on or before the day (or no FX series for
  its quote currency) is valued at its average cost in the valuation fold,
  exactly as get_positions does (price_fallback='avg_cost'): no fake loss on
  the buy day, no fake gain when its prices start, and the TASK-49 invariant
  summary market_value + cash_balance == last value of the series holds.
- A day before the first stored FX rate takes the earliest rate (was 1.0),
  identically in fold, flows, cash and positions, and is still flagged.
- Minor units: an asset quoted in GBX (pence) is converted with the GBP
  series x 0.01.

Expected values are computed by hand in each test.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.repository import PortfolioRepository
from app.services.performance_service import PerformanceService
from tests.unit.test_aggregate_repository import D0, D1, D2, D3, TODAY, USER
from tests.unit.test_cash_fx_task47 import _FxDb


def _days(start, end) -> list:
    out, cursor = [], start
    while cursor <= end:
        out.append(cursor)
        cursor += timedelta(days=1)
    return out


def _set_costs(db: _FxDb, *, fees: float = 0.0, taxes: float = 0.0) -> None:
    db.transactions[-1]["fees"] = fees
    db.transactions[-1]["taxes"] = taxes


# --- 1. unpriced holdings at average cost -------------------------------------------


def test_buy_before_the_first_price_bar_shows_no_fake_loss():
    buy_day = D1
    first_bar = buy_day + timedelta(days=10)
    db = _FxDb()
    db.portfolio(1)
    db.assets = [{"id": 10, "symbol": "NEW", "name": "New listing", "asset_type": "etf", "quote_currency": "EUR"}]
    db.bars = [
        {"asset_id": 10, "price_date": first_bar, "close": 110.0},
        {"asset_id": 10, "price_date": TODAY, "close": 110.0},
    ]
    db.add_tx(1, buy_day, "buy", 10, 10.0, 100.0)
    _set_costs(db, fees=5.0, taxes=2.0)
    repo = PortfolioRepository(db)

    values = repo.get_portfolio_values_in_range(1, USER, _days(buy_day, first_bar))

    # No cash: the buy (1000 + 5 fees + 2 taxes) is an implicit contribution,
    # cash 0, and the holding is worth its cost until it has a price (was 0:
    # a fake -100% on the buy day and a fake gain when prices started).
    cost = 10 * 100.0 + 5.0 + 2.0
    assert values[buy_day] == pytest.approx(cost)
    assert all(values[d] == pytest.approx(cost) for d in _days(buy_day, first_bar - timedelta(days=1)))
    assert values[first_bar] == pytest.approx(10 * 110.0)
    # Same number as the positions on the buy day's terms (avg cost incl. costs).
    position = repo.get_positions(1, USER)[0]
    assert position.avg_cost == pytest.approx(cost / 10)


def test_unpriced_position_keeps_summary_total_equal_to_the_last_series_value():
    db = _FxDb()
    db.portfolio(1)
    db.assets = [
        {"id": 10, "symbol": "AAA", "name": "Priced", "asset_type": "etf", "quote_currency": "EUR"},
        {"id": 30, "symbol": "NOPX", "name": "Never priced", "asset_type": "stock", "quote_currency": "EUR"},
    ]
    db.bars = [
        {"asset_id": 10, "price_date": D1, "close": 100.0},
        {"asset_id": 10, "price_date": TODAY, "close": 110.0},
    ]
    db.add_tx(1, D0, "deposit", None, 1000.0)
    db.add_tx(1, D1, "buy", 10, 5.0, 100.0)
    db.add_tx(1, D2, "buy", 30, 2.0, 50.0)
    _set_costs(db, fees=1.0)
    db.add_tx(1, D3, "sell", 30, 1.0, 60.0)
    repo = PortfolioRepository(db)

    summary = repo.get_summary(1, USER)
    value_today = repo.get_portfolio_values_in_range(1, USER, [TODAY])[TODAY]
    perf = PerformanceService(repo, cache_ttl_seconds=0).get_performance_summary(1, USER, "1y")

    # NOPX: 2 x 50 + 1 fee = 101, sell 1 at avg cost 50.50 -> 50.50 left.
    # Cash: 1000 - 500 - 101 + 60 = 459. Market value: 5 x 110 + 50.50.
    assert summary.price_fallback_symbols == ["NOPX"]
    assert summary.cash_balance == pytest.approx(459.0)
    assert summary.market_value == pytest.approx(600.5)
    total = summary.market_value + summary.cash_balance
    assert total == pytest.approx(1059.5)
    # TASK-49 invariant (the fold used to value NOPX at 0: 1009.0).
    assert value_today == pytest.approx(total)
    assert perf.current_value == pytest.approx(total)


def test_holding_without_any_fx_series_is_valued_at_cost_like_the_position():
    db = _FxDb()
    db.portfolio(1)
    db.assets = [{"id": 20, "symbol": "JPX", "name": "Yen stock", "asset_type": "stock", "quote_currency": "JPY"}]
    db.bars = [{"asset_id": 20, "price_date": D1, "close": 3000.0}, {"asset_id": 20, "price_date": TODAY, "close": 3300.0}]
    db.add_tx(1, D1, "buy", 20, 1.0, 20.0)  # paid in EUR
    repo = PortfolioRepository(db)

    position = repo.get_positions(1, USER)[0]
    values = repo.get_portfolio_values_in_range(1, USER, [D1, TODAY])

    # No JPY series at all: never 3000 x 1.0, the avg cost (20) everywhere.
    assert position.price_fallback == "avg_cost"
    assert position.fx_missing_currencies == ["JPY"]
    assert position.market_value == pytest.approx(20.0)
    assert values[D1] == pytest.approx(20.0)
    assert values[TODAY] == pytest.approx(20.0)


# --- 2. earliest-rate fallback, identical everywhere ---------------------------------


def _usd_before_the_series_db() -> _FxDb:
    db = _FxDb()
    db.portfolio(1)
    db.assets = [{"id": 20, "symbol": "USDX", "name": "Usd", "asset_type": "stock", "quote_currency": "USD"}]
    db.bars = [{"asset_id": 20, "price_date": D1, "close": 100.0}, {"asset_id": 20, "price_date": TODAY, "close": 120.0}]
    db.add_tx(1, D0, "deposit", None, 1000.0)
    # Bought in USD before the first stored USD rate (D2).
    db.add_tx(1, D1, "buy", 20, 5.0, 100.0, ccy="USD")
    db.fx = [
        {"from_ccy": "USD", "to_ccy": "EUR", "price_date": D2, "rate": 0.90},
        {"from_ccy": "USD", "to_ccy": "EUR", "price_date": D3, "rate": 0.95},
    ]
    return db


def test_trade_before_the_first_rate_uses_the_earliest_rate_everywhere():
    repo = PortfolioRepository(_usd_before_the_series_db())

    flows = repo.get_external_cashflows(1, USER, include_trades=True)
    cash = repo.get_current_cash_balance_detail(1, USER)
    position = repo.get_positions(1, USER)[0]
    values = repo.get_portfolio_values_in_range(1, USER, [D1, TODAY])
    summary = repo.get_summary(1, USER)

    # 500 USD at the earliest rate 0.90 = 450 EUR (was 500: 1.0).
    buy = [f for f in flows if f.side == "buy"]
    assert [f.amount for f in buy] == [pytest.approx(450.0)]
    assert cash.balance == pytest.approx(1000.0 - 450.0)
    assert cash.fx_missing_currencies == ["USD"]
    assert position.avg_cost == pytest.approx(90.0)
    # Still flagged: there was no rate on or before the trade date.
    assert position.fx_missing is True and position.fx_missing_currencies == ["USD"]
    assert position.price_fallback is None
    # Today: 120 USD at the D3 rate 0.95.
    assert position.market_price == pytest.approx(114.0)
    # Buy day: priced at the D1 bar with the earliest rate, no fake move.
    assert values[D1] == pytest.approx(550.0 + 5 * 100.0 * 0.90)
    assert values[TODAY] == pytest.approx(550.0 + 5 * 114.0)
    assert summary.market_value + summary.cash_balance == pytest.approx(values[TODAY])


# --- 3. minor units (pence) -----------------------------------------------------------

GBX_ASSET = {"id": 40, "symbol": "VOD.L", "name": "London listing", "asset_type": "stock", "quote_currency": "GBX"}


def _gbx_db(base: str = "EUR") -> _FxDb:
    db = _FxDb()
    db.portfolio(1, ccy=base)
    db.assets = [GBX_ASSET]
    db.bars = [{"asset_id": 40, "price_date": D1, "close": 8000.0}, {"asset_id": 40, "price_date": TODAY, "close": 9000.0}]
    db.fx = [{"from_ccy": "GBP", "to_ccy": "EUR", "price_date": D0, "rate": 1.17}]
    db.add_tx(1, D0, "deposit", None, 1000.0, ccy=base)
    db.add_tx(1, D1, "buy", 40, 10.0, 8000.0, ccy="GBX")
    return db


def test_gbx_asset_in_a_eur_portfolio_uses_the_gbp_series_times_001():
    repo = PortfolioRepository(_gbx_db())

    position = repo.get_positions(1, USER)[0]
    summary = repo.get_summary(1, USER)
    value_today = repo.get_portfolio_values_in_range(1, USER, [TODAY])[TODAY]
    flows = repo.get_external_cashflows(1, USER, include_trades=True)

    # 9000 pence = 90 GBP x 1.17 = 105.30 EUR per unit (never 9000 x 1.17).
    assert position.market_price == pytest.approx(90 * 1.17)
    assert position.market_value == pytest.approx(10 * 90 * 1.17)
    # Bought 10 x 8000 pence = 800 GBP x 1.17 = 936 EUR.
    assert position.avg_cost == pytest.approx(80 * 1.17)
    assert position.fx_missing is False and position.price_fallback is None
    assert [f.amount for f in flows if f.side == "buy"] == [pytest.approx(936.0)]
    # Fold: cash 1000 - 936 = 64 + 1053.
    assert value_today == pytest.approx(64.0 + 1053.0)
    assert summary.market_value == pytest.approx(1053.0)
    assert summary.cash_balance == pytest.approx(64.0)
    assert summary.market_value + summary.cash_balance == pytest.approx(value_today)
    # Day change: 10 x (9000 - 8000) pence = 100 GBP x 1.17.
    assert summary.day_change == pytest.approx(117.0)
    assert summary.fx_missing_currencies == []


def test_gbx_asset_in_a_gbp_portfolio_needs_no_fx_series():
    db = _gbx_db(base="GBP")
    db.fx = []
    repo = PortfolioRepository(db)

    position = repo.get_positions(1, USER)[0]
    value_today = repo.get_portfolio_values_in_range(1, USER, [TODAY])[TODAY]

    assert position.market_price == pytest.approx(90.0)
    assert position.avg_cost == pytest.approx(80.0)
    assert position.fx_missing is False
    # Cash 1000 - 800 = 200 + 10 x 90.
    assert value_today == pytest.approx(1100.0)


def test_gbx_market_value_timeseries_uses_the_gbp_series():
    repo = PortfolioRepository(_gbx_db())

    points = {p.date: p.market_value for p in repo.get_timeseries(1, "1y", "1d", USER)}

    # Holdings only (no cash): 10 x 80 GBP x 1.17 on the buy day, 10 x 90 GBP today.
    assert points[D1.isoformat()] == pytest.approx(936.0)
    assert points[TODAY.isoformat()] == pytest.approx(1053.0)
    assert points[(D1 - timedelta(days=1)).isoformat()] == 0.0
