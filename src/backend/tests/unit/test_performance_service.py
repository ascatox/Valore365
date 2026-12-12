from datetime import date, timedelta

from app.models import CashFlowEntry
from app.services.performance_service import PerformanceService


class _FakeRepo:
    def __init__(
        self,
        created: date,
        values: dict[date, float],
        cashflows: list[CashFlowEntry] | None = None,
        inception: date | None = None,
    ) -> None:
        self.created = created
        self.values = values
        self.cashflows = cashflows or []
        # First transaction date; falls back to the record creation date,
        # like the repository does for portfolios with no transactions.
        self.inception = inception
        self.batch_calls = 0

    def get_portfolio_created_date(self, portfolio_id: int, user_id: str) -> date:
        return self.created

    def get_portfolio_inception_date(self, portfolio_id: int, user_id: str) -> date:
        return self.inception or self.created

    def get_external_cashflows(self, portfolio_id: int, user_id: str, start_date: date | None = None, end_date: date | None = None, include_trades: bool = False):
        out: list[CashFlowEntry] = []
        for cf in self.cashflows:
            d = date.fromisoformat(cf.date)
            if start_date and d < start_date:
                continue
            if end_date and d > end_date:
                continue
            out.append(cf)
        return out

    def get_portfolio_value_at_date(self, portfolio_id: int, user_id: str, target_date: date) -> float:
        return float(self.values.get(target_date, 0.0))

    def get_portfolio_values_in_range(self, portfolio_id: int, user_id: str, target_dates) -> dict[date, float]:
        self.batch_calls += 1
        return {d: float(self.values.get(d, 0.0)) for d in target_dates}


def test_performance_starts_at_first_transaction_not_record_creation():
    # Imported multi-year history: the portfolio record was created long
    # after the first trade. Windows must start at the first trade, or the
    # whole history before the import day would be silently dropped.
    inception = date(2023, 10, 25)
    created = date(2026, 1, 1)
    end = date(2026, 9, 2)
    repo = _FakeRepo(
        created=created,
        inception=inception,
        values={inception: 1000.0, created: 1900.0, end: 2000.0},
    )
    service = PerformanceService(repo)

    twr = service.calculate_twr(1, 'u', None, end)
    mwr = service.calculate_mwr(1, 'u', None, end)

    assert twr.start_date == inception.isoformat()
    assert mwr.start_date == inception.isoformat()
    # 1000 -> 2000 over the full history, not 1900 -> 2000 since creation
    assert abs(twr.twr_pct - 100.0) < 0.01
    assert abs(mwr.mwr_pct - 100.0) < 0.01


def test_explicit_start_date_is_clamped_to_inception_not_creation():
    inception = date(2023, 10, 25)
    created = date(2026, 1, 1)
    end = date(2026, 9, 2)
    repo = _FakeRepo(
        created=created,
        inception=inception,
        values={inception: 1000.0, created: 1900.0, end: 2000.0},
    )
    service = PerformanceService(repo)

    result = service.calculate_twr(1, 'u', date(2020, 1, 1), end)

    assert result.start_date == inception.isoformat()


def test_period_all_starts_at_inception():
    inception = date(2023, 10, 25)
    today = date.today()
    repo = _FakeRepo(
        created=date(2026, 1, 1),
        inception=inception,
        values={inception: 1000.0, today: 2000.0},
    )
    service = PerformanceService(repo)

    summary = service.get_performance_summary(1, 'u', 'all')

    assert summary.start_date == inception.isoformat()
    assert abs(summary.twr.twr_pct - 100.0) < 0.01


def test_inception_falls_back_to_creation_without_transactions():
    created = date(2026, 1, 1)
    end = date(2026, 9, 2)
    repo = _FakeRepo(created=created, values={created: 1000.0, end: 1100.0})
    service = PerformanceService(repo)

    result = service.calculate_twr(1, 'u', None, end)

    assert result.start_date == created.isoformat()
    assert abs(result.twr_pct - 10.0) < 0.01


def test_twr_is_not_calculable_without_a_starting_value():
    # Zero would read as "no return"; with no starting value there is none to measure.
    day = date(2026, 1, 1)
    service = PerformanceService(_FakeRepo(created=day, values={day: 0.0}))

    twr = service.calculate_twr(1, 'u', day, day)

    assert twr.twr_pct is None
    assert twr.twr_annualized_pct is None


def test_twr_and_mwr_null_on_empty_portfolio():
    # TASK-92: no starting value, no ending value and no flows: nothing to
    # measure, so the MWR is null like the TWR, not a computed 0.0 %.
    day = date(2026, 1, 1)
    service = PerformanceService(_FakeRepo(created=day, values={day: 0.0}))

    twr = service.calculate_twr(1, 'u', day, day)
    mwr = service.calculate_mwr(1, 'u', day, day)

    assert twr.twr_pct is None
    assert mwr.mwr_pct is None
    assert mwr.mwr_annualized_pct is None
    # No solver failed: the tool reports the null as 'non_calcolabile'.
    assert mwr.converged is True


def test_summary_of_empty_portfolio_has_null_twr_and_mwr():
    today = date.today()
    service = PerformanceService(_FakeRepo(created=today, values={}))

    for period in ('1m', '3m', 'ytd', '1y'):
        summary = service.get_performance_summary(1, 'u', period)
        assert summary.twr.twr_pct is None
        assert summary.mwr.mwr_pct is None


def test_mwr_simple_one_year_growth():
    start = date(2025, 1, 1)
    end = date(2026, 1, 1)
    service = PerformanceService(_FakeRepo(created=start, values={start: 100.0, end: 110.0}))

    result = service.calculate_mwr(1, 'u', start, end)

    assert result.converged is True
    assert result.mwr_pct is not None
    assert abs(result.mwr_pct - 10.0) < 0.05


def test_mwr_short_period_is_a_period_return():
    # 100 -> 105 in ~6 months: mwr_pct must be the 5% period return
    # (comparable with twr_pct), not the annualized IRR (~10.3%).
    start = date(2025, 1, 1)
    end = date(2025, 7, 2)
    service = PerformanceService(_FakeRepo(created=start, values={start: 100.0, end: 105.0}))

    result = service.calculate_mwr(1, 'u', start, end)

    assert result.converged is True
    assert abs(result.mwr_pct - 5.0) < 0.05
    assert result.mwr_annualized_pct is None


def test_mwr_one_year_period_exposes_annualized_rate():
    start = date(2025, 1, 1)
    end = date(2026, 1, 1)
    service = PerformanceService(_FakeRepo(created=start, values={start: 100.0, end: 110.0}))

    result = service.calculate_mwr(1, 'u', start, end)

    assert result.converged is True
    assert result.mwr_annualized_pct is not None
    assert abs(result.mwr_annualized_pct - result.mwr_pct) < 0.01


def test_mwr_deposit_on_start_day_not_double_counted():
    # The deposit dated 'start' is already inside start_value: it must not
    # be added again as a t=0 flow.
    start = date(2025, 1, 1)
    end = date(2026, 1, 1)
    repo = _FakeRepo(
        created=start,
        values={start: 1000.0, end: 1100.0},
        cashflows=[CashFlowEntry(date=start.isoformat(), side='deposit', amount=1000.0)],
    )
    service = PerformanceService(repo)

    result = service.calculate_mwr(1, 'u', start, end)

    assert result.converged is True
    assert abs(result.mwr_pct - 10.0) < 0.05


def test_mwr_trade_fallback_buy_on_start_day():
    # Single buy of 1000 on the start day, worth 1200 one year later.
    # Portfolio value already reflects the bought assets, no cash adjustment.
    start = date(2025, 1, 1)
    end = date(2026, 1, 1)
    repo = _FakeRepo(
        created=start,
        values={start: 1000.0, end: 1200.0},
        cashflows=[CashFlowEntry(date=start.isoformat(), side='buy', amount=1000.0)],
    )
    service = PerformanceService(repo)

    result = service.calculate_mwr(1, 'u', start, end)

    assert result.converged is True
    assert abs(result.mwr_pct - 20.0) < 0.05


def test_mwr_trade_fallback_mid_period_buy():
    # Buy 1000 after 182 days, worth 1200 at the end of the year. With a zero
    # start value the MWR window starts on the buy (same rule as TWR), so the
    # period return is the 20% earned over the 183 invested days.
    start = date(2025, 1, 1)
    buy_day = date(2025, 7, 2)
    end = date(2026, 1, 1)
    repo = _FakeRepo(
        created=start,
        values={start: 0.0, buy_day: 1000.0, end: 1200.0},
        cashflows=[CashFlowEntry(date=buy_day.isoformat(), side='buy', amount=1000.0)],
    )
    service = PerformanceService(repo)

    result = service.calculate_mwr(1, 'u', start, end)

    assert result.converged is True
    assert result.start_date == buy_day.isoformat()
    assert result.period_days == 183
    assert abs(result.mwr_pct - 20.0) < 0.05


def test_mwr_dividend_stays_internal():
    # A dividend kept inside the portfolio is income, not an investor
    # contribution: MWR must equal the plain growth of the value.
    start = date(2025, 1, 1)
    mid = date(2025, 7, 2)
    end = date(2026, 1, 1)
    repo = _FakeRepo(
        created=start,
        values={start: 1000.0, end: 1100.0},
        cashflows=[CashFlowEntry(date=mid.isoformat(), side='dividend', amount=50.0)],
    )
    service = PerformanceService(repo)

    result = service.calculate_mwr(1, 'u', start, end)

    assert result.converged is True
    assert abs(result.mwr_pct - 10.0) < 0.05


def test_mwr_timeseries_last_point_matches_calculate_mwr():
    start = date(2026, 1, 1)
    end = date(2026, 1, 11)
    values: dict[date, float] = {}
    for offset in range(11):
        day = date(2026, 1, 1 + offset)
        values[day] = 1000.0 + 2.0 * offset + (500.0 if offset >= 5 else 0.0)
    repo = _FakeRepo(
        created=start,
        values=values,
        cashflows=[
            CashFlowEntry(date=start.isoformat(), side='deposit', amount=1000.0),
            CashFlowEntry(date=date(2026, 1, 6).isoformat(), side='deposit', amount=500.0),
        ],
    )
    service = PerformanceService(repo)

    result = service.calculate_mwr(1, 'u', start, end)
    points = service.get_mwr_timeseries(1, 'u', start, end)

    assert result.converged is True
    assert points[-1].date == end.isoformat()
    assert points[-1].cumulative_mwr_pct is not None
    assert abs(points[-1].cumulative_mwr_pct - result.mwr_pct) < 1e-6


def test_twr_trade_fallback_counts_buys_as_external_flows():
    # Portfolio value includes bought assets without deducting cash, so in
    # the buy/sell fallback the buy cost must be treated as a deposit.
    start = date(2026, 1, 1)
    mid = date(2026, 1, 2)
    end = date(2026, 1, 3)
    repo = _FakeRepo(
        created=start,
        values={start: 1000.0, mid: 2010.0, end: 2010.0},
        cashflows=[CashFlowEntry(date=mid.isoformat(), side='buy', amount=1000.0)],
    )
    service = PerformanceService(repo)

    result = service.calculate_twr(1, 'u', start, end)

    # Day 2 return = (2010 - 1000 - 1000) / 1000 = 1%
    assert abs(result.twr_pct - 1.0) < 0.01


def test_twr_timeseries_accounts_for_external_cashflow():
    start = date(2026, 1, 1)
    mid = date(2026, 1, 2)
    end = date(2026, 1, 3)
    repo = _FakeRepo(
        created=start,
        values={
            start: 100.0,
            mid: 170.0,
            end: 180.0,
        },
        cashflows=[
            CashFlowEntry(date=mid.isoformat(), side='deposit', amount=50.0),
        ],
    )
    service = PerformanceService(repo)

    points = service.get_twr_timeseries(1, 'u', start, end)

    assert len(points) == 3
    assert points[0].cumulative_twr_pct == 0.0
    # Day 2 return = (170 - 100 - 50) / 100 = 20%
    assert abs(points[1].cumulative_twr_pct - 20.0) < 0.01


def test_monthly_returns_and_hall_of_fame_rank_periods_correctly():
    start = date(2026, 1, 30)
    end = date(2026, 2, 2)
    repo = _FakeRepo(
        created=start,
        values={
            start: 100.0,
            date(2026, 1, 31): 110.0,
            date(2026, 2, 1): 121.0,
            end: 133.1,
        },
    )
    service = PerformanceService(repo)

    monthly = service.get_monthly_returns(1, 'u', start, end)
    hall = service.get_hall_of_fame(1, 'u', top_n=1, start_date=start, end_date=end)

    assert [(cell.year, cell.month, round(cell.return_pct, 2)) for cell in monthly.cells] == [
        (2026, 1, 10.0),
        (2026, 2, 21.0),
    ]
    assert len(monthly.yearly_returns) == 1
    assert round(monthly.yearly_returns[0].return_pct, 2) == 33.1

    assert hall.best_months[0].label == 'Feb 2026'
    assert round(hall.best_months[0].return_pct, 2) == 21.0
    assert hall.worst_months[0].label == 'Gen 2026'
    assert round(hall.worst_months[0].return_pct, 2) == 10.0


def test_drawdown_tracks_peak_trough_and_current_drawdown():
    start = date(2026, 1, 1)
    end = date(2026, 1, 4)
    repo = _FakeRepo(
        created=start,
        values={
            start: 100.0,
            date(2026, 1, 2): 120.0,
            date(2026, 1, 3): 90.0,
            end: 95.0,
        },
    )
    service = PerformanceService(repo)

    drawdown = service.get_drawdown(1, 'u', start, end)

    assert round(drawdown.max_drawdown_pct, 2) == -25.0
    assert drawdown.max_drawdown_start == '2026-01-02'
    assert drawdown.max_drawdown_end == '2026-01-03'
    assert drawdown.peak_date == '2026-01-02'
    assert drawdown.peak_value == 120.0
    assert round(drawdown.current_drawdown_pct, 2) == -20.83


def test_rolling_windows_exposes_cagr_volatility_and_sharpe():
    start = date(2026, 1, 30)
    end = date(2026, 2, 2)
    repo = _FakeRepo(
        created=start,
        values={
            start: 100.0,
            date(2026, 1, 31): 110.0,
            date(2026, 2, 1): 121.0,
            end: 133.1,
        },
    )
    service = PerformanceService(repo)

    rolling = service.get_rolling_windows(1, 'u', window_months=2, risk_free_rate=2.0, start_date=start, end_date=end)

    assert rolling.window_months == 2
    assert len(rolling.points) == 1
    point = rolling.points[0]
    assert point.date == '2026-02'
    assert point.cagr_pct is not None and point.cagr_pct > 0
    assert point.volatility_pct is not None and point.volatility_pct > 0
    assert point.sharpe_ratio is not None and point.sharpe_ratio > 0


class _CountingRepo(_FakeRepo):
    """Fails loudly if anything falls back to one valuation query per day."""

    def get_portfolio_value_at_date(self, portfolio_id: int, user_id: str, target_date: date) -> float:
        raise AssertionError(
            "per-date valuation is an N+1: one connection checkout per day drained "
            "the pool in production. Use get_portfolio_values_in_range instead."
        )


def _counting_repo(start: date, end: date) -> _CountingRepo:
    values = {}
    cursor = start
    day = 0
    while cursor <= end:
        values[cursor] = 1000.0 + day
        cursor += timedelta(days=1)
        day += 1
    return _CountingRepo(created=start, values=values)


def test_twr_timeseries_makes_one_batch_call_for_a_long_range():
    start, end = date(2025, 1, 1), date(2026, 2, 4)
    repo = _counting_repo(start, end)
    service = PerformanceService(repo)

    points = service.get_twr_timeseries(1, 'u', start_date=start, end_date=end)

    assert len(points) == 400
    assert repo.batch_calls == 1


def test_gain_timeseries_makes_one_batch_call_for_a_long_range():
    start, end = date(2025, 1, 1), date(2026, 2, 4)
    repo = _counting_repo(start, end)
    service = PerformanceService(repo)

    points = service.get_gain_timeseries(1, 'u', start_date=start, end_date=end)

    assert len(points) == 400
    assert repo.batch_calls == 1


def test_drawdown_makes_one_batch_call_for_a_long_range():
    # get_drawdown, get_monthly_returns, get_rolling_windows and get_hall_of_fame
    # all run through _build_monthly_returns, so this covers the daily loop for all four.
    start, end = date(2025, 1, 1), date(2026, 2, 4)
    repo = _counting_repo(start, end)
    service = PerformanceService(repo)

    drawdown = service.get_drawdown(1, 'u', start_date=start, end_date=end)

    assert len(drawdown.points) == 400
    assert repo.batch_calls == 1


def test_mwr_timeseries_makes_one_batch_call_for_a_long_range():
    start, end = date(2025, 1, 1), date(2026, 2, 4)
    repo = _counting_repo(start, end)
    service = PerformanceService(repo)

    points = service.get_mwr_timeseries(1, 'u', start_date=start, end_date=end)

    assert len(points) > 1
    assert repo.batch_calls == 1


def test_twr_calculation_batches_its_cashflow_day_valuations():
    start, end = date(2025, 1, 1), date(2026, 2, 4)
    repo = _counting_repo(start, end)
    repo.cashflows = [
        CashFlowEntry(date=date(2025, 3, 1).isoformat(), side='deposit', amount=500.0),
        CashFlowEntry(date=date(2025, 7, 1).isoformat(), side='deposit', amount=250.0),
        CashFlowEntry(date=date(2025, 11, 1).isoformat(), side='withdrawal', amount=-100.0),
    ]
    service = PerformanceService(repo)

    twr = service.calculate_twr(1, 'u', start, end)

    assert twr.start_date == start.isoformat()
    assert repo.batch_calls == 1


class _CallCountingRepo(_FakeRepo):
    """Counts the repository reads a single request makes."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.inception_calls = 0
        self.cashflow_calls = 0

    def get_portfolio_inception_date(self, portfolio_id: int, user_id: str) -> date:
        self.inception_calls += 1
        return super().get_portfolio_inception_date(portfolio_id, user_id)

    def get_external_cashflows(self, portfolio_id: int, user_id: str, start_date=None, end_date=None, include_trades=False):
        self.cashflow_calls += 1
        return super().get_external_cashflows(portfolio_id, user_id, start_date, end_date, include_trades)


def test_summary_resolves_inception_and_cashflows_once():
    # get_performance_summary used to resolve inception three times and fetch
    # the same cashflows three times, each one its own connection.
    start = date(2025, 1, 1)
    today = date.today()
    repo = _CallCountingRepo(
        created=start,
        values={start: 1000.0, today: 1200.0},
        cashflows=[CashFlowEntry(date=start.isoformat(), side='deposit', amount=1000.0)],
    )
    service = PerformanceService(repo)

    summary = service.get_performance_summary(1, 'u', 'all')

    assert summary.current_value == 1200.0
    assert repo.inception_calls == 1
    # One fetch; the deposit is found straight away, so no trade fallback.
    assert repo.cashflow_calls == 1
    assert repo.batch_calls == 1


def test_summary_gain_subtracts_the_value_at_window_start():
    # 100k at the start of the window, +10k deposited inside it, 125k at the end:
    # the period gain is 15k, not the 115k a "final value - net invested" gives.
    inception = date(2024, 1, 1)
    today = date.today()
    start = today - timedelta(days=30)
    repo = _FakeRepo(
        created=inception,
        values={start - timedelta(days=1): 100000.0, start: 100000.0, today: 125000.0},
        cashflows=[CashFlowEntry(date=(start + timedelta(days=5)).isoformat(), side='deposit', amount=10000.0)],
    )
    service = PerformanceService(repo)

    summary = service.get_performance_summary(1, 'u', '1m')

    assert summary.initial_value == 100000.0
    assert summary.net_invested == 10000.0
    assert summary.current_value == 125000.0
    assert summary.absolute_gain == 15000.0


def test_summary_gain_since_inception_has_no_initial_value():
    inception = date.today() - timedelta(days=100)
    today = date.today()
    repo = _FakeRepo(
        created=inception,
        values={inception: 1000.0, today: 1200.0},
        cashflows=[CashFlowEntry(date=inception.isoformat(), side='deposit', amount=1000.0)],
    )
    service = PerformanceService(repo)

    summary = service.get_performance_summary(1, 'u', 'all')

    assert summary.initial_value == 0.0
    assert summary.absolute_gain == 200.0


def test_summary_gain_is_unavailable_when_the_window_start_has_no_value():
    # Portfolio existed before the window but is valued 0 at its start (missing
    # prices): reporting the whole balance as gain would be wrong.
    inception = date(2024, 1, 1)
    today = date.today()
    repo = _FakeRepo(created=inception, values={today: 125000.0})
    service = PerformanceService(repo)

    summary = service.get_performance_summary(1, 'u', '1m')

    assert summary.initial_value is None
    assert summary.absolute_gain is None
    assert summary.current_value == 125000.0


def test_drawdown_resolves_inception_once_despite_nested_range_resolution():
    # get_drawdown resolves the range and _build_monthly_returns resolves it
    # again; both must share the one lookup.
    start, end = date(2025, 1, 1), date(2025, 3, 1)
    repo = _CallCountingRepo(created=start, values={d: 100.0 for d in _date_range(start, end)})
    service = PerformanceService(repo)

    service.get_drawdown(1, 'u', start_date=start, end_date=end)

    assert repo.inception_calls == 1
    assert repo.cashflow_calls <= 2
    assert repo.batch_calls == 1


def _date_range(start: date, end: date) -> list[date]:
    days = []
    cursor = start
    while cursor <= end:
        days.append(cursor)
        cursor += timedelta(days=1)
    return days


# --- get_yearly_returns ---


def _values_for_range(start: date, end: date, start_value: float, daily_growth_pct: float) -> dict[date, float]:
    """Deterministic daily series growing by a fixed daily percentage."""
    values: dict[date, float] = {}
    value = start_value
    cursor = start
    while cursor <= end:
        values[cursor] = value
        value *= 1.0 + daily_growth_pct / 100.0
        cursor += timedelta(days=1)
    return values


def test_yearly_returns_has_one_row_per_calendar_year_including_the_partial_current_year():
    inception = date(2022, 6, 15)
    today = date.today()
    repo = _FakeRepo(
        created=inception,
        inception=inception,
        values=_values_for_range(inception, today, 1000.0, 0.01),
    )
    service = PerformanceService(repo)

    result = service.get_yearly_returns(1, 'u')

    years = [row.year for row in result.rows]
    assert years == list(range(inception.year, today.year + 1))
    # First and last row must be flagged partial (inception mid-year, and YTD).
    assert result.rows[0].is_partial is True
    assert result.rows[-1].is_partial is True


def test_yearly_rows_chain_to_the_full_history_twr():
    inception = date(2021, 3, 10)
    today = date.today()
    repo = _FakeRepo(
        created=inception,
        inception=inception,
        values=_values_for_range(inception, today, 1000.0, 0.02),
    )
    service = PerformanceService(repo)

    result = service.get_yearly_returns(1, 'u')
    total = service.calculate_twr(1, 'u', inception, today)

    product = 1.0
    for row in result.rows:
        assert row.twr_pct is not None
        product *= 1.0 + row.twr_pct / 100.0

    # Each row.twr_pct is independently rounded to 4 decimals before being
    # returned; chained across ~5 years those roundings compound to a few
    # 1e-6, still invisible at the 2-decimal display precision the table
    # actually uses. 1e-4 (0.01 percentage points) keeps the check meaningful
    # without being fragile to how many calendar years the real "today" spans.
    assert abs(product - (1.0 + total.twr_pct / 100.0)) < 1e-4


def test_yearly_row_anchors_on_the_previous_year_end_value():
    # A deposit on Jan 1st must be a flow of the new year, not capital already
    # baked into the year's opening value. Values must cover through the real
    # date.today(), since the service (not the test) decides the upper bound.
    inception = date(2024, 6, 1)
    jan1_2025 = date(2025, 1, 1)
    today = date.today()
    values = _values_for_range(inception, today, 1000.0, 0.0)
    # Deposit doubles the portfolio value from Jan 1st onward, flat afterwards.
    for d in values:
        if d >= jan1_2025:
            values[d] = 2000.0
    repo = _FakeRepo(
        created=inception,
        inception=inception,
        values=values,
        cashflows=[CashFlowEntry(date=jan1_2025.isoformat(), side='deposit', amount=1000.0)],
    )
    service = PerformanceService(repo)

    result = service.get_yearly_returns(1, 'u')

    row_2025 = next(r for r in result.rows if r.year == 2025)
    # The deposit does not create a TWR jump: value goes 1000 -> 2000 exactly
    # because of the deposit, so TWR for 2025 (a full year, flat afterwards)
    # must be ~0%, not ~100% (which is what the wrong Jan-1 anchoring would
    # show, by folding the deposit into the opening value instead of treating
    # it as a flow).
    assert row_2025.twr_pct is not None
    assert abs(row_2025.twr_pct - 0.0) < 0.01


def test_first_yearly_row_starts_at_inception_and_is_flagged_partial():
    inception = date(2023, 4, 12)
    today = date.today()
    repo = _FakeRepo(
        created=inception,
        inception=inception,
        values=_values_for_range(inception, today, 500.0, 0.01),
    )
    service = PerformanceService(repo)

    result = service.get_yearly_returns(1, 'u')

    first_row = result.rows[0]
    assert first_row.year == inception.year
    assert first_row.start_date == inception.isoformat()
    assert first_row.is_partial is True


def test_yearly_returns_makes_one_batch_call_for_a_long_range():
    inception, today_stub = date(2015, 1, 1), date.today()
    repo = _CountingRepo(
        created=inception,
        inception=inception,
        values=_values_for_range(inception, today_stub, 1000.0, 0.001),
    )
    service = PerformanceService(repo)

    service.get_yearly_returns(1, 'u')

    assert repo.batch_calls == 1


def test_yearly_returns_resolves_inception_and_cashflows_once():
    inception = date(2020, 1, 1)
    today = date.today()
    repo = _CallCountingRepo(
        created=inception,
        inception=inception,
        values=_values_for_range(inception, today, 1000.0, 0.001),
        cashflows=[CashFlowEntry(date=inception.isoformat(), side='deposit', amount=1000.0)],
    )
    service = PerformanceService(repo)

    service.get_yearly_returns(1, 'u')

    assert repo.inception_calls == 1
    assert repo.cashflow_calls <= 2


def test_yearly_returns_uses_one_cashflow_convention_for_every_year():
    inception = date(2024, 1, 1)
    today = date(2025, 6, 1)
    values = _values_for_range(inception, today, 1000.0, 0.01)
    repo = _FakeRepo(
        created=inception,
        inception=inception,
        values=values,
        # Deposits only exist in 2024; without a shared convention, 2025 could
        # silently fall back to buy/sell flows on its own.
        cashflows=[CashFlowEntry(date=date(2024, 3, 1).isoformat(), side='deposit', amount=200.0)],
    )
    service = PerformanceService(repo)

    result = service.get_yearly_returns(1, 'u')

    assert result.cashflow_basis == 'investor'


def test_yearly_mwr_is_nd_without_a_cashflow_sign_change():
    # Prices ARE available (has_prices stays True: the year isn't all-zero,
    # so this is not the price-coverage gate), but the year opens and closes
    # at zero with no cashflow in between: there is no negative flow to pair
    # with a positive one, so MWR cannot find a sign change and must not
    # converge on some spurious rate.
    inception = date(2024, 1, 1)
    mid_year = date(2024, 6, 1)
    values = {inception: 0.0, mid_year: 500.0, date(2024, 12, 31): 0.0}
    repo = _FakeRepo(created=inception, inception=inception, values=values)
    service = PerformanceService(repo)

    result = service.get_yearly_returns(1, 'u')

    row = next(r for r in result.rows if r.year == 2024)
    assert row.has_prices is True
    assert row.converged is False
    assert row.mwr_pct is None


def test_yearly_mwr_of_a_short_year_with_a_large_return_converges():
    # Inception ~41 days before year end with +40% growth: the annualized IRR
    # (~ +1900%) is outside the solver's [-99%, +1000%] band. This used to be
    # N/D ("Limite noto del solver"); the continuous-rate fallback now finds
    # it, and the period return is the plain 40% of a window without flows.
    inception = date(2024, 11, 20)
    year_end = date(2024, 12, 31)
    period_days = (year_end - inception).days
    daily_growth_pct = ((1.40 ** (1.0 / period_days)) - 1.0) * 100.0
    values = _values_for_range(inception, year_end, 1000.0, daily_growth_pct)
    repo = _FakeRepo(created=inception, inception=inception, values=values)
    service = PerformanceService(repo)

    result = service.get_yearly_returns(1, 'u')

    row = next(r for r in result.rows if r.year == 2024)
    growth = values[year_end] / values[inception] - 1.0
    assert row.converged is True
    assert row.mwr_pct is not None
    assert abs(row.mwr_pct - growth * 100.0) < 1e-4
    assert row.mwr_annualized_pct is None


def test_yearly_row_is_nd_when_the_year_has_no_price_coverage():
    # Purchases exist but the whole year is unpriced (value 0.0 every day):
    # the row must be N/D, not a misleading +0.00%.
    inception = date(2019, 1, 1)
    today = date(2019, 12, 31)
    values = {d: 0.0 for d in _date_range(inception, today)}
    repo = _FakeRepo(
        created=inception,
        inception=inception,
        values=values,
        cashflows=[CashFlowEntry(date=inception.isoformat(), side='deposit', amount=1000.0)],
    )
    service = PerformanceService(repo)

    result = service.get_yearly_returns(1, 'u')

    row = result.rows[0]
    assert row.has_prices is False
    assert row.twr_pct is None
    assert row.twr_pct != 0.0


def test_yearly_returns_is_empty_for_a_future_dated_inception():
    future_inception = date.today() + timedelta(days=30)
    repo = _FakeRepo(created=future_inception, inception=future_inception, values={})
    service = PerformanceService(repo)

    result = service.get_yearly_returns(1, 'u')

    assert result.rows == []


def test_leap_year_and_normal_year_rows_use_the_same_day_count_convention():
    # Inception NOT on Jan 1st: the inception year itself is partial (day
    # count intentionally short, no prior Dec-31 to anchor on) and excluded
    # from full_rows below, so every full row is anchored Dec31 -> Dec31 and
    # must be exactly 365 or 366 days.
    inception = date(2018, 6, 15)
    today = date(2024, 6, 1)  # priced data need not reach real date.today();
    # period_days is pure date arithmetic, so full rows for 2020 (leap) and
    # 2021 (normal) are asserted regardless of price coverage beyond this.
    repo = _FakeRepo(
        created=inception,
        inception=inception,
        values=_values_for_range(inception, today, 1000.0, 0.001),
    )
    service = PerformanceService(repo)

    result = service.get_yearly_returns(1, 'u')

    full_rows = [row for row in result.rows if not row.is_partial]
    assert full_rows, "expected at least one full calendar-year row"
    for row in full_rows:
        assert row.period_days in (365, 366)


def test_monthly_returns_and_yearly_returns_agree_on_a_years_twr():
    start = date(2024, 1, 1)
    end = date(2024, 12, 31)
    repo = _FakeRepo(
        created=start,
        inception=start,
        values=_values_for_range(start, end, 1000.0, 0.03),
    )
    service = PerformanceService(repo)

    monthly = service.get_monthly_returns(1, 'u', start, end)
    yearly = service.get_yearly_returns(1, 'u')

    assert len(monthly.yearly_returns) == 1
    yearly_row = next(r for r in yearly.rows if r.year == 2024)
    assert yearly_row.twr_pct is not None
    assert round(monthly.yearly_returns[0].return_pct, 4) == round(yearly_row.twr_pct, 4)


# --- get_gain_timeseries: baseline at the window start ---


def _daily_values(start: date, end: date, fn) -> dict[date, float]:
    return {d: fn(i, d) for i, d in enumerate(_date_range(start, end))}


def test_gain_timeseries_last_point_matches_the_summary_gain():
    # 100k before the window, +10k deposited inside it, growing 0.05% a day:
    # the window gain is what the summary reports, not ~ the whole value.
    inception = date(2024, 1, 1)
    today = date.today()
    start = today - timedelta(days=30)
    deposit_day = start + timedelta(days=5)
    values = _daily_values(
        start - timedelta(days=1), today,
        lambda i, d: 100000.0 * (1.0005 ** i) + (10000.0 if d >= deposit_day else 0.0),
    )
    repo = _FakeRepo(
        created=inception, inception=inception, values=values,
        cashflows=[CashFlowEntry(date=deposit_day.isoformat(), side='deposit', amount=10000.0)],
    )
    service = PerformanceService(repo)

    summary = service.get_performance_summary(1, 'u', '1m')
    points = service.get_gain_timeseries(1, 'u', start_date=date.fromisoformat(summary.start_date), end_date=today)

    assert summary.initial_value is not None
    assert points[-1].absolute_gain == summary.absolute_gain
    assert points[-1].net_invested == round(summary.initial_value + summary.net_invested, 2)
    assert points[-1].absolute_gain < 5000.0  # the gain, not the ~111k portfolio value


def test_gain_timeseries_first_point_of_a_mid_history_window_is_the_days_change():
    inception = date(2024, 1, 1)
    start, end = date(2025, 6, 10), date(2025, 6, 20)
    values = _daily_values(start - timedelta(days=1), end, lambda i, d: 50000.0 + 100.0 * i)
    repo = _FakeRepo(created=inception, inception=inception, values=values)
    service = PerformanceService(repo)

    points = service.get_gain_timeseries(1, 'u', start_date=start, end_date=end)

    assert points[0].absolute_gain == 100.0  # 50100 - 50000, not 50100
    assert points[0].net_invested == 50000.0
    assert points[-1].absolute_gain == 1100.0


def test_gain_timeseries_since_inception_is_unchanged():
    inception = date(2025, 1, 1)
    end = date(2025, 1, 10)
    values = _daily_values(inception, end, lambda i, d: 1000.0 + 10.0 * i)
    repo = _FakeRepo(
        created=inception, inception=inception, values=values,
        cashflows=[CashFlowEntry(date=inception.isoformat(), side='deposit', amount=1000.0)],
    )
    service = PerformanceService(repo)

    points = service.get_gain_timeseries(1, 'u', start_date=inception, end_date=end)

    assert points[0].net_invested == 1000.0 and points[0].absolute_gain == 0.0
    assert points[-1].absolute_gain == 90.0


# --- MWR windows aligned with calculate_mwr (AUDIT-F2) ---


def test_mwr_timeseries_last_point_matches_calculate_mwr_with_zero_start_value():
    # Nothing invested at the window start, first deposit on day 5, +3% by the
    # end: the series must compound over the invested days only, like the KPI.
    start, deposit_day, end = date(2026, 1, 1), date(2026, 1, 6), date(2026, 1, 21)
    values = _daily_values(
        start, end,
        lambda i, d: 0.0 if d < deposit_day else 1000.0 * (1.0 + 0.03 * (d - deposit_day).days / 15.0),
    )
    repo = _FakeRepo(
        created=start, values=values,
        cashflows=[CashFlowEntry(date=deposit_day.isoformat(), side='deposit', amount=1000.0)],
    )
    service = PerformanceService(repo)

    result = service.calculate_mwr(1, 'u', start, end)
    points = service.get_mwr_timeseries(1, 'u', start, end)

    assert result.start_date == deposit_day.isoformat()
    assert result.mwr_pct is not None and abs(result.mwr_pct - 3.0) < 1e-4
    assert points[-1].date == end.isoformat()
    assert abs(points[-1].cumulative_mwr_pct - result.mwr_pct) < 1e-6
    # Before (and on) the effective start: 0, like the TWR series.
    assert all(p.cumulative_mwr_pct == 0.0 for p in points if p.date <= deposit_day.isoformat())


def test_mwr_timeseries_weekly_last_point_matches_calculate_mwr_with_zero_start_value():
    # > 365 days: weekly sampling; the first deposit is not a sampled day.
    start, deposit_day, end = date(2024, 1, 1), date(2024, 3, 13), date(2025, 6, 30)
    repo = _FakeRepo(
        created=start,
        values={d: (0.0 if d < deposit_day else 1000.0 + (d - deposit_day).days * 0.5)
                for d in _date_range(start, end)},
        cashflows=[CashFlowEntry(date=deposit_day.isoformat(), side='deposit', amount=1000.0)],
    )
    service = PerformanceService(repo)

    points = service.get_mwr_timeseries(1, 'u', start, end)
    assert repo.batch_calls == 1  # the moved start is read in the same query
    result = service.calculate_mwr(1, 'u', start, end)

    assert points[-1].date == end.isoformat()
    assert abs(points[-1].cumulative_mwr_pct - result.mwr_pct) < 1e-6


def test_yearly_mwr_starts_on_the_first_deposit_when_the_year_opens_at_zero():
    # Inception year opening at 0, 1000 deposited on 1 July, 1100 on 31 Dec:
    # +10% earned. Compounding the annual rate over the empty first half used
    # to report ~ +20.9%.
    inception = date(2024, 1, 1)
    deposit_day = date(2024, 7, 1)
    year_end = date(2024, 12, 31)
    today = date.today()
    values = {}
    for d in _date_range(inception, today):
        if d < deposit_day:
            values[d] = 0.0
        elif d <= year_end:
            values[d] = 1000.0 * (1.1 ** ((d - deposit_day).days / (year_end - deposit_day).days))
        else:
            values[d] = 1100.0
    repo = _FakeRepo(
        created=inception, inception=inception, values=values,
        cashflows=[CashFlowEntry(date=deposit_day.isoformat(), side='deposit', amount=1000.0)],
    )
    service = PerformanceService(repo)

    result = service.get_yearly_returns(1, 'u')

    row = next(r for r in result.rows if r.year == 2024)
    assert row.converged is True
    assert abs(row.mwr_pct - 10.0) < 1e-3
    assert abs(row.twr_pct - 10.0) < 1e-3
    assert row.mwr_annualized_pct is None
    assert row.start_date == inception.isoformat()  # the row window is unchanged


def test_summary_reads_every_twr_valuation_in_one_query():
    # Flows inside the window: the TWR also reads the day before each flow day
    # (denominator floor); the summary prefetch must cover it.
    inception = date(2024, 1, 1)
    today = date.today()
    start = today - timedelta(days=90)
    repo = _FakeRepo(
        created=inception, inception=inception,
        values={d: 1000.0 + i for i, d in enumerate(_date_range(start - timedelta(days=1), today))},
        cashflows=[
            CashFlowEntry(date=(start + timedelta(days=10)).isoformat(), side='deposit', amount=200.0),
            CashFlowEntry(date=(start + timedelta(days=40)).isoformat(), side='withdrawal', amount=-50.0),
        ],
    )
    service = PerformanceService(repo)

    service.get_performance_summary(1, 'u', '3m')

    assert repo.batch_calls == 1
